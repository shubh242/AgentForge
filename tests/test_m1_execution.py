"""Offline contract coverage for M1 execution controls.

These tests intentionally exercise only the contracts that are shared today.
They do not prescribe the yet-to-be-settled investigation orchestration API.
"""
import asyncio
import json
import sys
import threading
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from agent_forge.domain import (
    Evidence,
    ExecutionBudget,
    InvestigationContext,
    InvestigationReport,
    ToolExecutionResult,
)
from agent_forge.execution import ExecutionCancelled, await_with_controls, bounded_text
from agent_forge.investigation import normalize, sanitize
from agent_forge.agent import Agent
from agent_forge.registry import REGISTRY


def context() -> InvestigationContext:
    return InvestigationContext(
        application_id="fixture-app",
        application_name="Fixture application",
        environment="test",
        service="payments",
        symptom="payment failures",
        authorized_capabilities=frozenset({"search_logs"}),
    )


def test_execution_budget_exposes_bounded_retry_timeout_and_payload_controls():
    budget = ExecutionBudget(
        deadline_seconds=30,
        model_timeout_seconds=5,
        tool_timeout_seconds=2,
        max_retries=3,
        retry_backoff_seconds=0,
        max_provider_input_characters=2_048,
        max_provider_output_characters=2_048,
        max_evidence_payload_characters=512,
        max_total_evidence_characters=2_048,
        max_total_tokens=256,
    )

    assert budget.max_retries == 3
    assert budget.tool_timeout_seconds < budget.model_timeout_seconds < budget.deadline_seconds
    assert budget.max_evidence_payload_characters <= budget.max_total_evidence_characters

    with pytest.raises(ValidationError):
        ExecutionBudget(max_retries=6)
    with pytest.raises(ValidationError):
        ExecutionBudget(tool_timeout_seconds=0)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_provider_output_characters=1_023)


def test_bounded_text_preserves_short_values_and_deterministically_truncates_long_ones():
    assert bounded_text("safe", 4) == ("safe", False)
    assert bounded_text("abcdef", 4) == ("abcd", True)


def test_configured_openai_compatible_provider_disables_hidden_sdk_retries(monkeypatch):
    calls = []
    module = ModuleType("openai")
    module.AsyncOpenAI = lambda **kwargs: calls.append(kwargs) or object()
    monkeypatch.setitem(sys.modules, "openai", module)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    agent = Agent()
    assert agent.llm_client is not None
    assert calls[0]["max_retries"] == 0


def test_timeout_cancels_a_blocked_provider_or_tool_operation():
    async def scenario():
        cancelled = asyncio.Event()

        async def blocked_operation():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with pytest.raises(TimeoutError, match="Execution timed out"):
            await await_with_controls(
                blocked_operation(), timeout_seconds=0.01, cancellation_event=None
            )
        await asyncio.wait_for(cancelled.wait(), timeout=0.1)

    asyncio.run(scenario())


def test_cooperative_cancellation_cancels_a_running_provider_or_tool_operation():
    async def scenario():
        cancellation_requested = asyncio.Event()
        operation_started = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked_operation():
            operation_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def request_cancellation():
            await operation_started.wait()
            cancellation_requested.set()

        request_task = asyncio.create_task(request_cancellation())
        with pytest.raises(ExecutionCancelled, match="Execution cancelled"):
            await await_with_controls(
                blocked_operation(), timeout_seconds=1, cancellation_event=cancellation_requested
            )
        await request_task
        await asyncio.wait_for(cancelled.wait(), timeout=0.1)

    asyncio.run(scenario())


def test_tool_failure_timeout_and_invalid_output_have_typed_offline_results():
    timeout = ToolExecutionResult(
        capability="search_logs",
        status="timeout",
        failure_kind="tool_timeout",
        error="deadline exceeded",
        attempts=2,
    )
    failure = ToolExecutionResult(
        capability="search_logs",
        status="error",
        failure_kind="tool_failure",
        error="adapter unavailable",
    )
    invalid = ToolExecutionResult(
        capability="search_logs",
        status="error",
        failure_kind="invalid_output",
        error="malformed adapter result",
    )

    assert (timeout.status, timeout.failure_kind, timeout.attempts) == (
        "timeout", "tool_timeout", 2
    )
    assert failure.failure_kind == "tool_failure"
    assert invalid.failure_kind == "invalid_output"


