"""Live connectors for configured services; no seeded incident data."""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from ..domain import ServiceBinding
from .runbook_search import RunbookSearch


class ServiceArgs(BaseModel):
    service: str = Field(..., description="Registered service name, for example payments.")


class CommitArgs(ServiceArgs):
    window: str = Field("24h", pattern=r"^[1-9][0-9]{0,3}[mhdw]$")


class LogArgs(ServiceArgs):
    query: str = Field(min_length=1, max_length=2000)
    window: str = Field("24h", pattern=r"^[1-9][0-9]{0,3}[mhdw]$")


class RunbookArgs(BaseModel):
    query: str = Field(min_length=3, max_length=2_000)
    limit: int = Field(default=4, ge=1, le=10)


class IssueArgs(ServiceArgs):
    state: Literal["open", "closed", "all"] = "open"
    window: str = Field("24h", pattern=r"^[1-9][0-9]{0,3}[mhdw]$")


class PullRequestArgs(ServiceArgs):
    state: Literal["open", "closed", "all"] = "open"
    window: str = Field("24h", pattern=r"^[1-9][0-9]{0,3}[mhdw]$")


class PullRequestNumberArgs(ServiceArgs):
    number: int = Field(gt=0)


class PullRequestDiffArgs(PullRequestNumberArgs):
    max_characters: int = Field(default=12_000, ge=1_000, le=30_000)


class CommitReferenceArgs(ServiceArgs):
    commit_hash: str = Field(min_length=7, max_length=64, pattern=r"^[0-9a-fA-F]+$")


class CommitDiffArgs(CommitReferenceArgs):
    max_characters: int = Field(default=12_000, ge=1_000, le=30_000)


def _window_start(window: str) -> str:
    match = re.fullmatch(r"(\d+)\s*([mhdw])", window.strip().lower())
    if not match:
        raise ValueError("window must use a number followed by m, h, d, or w (for example 24h)")
    amount, unit = match.groups()
    delta = {"m": timedelta(minutes=int(amount)), "h": timedelta(hours=int(amount)), "d": timedelta(days=int(amount)), "w": timedelta(weeks=int(amount))}[unit]
    return (datetime.now(timezone.utc) - delta).isoformat()


def legacy_bindings():
    return {"payments": ServiceBinding(repository=os.getenv("PAYMENTS_REPOSITORY"),
                                       mcp_url=os.getenv("PAYMENTS_MCP_URL"))}


