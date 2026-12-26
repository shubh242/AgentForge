# AgentForge M1 independent code review

**Decision: CHANGES REQUIRED**

Review date: 2026-12-25. Reviewed the actual uncommitted implementation on `main` at `ea3562e`. No source, tests, Git state, or deployment state were changed. The only file created by this review is this report.

## Executive summary

The shared control object, native async provider setup, application-level retry accounting, bounded synchronous fallback, and most production-path tests are present. The offline suite reproduced **57 passed**, with one existing Starlette/httpx deprecation warning. `git diff --check` passed; `python3 -m py_compile src/agent_forge/*.py` passed.

Two confirmed high-severity evidence-safety/resource-control defects block publication: the configured per-evidence payload limit does not bound the whole evidence object, and a recognizable PEM private key can pass the redactor. A medium-severity result-reporting defect also hides timed-out tool executions from the result returned by `investigate()`. These findings are based on direct code paths, not inferred from test count.

## Findings

### H1 — Per-evidence payload cap can be bypassed by many individually short fields

- **Severity:** High
- **Location:** `src/agent_forge/investigation.py:54-72`
- **Description:** `max_evidence_payload_characters` is passed as `max_string` to recursive `sanitize()`. That limit truncates each string independently. The subsequent `bounded_text(encoded, remaining)` uses aggregate remaining budget, not the per-evidence cap. A single adapter row with many short fields can therefore produce a normalized payload far larger than the configured per-item limit, as long as aggregate budget remains.
- **Failure scenario:** A provider returns one log row with hundreds of fields, each shorter than the per-string limit. The full serialized object is accepted and sent to the LLM even though it exceeds `max_evidence_payload_characters`.
- **Evidence:** `sanitize()` bounds strings at lines 33-43; `normalize()` sets `cap` at line 55 and bounds the encoded row only against aggregate `remaining` at lines 62-72.
- **Minimal correction:** After redaction, enforce the cap against the entire serialized payload for each evidence item, then separately enforce aggregate normalized evidence size. Preserve source metadata and mark any clipped or omitted item as partial.
- **Regression test:** One row with many fields, every individual string below the limit but total serialized row above it; assert the serialized evidence payload passed to the provider stays within the configured per-item cap and has explicit truncation metadata.
- **Blocks M1 publication:** Yes.

### H2 — PEM private-key material is not recognized by field or value redaction

- **Severity:** High
- **Location:** `src/agent_forge/investigation.py:23-26, 33-43`
- **Description:** Sensitive field names match `password|secret|token|authorization|api.?key|cookie`; `private_key` does not match. The value-pattern filter recognizes bearer, selected `sk-`, GitHub, Slack, and AWS access-key forms, but not PEM private-key headers or bodies.
- **Failure scenario:** A connector returns `{"private_key": "-----BEGIN PRIVATE KEY-----..."}` or a PEM block in a message field. The value is retained (possibly only clipped to the configured string cap) and can be included in provider context and terminal evidence.
- **Evidence:** The key-name predicate is at line 23; value redaction patterns at lines 34-38 have no PEM/private-key case; retained values pass through at lines 39-43.
- **Minimal correction:** Redact private-key-like field names and recognizable PEM private-key blocks before truncation and provider transmission. Record the affected field path without retaining the value.
- **Regression test:** Synthetic PEM text under both a `private_key` field and an ordinary message field; assert neither header nor body reaches provider input, and assert redaction metadata is present.
- **Blocks M1 publication:** Yes.

### M1 — Timed-out tool call is absent from `investigate()` execution results

- **Severity:** Medium
- **Location:** `src/agent_forge/agent.py:407-423`; `src/agent_forge/investigation.py:153-164`
- **Description:** The timeout branch creates a timeout entry in `Agent.run()`'s local `steps_executed`, then returns a terminal result. `investigate()` discards `result["steps_executed"]` and returns only `agent.executions`. Since the scoped tool coroutine is cancelled before it appends a `ToolExecutionResult`, callers receive a timeout report but no corresponding timed-out tool execution record.
- **Failure scenario:** A caller inspects the returned `(context, executions, report)` after a tool deadline. The report says timeout, but the execution list omits which capability timed out and carries no timeout status or attempt record.
- **Evidence:** `agent.py` creates the timeout dictionary at lines 420-423; `investigation.py` builds returned executions from `agent.executions` at lines 153-164. The timeout path does not append to `agent.executions`.
- **Minimal correction:** Convert the timed-out step into a `ToolExecutionResult(status="timeout", failure_kind="tool_timeout")` in the scoped execution list, preserving earlier evidence and not adding evidence for the failed call.
- **Regression test:** Call `investigate()` with a blocking deterministic adapter; assert returned execution results include a timeout record with the requested capability and no fabricated evidence.
- **Blocks M1 publication:** Recommended before publication because callers cannot inspect the failed retrieval outcome.