def test_payloads_are_redacted_and_bounded_before_becoming_evidence():
    ctx = context()
    raw = {
        "id": 7,
        "message": "Bearer provider-token-123",
        "api_key": "never retain this",
        "nested": {"authorization": "never retain this either", "ok": "kept"},
        "large": "x" * 12_001,
    }

    sanitized = sanitize(raw)
    evidence = normalize(raw, REGISTRY.entries["search_logs"], ctx)[0]

    assert "api_key" not in sanitized
    assert "authorization" not in sanitized["nested"]
    assert sanitized["message"] == "[redacted]"
    assert len(sanitized["large"]) == 12_000
    assert evidence.payload["_agentforge_truncated"] is True
    assert len(json.dumps(evidence.payload)) <= 12_000
    assert evidence.retrieval_status == "partial"
    assert evidence.redacted_fields
    assert (evidence.application_id, evidence.investigation_id, evidence.service) == (
        ctx.application_id,
        ctx.investigation_id,
        ctx.service,
    )


def test_malformed_tool_output_is_rejected_before_evidence_is_created():
    with pytest.raises(ValueError, match="Malformed adapter result"):
        normalize({"error": "untrusted failure"}, REGISTRY.entries["search_logs"], context())


def test_invalid_provider_report_is_not_accepted_as_a_supported_conclusion():
    ctx = context()
    evidence = Evidence(
        investigation_id=ctx.investigation_id,
        application_id=ctx.application_id,
        service=ctx.service,
        evidence_type="log",
        provider="service_mcp",
        payload={"message": "fixture"},
    )
    report = InvestigationReport(
        incident_summary="Unsupported conclusion",
        observed_facts=[{"statement": "fixture", "supporting_evidence": ["unknown"]}],
        hypotheses=[],
        unknowns=[],
        recommended_steps=[],
        status="complete",
    )

    with pytest.raises(ValueError, match="Invalid evidence reference"):
        report.check(ctx, [evidence])


@pytest.mark.parametrize("application_id, service", [
    ("payments", "payments"),
    ("webhooks", "webhooks"),
    ("assistant", "assistant"),
])
def test_m0_fixture_service_shapes_remain_valid_for_m1_contexts(application_id, service):
    ctx = InvestigationContext(
        application_id=application_id,
        application_name="M0 fixture",
        environment="fixture",
        service=service,
        symptom="offline scenario",
        authorized_capabilities=frozenset({"search_logs"}),
    )

    assert ctx.budget.max_turns == 6
    assert ctx.authorized_capabilities == frozenset({"search_logs"})


def completion(content="done", tool_calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls or []))],
              usage=NS(prompt_tokens=1, completion_tokens=1))


class AsyncProvider:
    def __init__(self, responder):
        self.responder = responder
        self.chat = NS(completions=NS(create=self.create))
        self.calls = 0

    async def create(self, **kwargs):
        self.calls += 1
        return await self.responder(kwargs)


def call(name="search_logs", args=None):
    return NS(id="tool-1", function=NS(name=name, arguments=json.dumps(
        args or {"service": "payments", "query": "failure"})))


class BlockingTool:
    def __init__(self, started):
        self.started = started
    async def search_logs(self, _args):
        self.started.set()
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_agent_run_uses_real_provider_execution_path_and_returns_response():
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion("offline result")))
    agent = Agent(provider=provider, model="fixture")
    result = await agent.run("inspect fixture")
    assert result["summary"] == "offline result"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_provider_timeout_uses_agent_execution_control_path():
    async def wait_forever(_):
        await asyncio.Event().wait()
    agent = Agent(provider=AsyncProvider(wait_forever), model="fixture")
    result = await agent.run("inspect", budget=ExecutionBudget(model_timeout_seconds=0.01))
    assert result["data"]["error_type"] == "timeout"


@pytest.mark.asyncio
async def test_provider_cancellation_returns_structured_terminal_result():
    started, cancellation = asyncio.Event(), asyncio.Event()
    async def wait_forever(_):
        started.set()
        await asyncio.Event().wait()
    agent = Agent(provider=AsyncProvider(wait_forever), model="fixture")
    task = asyncio.create_task(agent.run("inspect", cancellation_event=cancellation))
    await started.wait()
    cancellation.set()
    result = await task
    assert result["data"]["error_type"] == "cancelled"


