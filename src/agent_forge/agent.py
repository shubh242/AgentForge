from dataclasses import dataclass
import asyncio
import re
import os
import json
import inspect
import threading
from typing import Any
from dotenv import load_dotenv

from .legacy_prompt import LEGACY_INSTRUCTIONS
from .domain import ExecutionBudget, ToolExecutionResult
from .execution import ExecutionCancelled, ExecutionControls, await_with_controls, bounded_text
from .registry import REGISTRY
from .tools.triage_tools import TriageTools

_SYNC_PROVIDER_SLOTS = threading.BoundedSemaphore(4)

load_dotenv()

@dataclass
class ToolCall:
    tool: str
    args: dict[str, Any]

class Agent:
    def __init__(
        self,
        use_llm: bool = True,
        triage_tools: Any | None = None,
        llm_request_interval_seconds: float = 0.0,
        *, provider=None, model: str | None = None,
    ) -> None:
        # Dependency injection keeps live connector tests isolated without
        # changing the production tool contract.
        self.registry = REGISTRY
        self.allowed = REGISTRY.entries
        self.triage = triage_tools or TriageTools()
        self.llm_request_interval_seconds = llm_request_interval_seconds
        if provider is not None:
            self.llm_client, self.model = provider, model
            self.retry_rate_limits = True
            return
        self.llm_provider = os.environ.get("LLM_PROVIDER", "ollama").lower()
        self.groq_api_key = os.environ.get("GROQ_API_KEY")
        self.openai_api_key = os.environ.get("OPENAI_API_KEY")
        self.openrouter_api_key = os.environ.get("OPENROUTER_API_KEY")
        self.gemini_api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.use_llm = use_llm

        self.retry_rate_limits = self.llm_provider != "openrouter"

        if self.llm_provider == "ollama":
            # Ollama runs open-weight models locally, so evaluation creates no
            # per-token provider charges. Its OpenAI-compatible endpoint also
            # supports the existing chat-completions tool-calling interface.
            from openai import AsyncOpenAI
            self.llm_client = AsyncOpenAI(
                base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
                api_key="ollama",
                max_retries=0,
            )
            self.model = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
        elif self.llm_provider == "openrouter" and self.openrouter_api_key:
            from openai import AsyncOpenAI
            # OpenRouter's API is OpenAI-compatible.  The free router filters
            # to models that support the requested capabilities, including
            # function calling for the AgentForge MCP tool loop.
            self.llm_client = AsyncOpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=self.openrouter_api_key,
                max_retries=0,
            )
            self.model = os.environ.get("OPENROUTER_MODEL", "openrouter/free")
        elif self.llm_provider == "gemini" and self.gemini_api_key:
            from openai import AsyncOpenAI
            self.llm_client = AsyncOpenAI(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                api_key=self.gemini_api_key,
                max_retries=0,
            )
            self.model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
        elif self.llm_provider == "groq" and self.groq_api_key:
            from groq import AsyncGroq
            self.llm_client = AsyncGroq(api_key=self.groq_api_key, timeout=30.0, max_retries=0)
            # Keep provider model selection configurable: model availability is
            # account-specific and providers retire model IDs over time.
            self.model = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
        elif self.llm_provider == "openai" and self.openai_api_key:
            from openai import AsyncOpenAI
            self.llm_client = AsyncOpenAI(api_key=self.openai_api_key, timeout=30.0, max_retries=0)
            self.model = "gpt-4o-mini"
        else:
            self.llm_client = None
            self.model = None

    def get_tool_definitions(self) -> list[dict]:
        return [{"type": "function", "function": {"name": d.identifier, "description": d.description,
                 "parameters": d.input_schema.model_json_schema()}} for d in self.registry.entries.values()
                if d.identifier in self.allowed]

    async def run(
        self,
        task: str,
        *,
        instructions: str | None = None,
        max_steps: int = 6,
        max_calls: int = 48,
        budget: ExecutionBudget | None = None,
        cancellation_event: asyncio.Event | None = None,
        controls: ExecutionControls | None = None,
    ) -> dict[str, Any]:
        """
        Execute the planning loop: plan -> pick tool -> call -> observe -> repeat
        until done. Specializes in producing a Slack incident root-cause report.
        """
        if not self.llm_client:
            raise ValueError("No LLM provider is configured. Use local Ollama (default), or explicitly set LLM_PROVIDER to gemini, openrouter, groq, or openai and configure its API key.")


        # ``budget`` is optional so the M0 entry points retain their original
        # limits.  New callers can pass the shared contract directly.
        if controls is not None:
            budget = controls.budget
            cancellation_event = controls.cancellation_event
        if budget is not None:
            max_steps = min(max_steps, budget.max_turns)
            max_calls = min(max_calls, budget.max_calls)
        else:
            budget = ExecutionBudget(max_turns=max_steps, max_calls=max_calls)

        total_prompt_tokens = 0
        total_completion_tokens = 0
        controls = controls or ExecutionControls(budget, cancellation_event)

        system_prompt = instructions or LEGACY_INSTRUCTIONS

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task}
        ]

        steps_executed = []

        def usage() -> dict[str, int]:
            return {
                "prompt_tokens": total_prompt_tokens,
                "completion_tokens": total_completion_tokens,
                "total_tokens": total_prompt_tokens + total_completion_tokens,
                "turns": len([message for message in messages if getattr(message, "role", None) == "assistant"]),
                "tool_calls": len(steps_executed),
            }

        def terminal_error(error_type: str, summary: str, error: str | None = None) -> dict[str, Any]:
            controls.termination_reason = error_type
            data: dict[str, Any] = {"error_type": error_type}
            if error:
                data["error"] = error
            return {"task": task, "steps_executed": steps_executed,
                    "summary": summary, "usage": usage(), "data": data}

        def remaining_seconds() -> float:
            return controls.remaining()

        def provider_input_characters() -> int:
            # Provider message objects can be SDK classes, dicts, or test
            # doubles.  ``default=str`` makes this accounting deterministic
            # without depending on a particular provider SDK.
            return len(json.dumps(messages, default=str, ensure_ascii=False))

        async def controlled_sleep(seconds: float) -> None:
            remaining = remaining_seconds()
            if remaining <= 0:
                raise TimeoutError("Execution deadline exceeded")
            await await_with_controls(asyncio.sleep(min(seconds, remaining)),
                                      timeout_seconds=remaining,
                                      cancellation_event=cancellation_event)

        async def create_completion():
            remaining = remaining_seconds()
            if remaining <= 0:
                raise TimeoutError("Execution deadline exceeded")
            create = self.llm_client.chat.completions.create
            kwargs = dict(model=self.model, messages=messages, tools=self.get_tool_definitions(),
                          tool_choice="auto", temperature=0.0,
                          timeout=min(budget.model_timeout_seconds, remaining))
            if inspect.iscoroutinefunction(create):
                work = create(**kwargs)
            else:
                if not _SYNC_PROVIDER_SLOTS.acquire(blocking=False):
                    raise RuntimeError("Synchronous provider capacity exhausted")
                slot_lock = threading.Lock()
                slot_state = {"claimed": False, "released": False}
                def sync_request():
                    with slot_lock:
                        if slot_state["released"]:
                            raise RuntimeError("Synchronous provider request cancelled before start")
                        slot_state["claimed"] = True
                    try:
                        return create(**kwargs)
                    finally:
                        with slot_lock:
                            if not slot_state["released"]:
                                slot_state["released"] = True
                                _SYNC_PROVIDER_SLOTS.release()
                work = asyncio.to_thread(sync_request)
                try:
                    return await await_with_controls(work,
                        timeout_seconds=min(budget.model_timeout_seconds, remaining),
                        cancellation_event=cancellation_event)
                finally:
                    with slot_lock:
                        if not slot_state["claimed"] and not slot_state["released"]:
                            slot_state["released"] = True
                            _SYNC_PROVIDER_SLOTS.release()
            return await await_with_controls(work,
                timeout_seconds=min(budget.model_timeout_seconds, remaining),
                cancellation_event=cancellation_event)

        for step in range(max_steps):
            if cancellation_event is not None and cancellation_event.is_set():
                return terminal_error("cancelled", "Execution cancelled by caller.")
            if controls.remaining() <= 0:
                return terminal_error("timeout", "Execution deadline exceeded.")
            if controls.model_turns >= budget.max_turns:
                return terminal_error("budget_exhausted", "Model turn budget exhausted.")
            controls.model_turns += 1
            if cancellation_event is not None and cancellation_event.is_set():
                return terminal_error("cancelled", "Execution cancelled by caller.")
            if remaining_seconds() <= 0:
                return terminal_error("timeout", "Execution deadline exceeded.")
            if provider_input_characters() > budget.max_provider_input_characters:
                return terminal_error("budget_exhausted", "Provider input character budget exhausted.")
            if total_prompt_tokens + total_completion_tokens >= budget.max_total_tokens:
                return terminal_error("budget_exhausted", "Token budget exhausted.")

            response = None
            max_retries = budget.max_retries + 1
            for retry_attempt in range(max_retries):
                try:
                    response = await create_completion()
                    if controls.remaining() <= 0:
                        return terminal_error("timeout", "Investigation deadline exceeded during provider execution.")
                    if self.llm_request_interval_seconds:
                        # Evaluation uses this to remain within provider rate
                        # limits between planning, tool-use, and final-answer calls.
                        await controlled_sleep(self.llm_request_interval_seconds)
                    break
                except ExecutionCancelled:
                    return terminal_error("cancelled", "Execution cancelled by caller.")
                except TimeoutError:
                    return terminal_error("timeout", "Model invocation timed out or execution deadline exceeded.")
                except Exception as e:
                    err_msg = str(e)
                    status_code = getattr(e, "status_code", None)
                    retryable = (status_code == 429 or status_code in (408, 409) or
                                 (isinstance(status_code, int) and status_code >= 500) or
                                 type(e).__name__ in {"APIConnectionError", "APITimeoutError"})
                    is_rate_limit = status_code == 429
                    
                    if "429" in err_msg or "rate limit" in err_msg.lower() or "tpm" in err_msg.lower():
                        is_rate_limit = True
                    retryable = retryable or is_rate_limit
                        
                    if is_rate_limit and not self.retry_rate_limits:
                        # Free-router 429 responses commonly indicate the
                        # account's daily allowance is exhausted. Retrying
                        # cannot recover it and only burns evaluation time.
                        print("OpenRouter rate limit reached; stopping this run.")
                        return terminal_error("rate_limit", "Evaluation stopped because the provider rate limit was reached.")
                    if retryable and retry_attempt < max_retries - 1 and controls.retries < budget.max_retries:
                        controls.retries += 1
                        wait_seconds = budget.retry_backoff_seconds * (2 ** retry_attempt)
                        match = re.search(r"try again in (\d+(?:\.\d+)?)s", err_msg) if is_rate_limit else None
                        if match:
                            try:
                                wait_seconds = float(match.group(1)) + 0.5
                            except ValueError:
                                pass
                        else:
                            wait_seconds = max(wait_seconds, budget.retry_backoff_seconds)
                            
                        print(f"Retryable provider failure. Retrying in {wait_seconds:.2f} seconds... (Attempt {retry_attempt + 1}/{max_retries})")
                        try:
                            await controlled_sleep(wait_seconds)
                        except ExecutionCancelled:
                            return terminal_error("cancelled", "Execution cancelled by caller.")
                        except TimeoutError:
                            return terminal_error("timeout", "Execution deadline exceeded while waiting to retry.")
                    else:
                        print("LLM request failed")
                        error_type = "rate_limit" if is_rate_limit else "provider_failure"
                        return terminal_error(error_type, f"Provider request failed ({type(e).__name__}).")

            if response is None:
                return terminal_error("provider_failure", "Failed to complete task: LLM did not return a response after multiple retries.",
                                      "LLM did not return a response after multiple retries.")

            if getattr(response, "usage", None):
                total_prompt_tokens += getattr(response.usage, "prompt_tokens", 0)
                total_completion_tokens += getattr(response.usage, "completion_tokens", 0)
            if total_prompt_tokens + total_completion_tokens > budget.max_total_tokens:
                return terminal_error("budget_exhausted", "Token budget exhausted.")

            choices = getattr(response, "choices", None)
            if not choices:
                return terminal_error("malformed_provider_response", "Provider returned an empty completion; the evaluation result is invalid.",
                                      "Completion response contained no choices.")
            choice = choices[0]
            message = choice.message
            if getattr(message, "tool_calls", None):
                unique_tool_calls = []
                seen_signatures = set()
                for tool_call in message.tool_calls:
                    tool_name = tool_call.function.name
                    try:
                        tool_args = json.loads(tool_call.function.arguments)
                    except Exception:
                        tool_args = {}
                    try:
                        norm_args = json.dumps(tool_args, sort_keys=True)
                    except Exception:
                        norm_args = str(tool_args)
                    sig = (tool_name, norm_args)
                    if sig not in seen_signatures:
                        seen_signatures.add(sig)
                        unique_tool_calls.append(tool_call)
                message.tool_calls = unique_tool_calls

            messages.append(message)

            if not getattr(message, "tool_calls", None):
                summary, truncated = bounded_text(message.content or "", budget.max_provider_output_characters)
                controls.termination_reason = "complete"
                return {
                    "task": task,
                    "steps_executed": steps_executed,
                    "summary": summary,
                    "usage": usage(),
                    "data": {"output_truncated": truncated} if truncated else {}
                }

            seen_calls_this_turn = set()
            for tool_call in message.tool_calls:
                if controls.tool_calls >= budget.max_calls or len(steps_executed) >= max_calls:
                    return terminal_error("budget_exhausted", "Tool execution budget exhausted.")
                tool_name = tool_call.function.name
                try:
                    tool_args = json.loads(tool_call.function.arguments)
                except Exception:
                    tool_args = {}

                # Deduplicate within the same response turn
                try:
                    norm_args = json.dumps(tool_args, sort_keys=True)
                except Exception:
                    norm_args = str(tool_args)
                sig = (tool_name, norm_args)
                
                if sig in seen_calls_this_turn:
                    print(f"Skipping duplicate tool call in the same turn: {tool_name}")
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": tool_name,
                        "content": json.dumps({"error": "Duplicate tool call in the same turn. Result omitted."})
                    })
                    continue
                seen_calls_this_turn.add(sig)

                # Check if this tool call has been executed in a previous turn
                prev_match = None
                occurrences = 0
                for prev in steps_executed:
                    try:
                        prev_norm = json.dumps(prev["args"], sort_keys=True)
                    except Exception:
                        prev_norm = str(prev["args"])
                    if prev["tool"] == tool_name and prev_norm == norm_args:
                        prev_match = prev
                        occurrences += 1

                if occurrences >= 2:
                    print(f"Intercepting repeated tool call to prevent infinite loop: {tool_name}")
                    result = {
                        "error": (
                            f"You have already called '{tool_name}' with these arguments {tool_args} {occurrences} times. "
                            "It has returned the same result. Please do not call it again. "
                            "Refine your planning or output your final summary."
                        )
                    }
                    status = "error"
                elif prev_match is not None:
                    print(f"Reusing cached result for tool call: {tool_name}")
                    result = prev_match["result"]
                    status = prev_match["status"]
                else:
                    print(f"Step {len(steps_executed) + 1}: Planning to call tool '{tool_name}'")
                    try:
                        if cancellation_event is not None and cancellation_event.is_set():
                            raise ExecutionCancelled("Execution cancelled")
                        if controls.remaining() <= 0:
                            raise TimeoutError("Investigation deadline exceeded")
                        if controls.tool_calls >= budget.max_calls:
                            return terminal_error("budget_exhausted", "Tool execution budget exhausted.")
                        controls.tool_calls += 1
                        result = await await_with_controls(
                            self.call_tool(ToolCall(tool=tool_name, args=tool_args)),
                            timeout_seconds=min(budget.tool_timeout_seconds, controls.remaining()),
                            cancellation_event=cancellation_event)
                        if not hasattr(self, "ctx"):
                            result_text, was_truncated = bounded_text(json.dumps(result, default=str),
                                                                      budget.max_evidence_payload_characters)
                            if was_truncated:
                                result = {"_agentforge_truncated": True, "content": result_text}
                        status = "success"
                    except ExecutionCancelled:
                        controls.termination_reason = "cancelled"
                        if hasattr(self, "executions"):
                            self.executions.append(ToolExecutionResult(
                                capability=tool_name, status="cancelled", failure_kind="cancelled"))
                        return terminal_error("cancelled", "Execution cancelled by caller.")
                    except TimeoutError:
                        controls.termination_reason = "timeout"
                        result = {"error": "Tool execution timed out", "retrieval_status": "timed_out"}
                        status = "timeout"
                        if hasattr(self, "executions"):
                            self.executions.append(ToolExecutionResult(
                                capability=tool_name, status="timeout", failure_kind="tool_timeout"))
                    except Exception as e:
                        result = {"error": "Tool execution failed", "failure_type": type(e).__name__}
                        status = "error"

                steps_executed.append({
                    "tool": tool_name,
                    "args": tool_args,
                    "status": status,
                    "result": result
                })

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": tool_name,
                    "content": json.dumps(result)
                })
                if cancellation_event is not None and cancellation_event.is_set():
                    return terminal_error("cancelled", "Execution cancelled by caller.")
                if controls.remaining() <= 0:
                    return terminal_error("timeout", "Investigation deadline exceeded during tool execution.")

        return terminal_error("budget_exhausted", "Model-turn budget exhausted before a final response.")

    async def call_tool(self, decision: ToolCall) -> dict[str, Any]:
        return await self.registry.execute(self.triage, decision.tool, decision.args, self.allowed)
