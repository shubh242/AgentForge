from dataclasses import dataclass
import asyncio
import re
import os
import json
from typing import Any
from dotenv import load_dotenv

from .legacy_prompt import LEGACY_INSTRUCTIONS
from .registry import REGISTRY
from .tools.triage_tools import TriageTools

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
            from openai import OpenAI
            self.llm_client = OpenAI(
                base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1"),
                api_key="ollama",
            )
            self.model = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
        elif self.llm_provider == "openrouter" and self.openrouter_api_key:
            from openai import OpenAI
            # OpenRouter's API is OpenAI-compatible.  The free router filters
            # to models that support the requested capabilities, including
            # function calling for the AgentForge MCP tool loop.
            self.llm_client = OpenAI(
                base_url="https://openrouter.ai/api/v1",
                api_key=self.openrouter_api_key,
            )
            self.model = os.environ.get("OPENROUTER_MODEL", "openrouter/free")
        elif self.llm_provider == "gemini" and self.gemini_api_key:
            from openai import OpenAI
            self.llm_client = OpenAI(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                api_key=self.gemini_api_key,
            )
            self.model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
        elif self.llm_provider == "groq" and self.groq_api_key:
            from groq import Groq
            self.llm_client = Groq(api_key=self.groq_api_key)
            # Keep provider model selection configurable: model availability is
            # account-specific and providers retire model IDs over time.
            self.model = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
        elif self.llm_provider == "openai" and self.openai_api_key:
            from openai import OpenAI
            self.llm_client = OpenAI(api_key=self.openai_api_key)
            self.model = "gpt-4o-mini"
        else:
            self.llm_client = None
            self.model = None

    def get_tool_definitions(self) -> list[dict]:
        return [{"type": "function", "function": {"name": d.identifier, "description": d.description,
                 "parameters": d.input_schema.model_json_schema()}} for d in self.registry.entries.values()
                if d.identifier in self.allowed]

    async def run(self, task: str, *, instructions: str | None = None, max_steps: int = 6, max_calls: int = 48) -> dict[str, Any]:
        """
        Execute the planning loop: plan -> pick tool -> call -> observe -> repeat
        until done. Specializes in producing a Slack incident root-cause report.
        """
        if not self.llm_client:
            raise ValueError("No LLM provider is configured. Use local Ollama (default), or explicitly set LLM_PROVIDER to gemini, openrouter, groq, or openai and configure its API key.")


        total_prompt_tokens = 0
        total_completion_tokens = 0

        system_prompt = instructions or LEGACY_INSTRUCTIONS

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task}
        ]

        steps_executed = []

        for step in range(max_steps):
            import time
            import re
            
            response = None
            max_retries = 5
            for retry_attempt in range(max_retries):
                try:
                    response = self.llm_client.chat.completions.create(
                        model=self.model,
                        messages=messages,
                        tools=self.get_tool_definitions(),
                        tool_choice="auto",
                        temperature=0.0
                    )
                    if self.llm_request_interval_seconds:
                        # Evaluation uses this to remain within provider rate
                        # limits between planning, tool-use, and final-answer calls.
                        await asyncio.sleep(self.llm_request_interval_seconds)
                    break
                except Exception as e:
                    err_msg = str(e)
                    is_rate_limit = False
                    
                    if hasattr(e, "status_code") and e.status_code == 429:
                        is_rate_limit = True
                    elif "429" in err_msg or "rate limit" in err_msg.lower() or "tpm" in err_msg.lower():
                        is_rate_limit = True
                        
                    if is_rate_limit and not self.retry_rate_limits:
                        # Free-router 429 responses commonly indicate the
                        # account's daily allowance is exhausted. Retrying
                        # cannot recover it and only burns evaluation time.
                        print("OpenRouter rate limit reached; stopping this run.")
                        return {
                            "task": task,
                            "steps_executed": steps_executed,
                            "summary": "Evaluation stopped because the OpenRouter free-model quota was reached.",
                            "usage": {
                                "prompt_tokens": total_prompt_tokens,
                                "completion_tokens": total_completion_tokens,
                                "total_tokens": total_prompt_tokens + total_completion_tokens,
                            },
                            "data": {"error": err_msg, "error_type": "rate_limit"},
                        }
                    if is_rate_limit and retry_attempt < max_retries - 1:
                        wait_seconds = 2.0
                        match = re.search(r"try again in (\d+(?:\.\d+)?)s", err_msg)
                        if match:
                            try:
                                wait_seconds = float(match.group(1)) + 0.5
                            except ValueError:
                                pass
                        else:
                            wait_seconds = 2.0 ** (retry_attempt + 1)
                            
                        print(f"Rate limit hit (429). Retrying in {wait_seconds:.2f} seconds... (Attempt {retry_attempt + 1}/{max_retries})")
                        await asyncio.sleep(wait_seconds)
                    else:
                        print("LLM request failed")
                        error_type = "rate_limit" if is_rate_limit else "llm_error"
                        return {
                            "task": task,
                            "steps_executed": steps_executed,
                            "summary": f"Failed to complete task due to LLM error: {e}",
                            "usage": {
                                "prompt_tokens": total_prompt_tokens,
                                "completion_tokens": total_completion_tokens,
                                "total_tokens": total_prompt_tokens + total_completion_tokens
                            },
                            "data": {"error": str(e), "error_type": error_type}
                        }

            if response is None:
                return {
                    "task": task,
                    "steps_executed": steps_executed,
                    "summary": "Failed to complete task: LLM did not return a response after multiple retries.",
                    "usage": {
                        "prompt_tokens": total_prompt_tokens,
                        "completion_tokens": total_completion_tokens,
                        "total_tokens": total_prompt_tokens + total_completion_tokens
                    },
                    "data": {"error": "LLM did not return a response after multiple retries."}
                }

            if getattr(response, "usage", None):
                total_prompt_tokens += getattr(response.usage, "prompt_tokens", 0)
                total_completion_tokens += getattr(response.usage, "completion_tokens", 0)

            choices = getattr(response, "choices", None)
            if not choices:
                return {
                    "task": task,
                    "steps_executed": steps_executed,
                    "summary": "Provider returned an empty completion; the evaluation result is invalid.",
                    "usage": {
                        "prompt_tokens": total_prompt_tokens,
                        "completion_tokens": total_completion_tokens,
                        "total_tokens": total_prompt_tokens + total_completion_tokens,
                    },
                    "data": {"error": "Completion response contained no choices.", "error_type": "malformed_provider_response"},
                }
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
                return {
                    "task": task,
                    "steps_executed": steps_executed,
                    "summary": message.content or "",
                    "usage": {
                        "prompt_tokens": total_prompt_tokens,
                        "completion_tokens": total_completion_tokens,
                        "total_tokens": total_prompt_tokens + total_completion_tokens
                    },
                    "data": {}
                }

            seen_calls_this_turn = set()
            for tool_call in message.tool_calls:
                if len(steps_executed) >= max_calls:
                    return {"summary": "Tool budget exhausted", "steps_executed": steps_executed,
                            "usage": {"prompt_tokens": total_prompt_tokens, "completion_tokens": total_completion_tokens},
                            "data": {"error_type": "budget"}}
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
                        result = await self.call_tool(ToolCall(tool=tool_name, args=tool_args))
                        status = "success"
                    except Exception as e:
                        result = {"error": str(e)}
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

        return {
            "task": task,
            "steps_executed": steps_executed,
            "summary": "Maximum execution steps reached without a final response.",
            "usage": {
                "prompt_tokens": total_prompt_tokens,
                "completion_tokens": total_completion_tokens,
                "total_tokens": total_prompt_tokens + total_completion_tokens
            },
            "data": {}
        }

    async def call_tool(self, decision: ToolCall) -> dict[str, Any]:
        return await self.registry.execute(self.triage, decision.tool, decision.args, self.allowed)