@pytest.mark.asyncio
async def test_tool_timeout_is_enforced_by_agent_dispatch_path():
    started = asyncio.Event()
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion(None, [call()])))
    agent = Agent(provider=provider, model="fixture", triage_tools=BlockingTool(started))
    result = await agent.run("inspect", budget=ExecutionBudget(tool_timeout_seconds=0.01))
    assert result["steps_executed"][0]["status"] == "timeout"
    assert result["steps_executed"][0]["result"]["retrieval_status"] == "timed_out"


@pytest.mark.asyncio
async def test_tool_cancellation_propagates_through_agent_dispatch():
    started, cancellation = asyncio.Event(), asyncio.Event()
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion(None, [call()])))
    agent = Agent(provider=provider, model="fixture", triage_tools=BlockingTool(started))
    task = asyncio.create_task(agent.run("inspect", cancellation_event=cancellation))
    await started.wait()
    cancellation.set()
    result = await task
    assert result["data"]["error_type"] == "cancelled"


@pytest.mark.asyncio
async def test_provider_context_limit_fails_before_dispatch():
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion()))
    agent = Agent(provider=provider, model="fixture")
    result = await agent.run("x" * 2_100,
                             budget=ExecutionBudget(max_provider_input_characters=2_048))
    assert result["data"]["error_type"] == "budget_exhausted"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_cancellation_during_retry_backoff_is_observed():
    cancellation = asyncio.Event()
    class RateLimit(Exception):
        status_code = 429
    async def fail_once(_):
        cancellation.set()
        raise RateLimit("fixture throttled")
    agent = Agent(provider=AsyncProvider(fail_once), model="fixture")
    result = await agent.run("inspect", cancellation_event=cancellation,
                             budget=ExecutionBudget(retry_backoff_seconds=5))
    assert result["data"]["error_type"] == "cancelled"


@pytest.mark.asyncio
async def test_retryable_provider_error_retries_once_then_succeeds():
    class TemporaryFailure(Exception):
        status_code = 503
    attempts = 0
    async def respond(_):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TemporaryFailure("fixture unavailable")
        return completion("recovered")
    result = await Agent(provider=AsyncProvider(respond), model="fixture").run(
        "inspect", budget=ExecutionBudget(max_retries=1, retry_backoff_seconds=0))
    assert (attempts, result["summary"]) == (2, "recovered")


@pytest.mark.asyncio
async def test_retry_exhaustion_and_permanent_auth_failure_have_bounded_attempts():
    class TemporaryFailure(Exception):
        status_code = 503
    attempts = 0
    async def transient(_):
        nonlocal attempts
        attempts += 1
        raise TemporaryFailure("fixture unavailable")
    exhausted = await Agent(provider=AsyncProvider(transient), model="fixture").run(
        "inspect", budget=ExecutionBudget(max_retries=2, retry_backoff_seconds=0))
    assert attempts == 3
    assert exhausted["data"]["error_type"] == "provider_failure"

    class Unauthorized(Exception):
        status_code = 401
    attempts = 0
    async def unauthorized(_):
        nonlocal attempts
        attempts += 1
        raise Unauthorized("synthetic auth failure")
    failed = await Agent(provider=AsyncProvider(unauthorized), model="fixture").run("inspect")
    assert attempts == 1
    assert failed["data"]["error_type"] == "provider_failure"

    class InvalidRequest(Exception):
        status_code = 400
    attempts = 0
    async def invalid_request(_):
        nonlocal attempts
        attempts += 1
        raise InvalidRequest("synthetic invalid request")
    failed = await Agent(provider=AsyncProvider(invalid_request), model="fixture").run(
        "inspect", budget=ExecutionBudget(max_retries=3))
    assert attempts == 1
    assert failed["data"]["error_type"] == "provider_failure"


@pytest.mark.asyncio
async def test_rate_limit_retries_are_counted_at_application_layer():
    class RateLimit(Exception): status_code = 429
    attempts = 0
    async def rate_limited(_):
        nonlocal attempts
        attempts += 1
        if attempts == 1: raise RateLimit("synthetic limit")
        return completion("recovered")
    agent = Agent(provider=AsyncProvider(rate_limited), model="fixture")
    result = await agent.run("inspect", budget=ExecutionBudget(max_retries=1, retry_backoff_seconds=0))
    assert attempts == 2
    assert result["summary"] == "recovered"


