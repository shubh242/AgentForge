from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent_forge.agent import Agent


class Completion:
    def __init__(self, content=None, tool_calls=None):
        self.choices = [MagicMock(message=MagicMock(content=content, tool_calls=tool_calls or []))]
        self.usage = MagicMock(prompt_tokens=10, completion_tokens=10)


class EmptyCompletion:
    choices = None
    usage = MagicMock(prompt_tokens=0, completion_tokens=0)


class LiveToolsStub:
    async def get_active_alerts(self, _args):
        return [{"alert_name": "PaymentFailure", "severity": "warning"}]

    async def search_logs(self, _args):
        return [{"event": "payment_failed", "message": "gateway_timeout"}]

    async def get_recent_commits(self, _args):
        return []

    async def get_commit_files(self, _args):
        return [{"filename": "src/payments.py", "changes": 12}]

    async def get_commit_diff(self, _args):
        return {"commit_hash": "95c8ece", "diff": "diff --git", "truncated": False, "total_characters": 10}

    async def get_recent_issues(self, _args):
        return []

    async def get_recent_pull_requests(self, _args):
        return [{"number": 42, "title": "Retry gateway requests"}]

    async def get_pull_request_files(self, _args):
        return [{"filename": "src/payments.py", "changes": 12}]

    async def get_pull_request_reviews(self, _args):
        return []

    async def get_pull_request_diff(self, _args):
        return {"pull_request": 42, "diff": "diff --git", "truncated": False, "total_characters": 10}


def tool_call(call_id: str, name: str, arguments: str):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


@pytest.mark.anyio
async def test_agent_calls_only_live_operational_tools():
    agent = Agent(triage_tools=LiveToolsStub())
    client = MagicMock()
    client.chat.completions.create.side_effect = [
        Completion(tool_calls=[
            tool_call("alerts", "get_active_alerts", '{"service": "payments"}'),
            tool_call("logs", "search_logs", '{"service": "payments", "query": "gateway_timeout"}'),
        ]),
        Completion(content="A payment timeout is firing; inspect the gateway."),
    ]
    agent.llm_client = client

    result = await agent.run("Triage payments gateway timeout")

    assert [step["tool"] for step in result["steps_executed"]] == ["get_active_alerts", "search_logs"]
    assert "timeout" in result["summary"]
    assert {item["function"]["name"] for item in agent.get_tool_definitions()} == {
        "get_active_alerts", "search_logs", "search_runbooks", "get_recent_commits", "get_recent_issues",
        "get_commit_files", "get_commit_diff",
        "get_recent_pull_requests", "get_pull_request_files", "get_pull_request_reviews", "get_pull_request_diff",
    }


@pytest.mark.anyio
async def test_agent_dispatches_pull_request_diff_tool():
    agent = Agent(triage_tools=LiveToolsStub())

    result = await agent.call_tool(
        type("Decision", (), {"tool": "get_pull_request_diff", "args": {"service": "payments", "number": 42}})()
    )

    assert result["pull_request"] == 42
    assert result["truncated"] is False


@pytest.mark.anyio
async def test_agent_dispatches_commit_diff_tool():
    agent = Agent(triage_tools=LiveToolsStub())

    result = await agent.call_tool(
        type("Decision", (), {"tool": "get_commit_diff", "args": {"service": "payments", "commit_hash": "95c8ece"}})()
    )

    assert result["commit_hash"] == "95c8ece"
    assert result["truncated"] is False


@pytest.mark.anyio
async def test_agent_handles_empty_provider_choices_without_crashing():
    agent = Agent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat.completions.create.return_value = EmptyCompletion()

    result = await agent.run("Check active alerts for payments")

    assert result["data"]["error_type"] == "malformed_provider_response"
