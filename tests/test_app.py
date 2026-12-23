from fastapi.testclient import TestClient

from agent_forge.main import app


client = TestClient(app)


def test_health():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_slack_requires_both_credentials(monkeypatch):
    from agent_forge import main

    for missing, supplied in [("SLACK_SIGNING_SECRET", "SLACK_BOT_TOKEN"),
                              ("SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET")]:
        monkeypatch.setenv(supplied, "fixture")
        monkeypatch.delenv(missing, raising=False)
        handler = main.build_slack_handler()
        assert handler is None
        monkeypatch.setattr(main, "app_handler", handler)
        assert client.post("/slack/events", json={}).status_code == 503


def test_list_tools_exposes_live_tool_guidance_only():
    response = client.get("/mcp/tools")
    assert response.status_code == 200
    tools = response.json()
    assert [tool["name"] for tool in tools] == [
        "get_active_alerts", "search_logs", "search_runbooks", "get_recent_commits",
        "get_commit_files", "get_commit_diff", "get_recent_issues",
        "get_recent_pull_requests", "get_pull_request_files", "get_pull_request_reviews", "get_pull_request_diff",
    ]
    assert "Use first" in tools[0]["description"]


def test_unknown_tool_is_rejected():
    response = client.post("/mcp/call", json={"tool": "unknown", "args": {}})
    assert response.status_code == 404


def test_unconfigured_live_service_is_not_fabricated(monkeypatch):
    monkeypatch.delenv("PAYMENTS_MCP_URL", raising=False)
    response = client.post("/mcp/call", json={"tool": "get_active_alerts", "args": {"service": "payments"}})
    assert response.status_code == 422
    assert "PAYMENTS_MCP_URL" in response.json()["detail"]