@pytest.mark.asyncio
async def test_retry_budget_is_shared_across_model_turns():
    class TemporaryFailure(Exception): status_code = 503
    calls = 0
    async def respond(_):
        nonlocal calls
        calls += 1
        if calls == 1: return completion(None, [call()])
        raise TemporaryFailure("temporary failure")
    class Tool:
        async def search_logs(self, _args): return [{"id": 1, "message": "evidence"}]
    result = await Agent(provider=AsyncProvider(respond), model="fixture", triage_tools=Tool()).run(
        "inspect", budget=ExecutionBudget(max_turns=3, max_retries=1, retry_backoff_seconds=0))
    assert calls == 3
    assert result["data"]["error_type"] == "provider_failure"


@pytest.mark.asyncio
async def test_deadline_during_retry_backoff_does_not_dispatch_another_attempt():
    class TemporaryFailure(Exception):
        status_code = 503
    class Clock:
        now = 0.0
        def __call__(self): return self.now
    clock = Clock()
    attempts = 0
    async def transient(_):
        nonlocal attempts
        attempts += 1
        clock.now = 2.0
        raise TemporaryFailure("fixture unavailable")
    from agent_forge.execution import ExecutionControls
    budget = ExecutionBudget(deadline_seconds=1, max_retries=2)
    controls = ExecutionControls(budget, clock=clock)
    result = await Agent(provider=AsyncProvider(transient), model="fixture").run("inspect", controls=controls)
    assert attempts == 1
    assert result["data"]["error_type"] == "timeout"


@pytest.mark.asyncio
async def test_model_turn_budget_stops_before_extra_provider_dispatch():
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion("once")))
    result = await Agent(provider=provider, model="fixture").run(
        "inspect", budget=ExecutionBudget(max_turns=1))
    assert result["summary"] == "once"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_model_turn_budget_exhausts_after_permitted_tool_turn():
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion(None, [call()])))
    class Tool:
        async def search_logs(self, _args): return [{"id": "x", "message": "fixture"}]
    result = await Agent(provider=provider, model="fixture", triage_tools=Tool()).run(
        "inspect", budget=ExecutionBudget(max_turns=1))
    assert result["data"]["error_type"] == "budget_exhausted"
    assert provider.calls == 1
    assert len(result["steps_executed"]) == 1


@pytest.mark.asyncio
async def test_tool_batch_exhaustion_stops_dispatch_mid_batch():
    tool_calls = [call(args={"service": "payments", "query": "first"}),
                  call(args={"service": "payments", "query": "second"})]
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=completion(None, tool_calls)))
    class OneTool:
        def __init__(self): self.calls = 0
        async def search_logs(self, _args):
            self.calls += 1
            return [{"id": self.calls, "message": "fixture"}]
    adapter = OneTool()
    result = await Agent(provider=provider, model="fixture", triage_tools=adapter).run(
        "inspect", budget=ExecutionBudget(max_calls=1))
    assert result["data"]["error_type"] == "budget_exhausted"
    assert adapter.calls == 1
    assert len(result["steps_executed"]) == 1


@pytest.mark.asyncio
async def test_duplicate_tool_calls_do_not_dispatch_twice_or_bypass_budget():
    count = 0
    async def respond(_):
        nonlocal count
        count += 1
        return completion(None, [call(), call()]) if count == 1 else completion("done")
    provider = AsyncProvider(respond)
    class OneTool:
        def __init__(self): self.calls = 0
        async def search_logs(self, _args):
            self.calls += 1
            return [{"id": 1, "message": "fixture"}]
    adapter = OneTool()
    result = await Agent(provider=provider, model="fixture", triage_tools=adapter).run(
        "inspect", budget=ExecutionBudget(max_calls=1))
    assert adapter.calls == 1
    assert result["summary"] == "done"
    assert len(result["steps_executed"]) == 1