## Review of required areas

| Area | Assessment |
|---|---|
| Shared deadline | `ExecutionControls` is created once in `investigate()` and passed to `Agent.run()`. Provider, retry backoff, and tool awaits use remaining time. Provider results are checked after return. One edge remains: after a tool returns at the deadline, a final permitted model turn can end as `budget_exhausted` instead of `timeout`, because the deadline is not checked immediately after tool completion. This is a medium correctness concern; add a post-tool deadline check when fixing M1. |
| Cancellation | Cooperative event cancellation is wired through model, tool, and backoff awaits. The synchronous thread remains running after cancellation, as documented. `await_with_controls()` cancels child tasks but does not await their cancellation cleanup; this is a resource-cleanup concern, not independently shown to leak in the current tests. |
| Sync provider slots | The semaphore is acquired before dispatch. A claimed worker releases it in the worker's `finally`; an unclaimed worker releases in the awaiting `finally`, guarded by a lock. The test holds four underlying calls open after await timeout, observes the fifth request rejected, releases workers, and observes capacity recover. This part is verified. |
| Retries | OpenAI-compatible and Groq client constructors set `max_retries=0`. Application retries cover 429, 408/409, 5xx, and recognized SDK connection/timeout class names, with shared retry accounting and bounded backoff. Tests exercise 429/503 success and exhaustion plus 400/401 permanent failures. A textual "rate limit" heuristic can classify an unrelated exception as retryable, but it is bounded and not a publication blocker by itself. |
| Budgets | Model turns, dispatched tool executions, shared retry count, context size, aggregate normalized evidence, and output characters have checks. Duplicate calls are deduplicated and cached calls do not consume a new tool execution. H1 means the individual evidence limit is not correctly enforced. Token and monetary limits remain post-response/provider-dependent, as documented. |
| Evidence safety | Field-name and selected credential-pattern redaction happens before model transmission. H2 is a raw credential bypass. H1 permits oversized evidence. Tool and provider exception messages are now sanitized before model/terminal output. Source references are captured before payload truncation. |
| Structured outcomes | Provider and overall timeout/cancellation/budget/provider failure paths produce fallback structured reports. Citation ownership validation rejects unknown and cross-investigation IDs. Citation membership does not establish entailment; the implementation does not claim that it does. Timed-out tool details are omitted from returned execution records (M1). |
| Compatibility | Existing M0 tests, direct `Agent.run()`, generalized `investigate()`, Slack/API tests, MCP-style route tests, and all three fixtures pass. Injected provider callables are now passed a `timeout` keyword; a custom injected callable with a narrower signature may fail with `TypeError`. The injected provider contract should either document this keyword or conditionally support legacy signatures. |
| Test effectiveness | New tests use real orchestration and registry dispatch with deterministic async/sync providers and adapters. The synchronous capacity test verifies outstanding worker lifetime. The current tests do not cover H1/H2 or timeout records returned by `investigate()`, which is why these defects remain. |

## Verification

- `PYTHONPATH=src python3 -m pytest -q` — **57 passed**, one Starlette/httpx deprecation warning.
- `python3 -m py_compile src/agent_forge/*.py` — passed.
- `git diff --check` — passed.

These results do not override the confirmed H1/H2 findings.

## Acceptance assessment

The shared deadline, async-provider path, bounded sync slot lifecycle, retry behavior, most budgets, cooperative cancellation, M0 scenarios, and existing compatibility tests are implemented and exercised. Per-item evidence bounds and recognizable private-key filtering fail review. Tool-timeout visibility in the generalized return value is incomplete. Therefore M1 is not safe to publish as a completed checkpoint yet.

## Git publication recommendation

**Do not commit, push, integrate, or tag M1 yet.** Fix H1 and H2, add the specified regression tests and the tool-timeout result test, rerun the full offline suite, and obtain a fresh review of those corrections. No Git operations were performed during this review.

## Follow-up review of corrected working tree

Review date: 2026-12-25. Reviewed current working-tree implementation after the corrections to H1, H2, and M1. This follow-up supersedes the prior CHANGES REQUIRED decision for the exact content digests below. No source or test files were modified during this review.

### Resolution checks

