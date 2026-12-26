"""In-memory investigation contracts. IDs identify records within the caller's process."""
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServiceBinding(Contract):
    repository: str | None = None
    mcp_url: str | None = None
    runbook_path: str | None = None


class ApplicationConfig(Contract):
    application_id: str
    name: str
    environment: str
    services: dict[str, ServiceBinding]
    capabilities: frozenset[str]


class ExecutionBudget(Contract):
    max_turns: int = Field(6, ge=1, le=12)
    max_calls: int = Field(12, ge=1, le=48)
    deadline_seconds: float = Field(60, gt=0, le=600)
    model_timeout_seconds: float = Field(20, gt=0, le=120)
    tool_timeout_seconds: float = Field(10, gt=0, le=60)
    max_retries: int = Field(2, ge=0, le=5)
    retry_backoff_seconds: float = Field(0.25, ge=0, le=10)
    max_provider_input_characters: int = Field(48_000, ge=1_024, le=200_000)
    max_provider_output_characters: int = Field(24_000, ge=1_024, le=100_000)
    max_evidence_payload_characters: int = Field(12_000, ge=256, le=100_000)
    max_total_evidence_characters: int = Field(48_000, ge=1_024, le=500_000)
    max_total_tokens: int = Field(32_000, ge=128, le=1_000_000)


class InvestigationRequest(Contract):
    service: str
    symptom: str = Field(min_length=1)
    window: str = Field("24h", pattern=r"^[1-9][0-9]{0,3}[mhdw]$")
    budget: ExecutionBudget = Field(default_factory=ExecutionBudget)


class InvestigationContext(InvestigationRequest):
    application_id: str
    application_name: str
    environment: str
    investigation_id: str = Field(default_factory=lambda: uuid4().hex)
    authorized_capabilities: frozenset[str]


class Evidence(Contract):
    evidence_id: str = Field(default_factory=lambda: uuid4().hex)
    investigation_id: str
    application_id: str
    service: str
    evidence_type: str
    provider: str
    resource_id: str | None = None
    source_reference: str | None = None
    event_timestamp: datetime | None = None
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    payload: dict[str, Any]
    retrieval_status: Literal["success", "truncated", "redacted", "partial"] = "success"
    truncated: bool = False
    redacted_fields: list[str] = Field(default_factory=list)


class ToolExecutionResult(Contract):
    capability: str
    status: Literal["success", "error", "timeout", "cancelled"]
    evidence: list[Evidence] = Field(default_factory=list)
    error: str | None = None
    failure_kind: Literal["tool_failure", "tool_timeout", "cancelled", "invalid_output"] | None = None
    attempts: int = Field(1, ge=1)


TerminalReason = Literal[
    "complete", "insufficient_evidence", "timeout", "cancelled", "budget_exhausted",
    "provider_failure", "tool_failure", "invalid_output",
]


class Fact(Contract):
    statement: str = Field(min_length=1)
    supporting_evidence: list[str] = Field(min_length=1)


class Hypothesis(Contract):
    statement: str
    supporting_evidence: list[str]
    contradictory_evidence: list[str]


class InvestigationReport(Contract):
    incident_summary: str = Field(min_length=1)
    observed_facts: list[Fact]
    hypotheses: list[Hypothesis]
    unknowns: list[str]
    recommended_steps: list[str]
    status: Literal[
        "complete", "partial", "insufficient_evidence", "timeout", "cancelled",
        "budget_exhausted", "provider_failure", "tool_failure", "invalid_output",
    ]
    termination_reason: TerminalReason = "complete"

    def check(self, ctx: InvestigationContext, evidence: list[Evidence]) -> None:
        owned = {e.evidence_id for e in evidence if
                 (e.application_id, e.investigation_id, e.service) ==
                 (ctx.application_id, ctx.investigation_id, ctx.service)}
        for claim in [*self.observed_facts, *self.hypotheses]:
            refs = set(claim.supporting_evidence)
            if isinstance(claim, Hypothesis):
                refs.update(claim.contradictory_evidence)
            if not refs <= owned:
                raise ValueError("Invalid evidence reference")
        if self.status == "complete" and not self.observed_facts:
            raise ValueError("Completed reports require observed facts")
        if self.status == "insufficient_evidence" and (self.observed_facts or self.hypotheses):
            raise ValueError("Insufficient evidence cannot support conclusions")
        if self.status != "complete" and not self.unknowns:
            raise ValueError("Incomplete reports require explicit unknowns")
        if not owned and self.status != "insufficient_evidence":
            raise ValueError("No successful retrieval")