@pytest.mark.asyncio
async def test_failed_tool_consumes_tool_budget_and_does_not_create_successful_evidence():
    outputs = [completion(None, [call()]), completion(None, [call(args={"service":"payments", "query":"second"})])]
    provider = AsyncProvider(lambda _: asyncio.sleep(0, result=outputs.pop(0)))
    class FailingTool:
        def __init__(self): self.calls = 0
        async def search_logs(self, _args):
            self.calls += 1
            raise ValueError("fixture adapter failure")
    adapter = FailingTool()
    result = await Agent(provider=provider, model="fixture", triage_tools=adapter).run(
        "inspect", budget=ExecutionBudget(max_calls=1))
    assert adapter.calls == 1
    assert result["data"]["error_type"] == "budget_exhausted"
    assert result["steps_executed"][0]["status"] == "error"
    assert not result["steps_executed"][0]["result"].get("evidence")


@pytest.mark.asyncio
async def test_sync_provider_slots_remain_occupied_after_await_timeout_until_threads_finish():
    started = threading.Event()
    release = threading.Event()
    state_lock = threading.Lock()
    state = {"started": 0, "finished": 0}
    class SyncProvider:
        chat = None
        def __init__(self): self.chat = NS(completions=NS(create=self.create))
        def create(self, **_kwargs):
            with state_lock:
                state["started"] += 1
                if state["started"] == 4: started.set()
            release.wait(2)
            with state_lock:
                state["finished"] += 1
            return completion("done")
    async def run_one():
        return await Agent(provider=SyncProvider(), model="fixture").run(
            "inspect", budget=ExecutionBudget(model_timeout_seconds=0.02))
    tasks = [asyncio.create_task(run_one()) for _ in range(4)]
    assert await asyncio.to_thread(started.wait, 1)
    results = await asyncio.gather(*tasks)
    assert all(result["data"]["error_type"] == "timeout" for result in results)
    over_limit = await run_one()
    assert over_limit["data"]["error_type"] == "provider_failure"
    with state_lock:
        assert state["started"] == 4
    release.set()
    for _ in range(100):
        with state_lock:
            done = state["finished"] == 4
        if done: break
        await asyncio.sleep(0.001)
    assert done
    recovered = await run_one()
    assert recovered["summary"] == "done"


def _fixture_inputs(budget=None):
    from pathlib import Path
    from agent_forge.domain import ApplicationConfig, InvestigationRequest
    case = json.loads((Path(__file__).parents[1] / "examples/m0-scenarios.json").read_text())[0]
    app = ApplicationConfig.model_validate(case["config"])
    service = next(iter(app.services))
    request = InvestigationRequest(service=service, symptom=case["symptom"], budget=budget or ExecutionBudget())
    return case, app, service, request


@pytest.mark.asyncio
async def test_investigate_deadline_during_provider_returns_timeout():
    from agent_forge.investigation import investigate
    from agent_forge.execution import ExecutionControls
    class Clock:
        now = 0.0
        def __call__(self): return self.now
    clock = Clock()
    case, app, _, request = _fixture_inputs(ExecutionBudget(deadline_seconds=1))
    async def provider(_):
        clock.now = 1.1
        return completion("too late")
    ctx, calls, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                           adapter=MagicMock(), clock=clock)
    assert calls == []
    assert report.termination_reason == "timeout"
    assert report.status == "timeout"


@pytest.mark.asyncio
async def test_investigate_deadline_during_tool_preserves_prior_evidence():
    from agent_forge.investigation import investigate
    class Clock:
        now = 0.0
        def __call__(self): return self.now
    clock = Clock()
    case, app, service, request = _fixture_inputs(ExecutionBudget(deadline_seconds=1, max_turns=1))
    calls = 0
    async def provider(_):
        nonlocal calls
        calls += 1
        return completion(None, [call()])
    adapter = MagicMock()
    async def logs(_args):
        clock.now = 1.1
        return case["logs"]
    adapter.search_logs = AsyncMock(side_effect=logs)
    ctx, records, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                             adapter=adapter, clock=clock)
    assert records and records[0].evidence
    assert records[0].evidence[0].investigation_id == ctx.investigation_id
    assert report.termination_reason == "timeout"
    assert report.status == "partial"