- **H1 resolved:** `normalize()` clips the complete JSON-serialized payload, including nested structures and many-short-field objects, to `max_evidence_payload_characters` (investigation.py:58-117). It separately accounts normalized Evidence records against remaining aggregate budget. Clipped or omitted evidence is marked partial and omission is exposed in the tool result. The regression suite includes `test_oversized_evidence_item_is_bounded_as_a_whole_record`; a separate nested-object check produced a serialized payload exactly at 256 characters, retained its source reference, and marked it partial.
- **H2 resolved:** private-key-like field names are removed with redaction paths recorded (investigation.py:23-26). Recognizable multiline PEM blocks are replaced before string truncation, alongside the existing selected credential patterns (investigation.py:33-46). `test_redaction_and_aggregate_evidence_limit_are_visible_before_model_call` verifies synthetic PEM field and message values do not reach the provider input and evidence metadata remains present.
- **M1 resolved:** timeout and cancellation paths append typed `ToolExecutionResult` records for scoped investigations, with empty evidence (agent.py:417-429). `test_investigate_returns_timed_out_tool_execution_record` verifies the returned record and no fabricated evidence.
- **Deadline precedence resolved:** after appending the result of each tool call, `Agent.run()` checks cancellation and the shared deadline before continuing (agent.py:434-450). `test_investigate_deadline_during_tool_preserves_prior_evidence` uses the final permitted model turn and confirms timeout takes precedence while prior evidence remains.
- **Provenance and partial metadata preserved:** source/resource/timestamp values are captured before clipping (investigation.py:60-77), ownership is assigned from the investigation context, and the regression tests assert owner IDs, source references, redacted fields, and partial/truncated status.

### Verification performed

- `PYTHONPATH=src python3 -m pytest -q` — **59 passed**, one existing Starlette/httpx deprecation warning.
- `python3 -m py_compile src/agent_forge/*.py` — passed.
- `git diff --check` — passed.
- `PYTHONPATH=src python3 -m pytest --collect-only -q` — **59 collected**.
- Nested payload check — serialized payload 256 characters against a 256-character per-item limit; provenance preserved; partial status set.

### Reviewed content identity

Git HEAD: `ea3562e7cd082de40ad42cc706e41a1c14e8b9a5` (M1 is uncommitted, so HEAD alone does not identify the reviewed source). SHA-256 digests:

| File | SHA-256 |
|---|---|
| `src/agent_forge/agent.py` | `d1dcb626e67b738f3bb07887bb47e40f46ef8cb11823cfbe4a729c1bbb7db691` |
| `src/agent_forge/execution.py` | `06de7d6992de72a04b33fac0730891f327f5b5e1337cf85e3d486284da28c09f` |
| `src/agent_forge/investigation.py` | `03f54ffc91392dccce234828787b487b960dafbae9a722693c02e865a3dd32bb` |
| `src/agent_forge/domain.py` | `3e32f7b9473c05048013ecc9d788ea0dd96c31ea10f26623b90ccdeb154fd35e` |
| `src/agent_forge/registry.py` | `457e89f47f775bceed13713e7ee41a3ad4516f4031c47b8a49a2e00d44c882ba` |
| `src/agent_forge/main.py` | `8a7ae4a82b761ca32d3c5360d11735408cef173f8495b77fb3bda3dbbe0de000` |
| `src/agent_forge/mcp_server.py` | `5e9b6a3c38d58c4d4be4498c96eba53b27c3315fb443e04a22298c22a56e53b3` |
| `tests/test_m1_execution.py` | `8b8eba7fb467eb7b991bc499f369debb3b9b54822411d2d522d56d6d119141f9` |
| `tests/test_agent.py` | `8d5f8c2b6e695b4f2d2f07f9421f2b7466145f62460b07533d6be554b02e9df4` |
| `tests/test_app.py` | `6ee7d84e9ba37339e818ef41134a68dcfde7355007319e97c468718fc94f88c4` |
| `tests/test_investigation.py` | `f06e99a6f93562560620ce6c5bd561e5d3c649f67a762942b6a25c6d0a0fb87a` |
| `examples/m0-scenarios.json` | `efb827761f85182d9f4d8825290951a7ddf73df258156f10da2767d79dcb0d64` |

### Final decision

**APPROVED — All blocking findings from the prior review are resolved in the reviewed content above. The current reviewed M1 implementation is eligible for committed-snapshot verification and Git publication.** Token and monetary limits remain provider-dependent; synchronous provider thread calls cannot be forcibly cancelled and rely on client request timeouts. Targeted credential filtering is not comprehensive PII/DLP.
