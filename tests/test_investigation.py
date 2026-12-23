import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest
from agent_forge.domain import ApplicationConfig, InvestigationRequest, InvestigationReport
from agent_forge.investigation import investigate
from agent_forge.registry import REGISTRY, CapabilityRegistry
from agent_forge.tools.triage_tools import TriageTools


CASES = json.loads((Path(__file__).resolve().parents[1] / "examples/m0-scenarios.json").read_text())


def exercise(case, *, name="search_logs", args=None, fail=False, bad_ref=False):
    app = ApplicationConfig.model_validate(case["config"])
    service = next(iter(app.services))
    request = InvestigationRequest(service=service, symptom=case["symptom"])
    adapter = MagicMock()
    adapter.search_logs = AsyncMock(return_value=case["logs"], side_effect=RuntimeError if fail else None)

    def respond(messages, **kwargs):
        if len(messages) == 2:
            function = NS(name=name, arguments=json.dumps(args if args is not None else
                                                          {"service": service, "query": "failure"}))
            message = NS(tool_calls=[NS(id="call", function=function)])
        else:
            records = json.loads(messages[-1]["content"]).get("evidence", [])
            facts = [{"statement": e["payload"]["message"], "supporting_evidence": [
                "wrong" if bad_ref else e["evidence_id"]]} for e in records]
            message = NS(tool_calls=[], content=json.dumps(dict(incident_summary="Fixture observation",
                         observed_facts=facts, hypotheses=[], unknowns=[], recommended_steps=[], status="complete")))
        return NS(choices=[NS(message=message)])
    provider = MagicMock()
    provider.chat.completions.create.side_effect = respond
    return asyncio.run(investigate(request, app, REGISTRY, provider, "fixture", adapter=adapter)), adapter


@pytest.mark.parametrize("case", CASES)
def test_application(case):
    (ctx, calls, report), _ = exercise(case)
    e, = calls[0].evidence
    assert report.status == "complete"
    assert report.observed_facts[0].supporting_evidence == [e.evidence_id]
    assert e.application_id == ctx.application_id
    assert e.event_timestamp is None and e.source_reference is None
    assert e.resource_id == str(case["logs"][0]["id"])
    for field in ("investigation_id", "application_id", "service"):
        with pytest.raises(ValueError):
            report.check(ctx.model_copy(update={field: "other"}), [e])


@pytest.mark.parametrize("options", [
    {"name": "unknown"}, {"name": "get_active_alerts"}, {"args": {"service": "payments"}},
    {"args": {"service": "other", "query": "errors"}}, {"fail": True},
])
def test_failed_retrieval(options):
    (_, calls, report), adapter = exercise(CASES[0], **options)
    assert calls[0].status == "error" and not calls[0].evidence
    assert report.status == "insufficient_evidence" and report.unknowns
    if not options.get("fail"):
        adapter.search_logs.assert_not_awaited()


def test_invalid_citation():
    (_, _, report), _ = exercise(CASES[0], bad_ref=True)
    assert report.status == "partial" and not report.observed_facts


def test_registry_and_bindings(monkeypatch):
    entry = REGISTRY.entries["search_logs"]
    with pytest.raises(ValueError):
        CapabilityRegistry([entry, entry])
    monkeypatch.setenv("PAYMENTS_REPOSITORY", "fixture/payments")
    assert TriageTools()._repository("payments") == "fixture/payments"
    for case in CASES:
        config = ApplicationConfig.model_validate(case["config"])
        assert TriageTools(config.services)._mcp_url(config.application_id) == "https://fixture.invalid/mcp"