@pytest.mark.asyncio
async def test_investigate_returns_timed_out_tool_execution_record():
    from agent_forge.investigation import investigate
    case, app, _, request = _fixture_inputs(ExecutionBudget(tool_timeout_seconds=0.01))
    calls = 0
    async def provider(_):
        nonlocal calls
        calls += 1
        if calls == 1:
            return completion(None, [call()])
        return completion(json.dumps({"incident_summary":"inconclusive", "observed_facts":[],
                                     "hypotheses":[], "unknowns":["retrieval timed out"],
                                     "recommended_steps":[], "status":"insufficient_evidence"}))
    adapter = MagicMock()
    async def block(_args): await asyncio.Event().wait()
    adapter.search_logs = AsyncMock(side_effect=block)
    _, executions, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                               adapter=adapter)
    assert calls == 2
    assert len(executions) == 1
    assert executions[0].capability == "search_logs"
    assert executions[0].status == "timeout"
    assert executions[0].failure_kind == "tool_timeout"
    assert executions[0].evidence == []
    assert report.status == "insufficient_evidence"


def test_oversized_evidence_item_is_bounded_as_a_whole_record():
    from agent_forge.execution import ExecutionControls
    ctx = context()
    budget = ExecutionBudget(max_evidence_payload_characters=256, max_total_evidence_characters=1_024)
    controls = ExecutionControls(budget)
    raw = {"id": "row-1", "html_url": "https://fixture.invalid/row-1",
           **{f"field_{i}": "x" * 12 for i in range(80)}}
    evidence, = normalize(raw, REGISTRY.entries["search_logs"], ctx, budget=budget, controls=controls)
    assert len(json.dumps(evidence.payload, ensure_ascii=False)) <= budget.max_evidence_payload_characters
    assert evidence.truncated and evidence.retrieval_status == "partial"
    assert evidence.source_reference == "https://fixture.invalid/row-1"
    assert controls.evidence_omitted


@pytest.mark.asyncio
async def test_cumulative_provider_tool_provider_time_consumes_one_deadline():
    from agent_forge.investigation import investigate
    class Clock:
        now = 0.0
        def __call__(self): return self.now
    clock = Clock()
    case, app, service, request = _fixture_inputs(ExecutionBudget(deadline_seconds=1))
    count = 0
    async def provider(kwargs):
        nonlocal count
        count += 1
        if count == 1:
            clock.now += 0.3
            return completion(None, [call()])
        clock.now += 0.8
        return completion(json.dumps({"incident_summary":"late", "observed_facts":[], "hypotheses":[],
                                      "unknowns":["incomplete"], "recommended_steps":[],
                                      "status":"insufficient_evidence"}))
    adapter = MagicMock()
    async def logs(_args):
        clock.now += 0.3
        return case["logs"]
    adapter.search_logs = AsyncMock(side_effect=logs)
    ctx, records, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                             adapter=adapter, clock=clock)
    assert count == 2
    assert records[0].evidence
    assert report.termination_reason == "timeout"
    assert report.status == "partial"


@pytest.mark.asyncio
async def test_investigate_retry_backoff_uses_remaining_overall_deadline():
    from agent_forge.investigation import investigate
    class Clock:
        now = 0.0
        def __call__(self): return self.now
    class TemporaryFailure(Exception): status_code = 503
    clock, attempts = Clock(), 0
    case, app, _, request = _fixture_inputs(ExecutionBudget(deadline_seconds=1, max_retries=3))
    async def provider(_):
        nonlocal attempts
        attempts += 1
        clock.now = 1.1
        raise TemporaryFailure("unavailable")
    _, _, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                     adapter=MagicMock(), clock=clock)
    assert attempts == 1
    assert report.termination_reason == "timeout"


