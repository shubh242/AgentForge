from dataclasses import dataclass
from typing import Literal
from pydantic import BaseModel
from .tools import triage_tools as models


@dataclass(frozen=True)
class CapabilityDefinition:
    identifier: str
    description: str
    input_schema: type[BaseModel]
    evidence_type: str
    binding: str
    read_only: Literal[True] = True


class CapabilityRegistry:
    def __init__(self, definitions):
        self.entries = {}
        for definition in definitions:
            if definition.identifier in self.entries or definition.read_only is not True:
                raise ValueError("Duplicate or writable capability")
            self.entries[definition.identifier] = definition

    async def execute(self, adapter, name, args, allowed):
        if name not in self.entries or name not in allowed:
            raise ValueError("Unknown or unauthorized capability")
        schema = self.entries[name].input_schema
        if not isinstance(args, dict) or args.keys() - schema.model_fields.keys():
            raise ValueError("Invalid capability arguments")
        validated = schema.model_validate(args)
        return await getattr(adapter, name)(validated.model_dump())


REGISTRY = CapabilityRegistry([
    CapabilityDefinition("get_active_alerts", "Use first for a live incident: retrieves firing alerts from the registered service MCP endpoint.", models.ServiceArgs, "alert", "service_mcp"),
    CapabilityDefinition("search_logs", "Use after alerts to find matching live logs from the registered service MCP endpoint.", models.LogArgs, "log", "service_mcp"),
    CapabilityDefinition("search_runbooks", "Search approved runbooks by meaning for remediation guidance after live evidence identifies a failure mode.", models.RunbookArgs, "runbook", "runbooks"),
    CapabilityDefinition("get_recent_commits", "Use after operational evidence to inspect recent commits in the registered GitHub repository.", models.CommitArgs, "commit", "github"),
    CapabilityDefinition("get_commit_files", "Inspect a commit's changed-file summary before requesting its diff.", models.CommitReferenceArgs, "file", "github"),
    CapabilityDefinition("get_commit_diff", "Retrieve a capped unified diff for a relevant direct-to-main commit.", models.CommitDiffArgs, "diff", "github"),
    CapabilityDefinition("get_recent_issues", "Use after operational evidence to find related issues in the registered GitHub repository.", models.IssueArgs, "issue", "github"),
    CapabilityDefinition("get_recent_pull_requests", "Find recent pull requests before inspecting a candidate change.", models.PullRequestArgs, "pull_request", "github"),
    CapabilityDefinition("get_pull_request_files", "Inspect changed-file summaries before requesting a full pull-request diff.", models.PullRequestNumberArgs, "file", "github"),
    CapabilityDefinition("get_pull_request_reviews", "Inspect review states and comments for a specific pull request.", models.PullRequestNumberArgs, "review", "github"),
    CapabilityDefinition("get_pull_request_diff", "Retrieve a capped unified diff for a relevant pull request.", models.PullRequestDiffArgs, "diff", "github"),
])