class TriageTools:
    """Queries configured private repositories and real service MCP endpoints."""

    def __init__(self, bindings: dict[str, ServiceBinding] | None = None):
        self.bindings = bindings if bindings is not None else legacy_bindings()

    def _repository(self, service: str) -> str:
        repository = self.bindings.get(service, ServiceBinding()).repository
        if not repository:
            raise ValueError(f"No repository is registered for service '{service}'. Configure PAYMENTS_REPOSITORY.")
        return repository

    def _mcp_url(self, service: str) -> str:
        url = self.bindings.get(service, ServiceBinding()).mcp_url
        if not url:
            raise ValueError(f"No MCP endpoint is registered for service '{service}'. Configure PAYMENTS_MCP_URL.")
        return url.rstrip("/")

    async def _mcp_call(self, service: str, tool: str, args: dict[str, Any]) -> list[dict[str, Any]]:
        async with httpx.AsyncClient() as client:
            response = await client.post(f"{self._mcp_url(service)}/call", json={"tool": tool, "args": args}, timeout=10.0)
        if response.status_code != 200:
            raise RuntimeError(f"Service MCP tool '{tool}' failed: {response.status_code} {response.text}")
        return response.json()

    def _github_headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {"Accept": accept, "User-Agent": "AgentForge"}
        if token := os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _github_get(self, service: str, path: str, *, params: dict[str, Any] | None = None, accept: str = "application/vnd.github+json") -> httpx.Response:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"https://api.github.com/repos/{self._repository(service)}{path}",
                headers=self._github_headers(accept),
                params=params,
                timeout=10.0,
            )
        if response.status_code != 200:
            raise RuntimeError(f"GitHub request to '{path}' failed: {response.status_code} {response.text}")
        return response

    async def get_recent_commits(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = CommitArgs(**args)
        response = await self._github_get(validated.service, "/commits", params={"since": _window_start(validated.window), "per_page": 50})
        return [{"commit_hash": item["sha"][:7], "message": item["commit"]["message"], "author": item["commit"]["author"]["name"], "created_at": item["commit"]["committer"]["date"]} for item in response.json()]

    async def get_active_alerts(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = ServiceArgs(**args)
        return await self._mcp_call(validated.service, "get_active_alerts", {})

    async def search_logs(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = LogArgs(**args)
        logs = await self._mcp_call(validated.service, "get_logs_by_time", {"since": _window_start(validated.window)})
        needle = validated.query.lower()
        return [log for log in logs if needle in log.get("message", "").lower() or needle in log.get("event", "").lower()]

    async def search_runbooks(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """Retrieve stable remediation guidance; never use this for live facts."""
        validated = RunbookArgs(**args)
        return await RunbookSearch().search(validated.query, limit=validated.limit)

    async def get_recent_issues(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = IssueArgs(**args)
        response = await self._github_get(validated.service, "/issues", params={"since": _window_start(validated.window), "state": validated.state, "per_page": 50})
        return [{"number": item["number"], "title": item["title"], "state": item["state"], "author": item["user"]["login"], "created_at": item["created_at"], "html_url": item["html_url"]} for item in response.json() if "pull_request" not in item]

    async def get_recent_pull_requests(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = PullRequestArgs(**args)
        if validated.state not in {"open", "closed", "all"}:
            raise ValueError("state must be open, closed, or all")
        response = await self._github_get(
            validated.service,
            "/pulls",
            params={"state": validated.state, "sort": "updated", "direction": "desc", "per_page": 50},
        )
        start = _window_start(validated.window)
        return [
            {
                "number": item["number"], "title": item["title"], "state": item["state"], "draft": item["draft"],
                "author": item["user"]["login"], "updated_at": item["updated_at"], "merged_at": item["merged_at"],
                "html_url": item["html_url"],
            }
            for item in response.json() if item["updated_at"] >= start
        ]

    async def get_pull_request_files(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = PullRequestNumberArgs(**args)
        response = await self._github_get(validated.service, f"/pulls/{validated.number}/files", params={"per_page": 100})
        return [
            {
                "filename": item["filename"], "status": item["status"], "additions": item["additions"],
                "deletions": item["deletions"], "changes": item["changes"],
            }
            for item in response.json()
        ]

    async def get_pull_request_reviews(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        validated = PullRequestNumberArgs(**args)
        response = await self._github_get(validated.service, f"/pulls/{validated.number}/reviews", params={"per_page": 100})
        return [
            {
                "author": item["user"]["login"], "state": item["state"], "submitted_at": item["submitted_at"],
                "body": item["body"],
            }
            for item in response.json()
        ]

    async def get_pull_request_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        validated = PullRequestDiffArgs(**args)
        response = await self._github_get(
            validated.service,
            f"/pulls/{validated.number}",
            accept="application/vnd.github.diff",
        )
        diff = response.text
        return {
            "pull_request": validated.number,
            "diff": diff[:validated.max_characters],
            "truncated": len(diff) > validated.max_characters,
            "total_characters": len(diff),
        }

    async def get_commit_files(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """Return a compact changed-file summary for a commit on any branch."""
        validated = CommitReferenceArgs(**args)
        response = await self._github_get(validated.service, f"/commits/{validated.commit_hash}")
        return [
            {
                "filename": item["filename"], "status": item["status"], "additions": item["additions"],
                "deletions": item["deletions"], "changes": item["changes"],
            }
            for item in response.json().get("files", [])
        ]

    async def get_commit_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        """Return a bounded unified diff for a commit that was already identified."""
        validated = CommitDiffArgs(**args)
        response = await self._github_get(
            validated.service,
            f"/commits/{validated.commit_hash}",
            accept="application/vnd.github.diff",
        )
        diff = response.text
        return {
            "commit_hash": validated.commit_hash,
            "diff": diff[:validated.max_characters],
            "truncated": len(diff) > validated.max_characters,
            "total_characters": len(diff),
        }