@pytest.mark.asyncio
async def test_redaction_and_aggregate_evidence_limit_are_visible_before_model_call():
    from agent_forge.investigation import investigate
    case, app, _, request = _fixture_inputs(ExecutionBudget(
        max_evidence_payload_characters=256, max_total_evidence_characters=1_024))
    model_inputs = []
    async def provider(kwargs):
        model_inputs.append(json.dumps(kwargs["messages"], default=str))
        if len(model_inputs) == 1:
            return completion(None, [call()])
        return completion(json.dumps({"incident_summary":"uncertain", "observed_facts":[], "hypotheses":[],
                                     "unknowns":["insufficient"], "recommended_steps":[],
                                     "status":"insufficient_evidence"}))
    adapter = MagicMock()
    adapter.search_logs = AsyncMock(return_value=[
        {"id": i, "html_url": f"https://fixture.invalid/log/{i}",
         "api_key": "SYNTHETIC_SECRET_DO_NOT_SEND",
         "private_key": "-----BEGIN PRIVATE KEY-----\nSYNTHETIC_PEM_BODY\n-----END PRIVATE KEY-----",
         "message": "Bearer synthetic-token-123 ghp_123456789012345678901234567890123456 "
                    "-----BEGIN RSA PRIVATE KEY-----\nSYNTHETIC_MESSAGE_PEM\n-----END RSA PRIVATE KEY----- "
                    + ("x" * 300)}
        for i in range(10)])
    ctx, executions, report = await investigate(request, app, REGISTRY, AsyncProvider(provider), "fixture",
                                                 adapter=adapter)
    assert len(executions[0].evidence) < 10
    assert "evidence_omitted" in model_inputs[1]
    assert "SYNTHETIC_SECRET_DO_NOT_SEND" not in model_inputs[1]
    assert "synthetic-token-123" not in model_inputs[1]
    assert "ghp_123456789012345678901234567890123456" not in model_inputs[1]
    assert "SYNTHETIC_PEM_BODY" not in model_inputs[1]
    assert "SYNTHETIC_MESSAGE_PEM" not in model_inputs[1]
    assert "BEGIN PRIVATE KEY" not in model_inputs[1]
    assert "BEGIN RSA PRIVATE KEY" not in model_inputs[1]
    assert executions[0].evidence[0].redacted_fields
    assert executions[0].evidence[0].truncated
    assert executions[0].evidence[0].retrieval_status == "partial"
    assert executions[0].evidence[0].application_id == ctx.application_id
    assert executions[0].evidence[0].investigation_id == ctx.investigation_id
    assert executions[0].evidence[0].source_reference == "https://fixture.invalid/log/0"
    assert "SYNTHETIC_SECRET_DO_NOT_SEND" not in report.model_dump_json()


def test_redacted_only_evidence_has_redacted_retrieval_status():
    ctx = context()
    evidence, = normalize({"id": "fixture", "api_key": "SYNTHETIC_SECRET", "message": "safe"},
                         REGISTRY.entries["search_logs"], ctx)
    assert evidence.retrieval_status == "redacted"
    assert evidence.redacted_fields == ["api_key"]


@pytest.mark.asyncio
async def test_tool_failure_text_is_not_forwarded_to_model():
    seen = []
    count = 0
    async def provider(kwargs):
        nonlocal count
        count += 1
        seen.append(json.dumps(kwargs["messages"], default=str))
        return completion(None, [call()]) if count == 1 else completion("done")
    class SensitiveFailure:
        async def search_logs(self, _args):
            raise RuntimeError("SYNTHETIC_PRIVATE_FAILURE_VALUE")
    result = await Agent(provider=AsyncProvider(provider), model="fixture",
                         triage_tools=SensitiveFailure()).run("inspect")
    assert result["summary"] == "done"
    assert "SYNTHETIC_PRIVATE_FAILURE_VALUE" not in "".join(seen)


@pytest.mark.asyncio
async def test_investigate_shares_budget_and_returns_evidence_after_provider_failure():
    from pathlib import Path
    from agent_forge.domain import ApplicationConfig, InvestigationRequest
    from agent_forge.investigation import investigate
    case = json.loads((Path(__file__).parents[1] / "examples/m0-scenarios.json").read_text())[0]
    app = ApplicationConfig.model_validate(case["config"])
    service = next(iter(app.services))
    adapter = MagicMock()
    adapter.search_logs = AsyncMock(return_value=case["logs"])
    async def fail_after_tool(kwargs):
        if kwargs["messages"][0]["role"] == "system" and len(kwargs["messages"]) == 2:
            call = NS(id="fixture-call", function=NS(name="search_logs", arguments=json.dumps(
                {"service": service, "query": "failure"})))
            return completion(None, [call])
        raise RuntimeError("fixture provider failure")
    result = await investigate(InvestigationRequest(service=service, symptom=case["symptom"]),
                               app, REGISTRY, AsyncProvider(fail_after_tool), "fixture", adapter=adapter)
    ctx, calls, report = result
    assert calls and calls[0].evidence
    assert calls[0].evidence[0].investigation_id == ctx.investigation_id
    assert report.status == "partial"
    assert report.termination_reason == "provider_failure"
