# M1 implementation report

## Recovery and changes

Continued the interrupted M1 implementation in place. Added deterministic behavioral coverage around the existing `ExecutionControls` contract and fixed issues found by those tests.

- `execution.py` shares one monotonic deadline, cancellation event, model/tool/retry counters, evidence character count, omission state, and terminal reason.
- `investigate()` creates the controls once and passes the same object to `Agent.run()` and evidence normalization. An injectable clock supports deterministic deadline tests.
- `Agent.run()` uses async OpenAI-compatible and Groq clients. SDK internal retries are disabled so retries are accounted at the application layer. Injected sync clients use four process-wide slots, keep slots until the underlying thread finishes, and receive the remaining/model timeout.
- Tool dispatch remains sequential. Budget exhaustion now returns a typed terminal outcome. Tool failure text and raw provider exception messages are not forwarded into model context or terminal output.
- Evidence normalization preserves source metadata before payload clipping, redacts selected sensitive field names and recognizable bearer/OpenAI/GitHub/Slack/AWS credential patterns, marks redaction/truncation, and counts complete normalized evidence records against the aggregate budget. Omitted records are explicitly indicated in the tool result sent to the model.

## Independent-review findings addressed

- H1: per-evidence size previously limited individual strings rather than the serialized payload. Normalization now caps the complete serialized payload while separately charging normalized records against the aggregate budget.
- H2: recognizable PEM private-key blocks and `private_key` fields previously passed filtering. Both are now redacted before truncation and provider transmission, with field-path metadata.
- Provider SDK internal retries could escape shared accounting. Supported client constructors now set `max_retries=0`.
- Batch tool budget exhaustion returned a legacy untyped result. It now returns `budget_exhausted`.
- M1: timed-out/cancelled scoped tool calls previously appeared in `Agent.run()` steps but not `investigate()` execution records. They now create typed failure records without fabricated evidence. The deadline is checked after each tool result.
- Truncated evidence could be labeled only `redacted`. Truncation now takes precedence as `partial` while redacted fields remain listed.

## Budget and cancellation boundaries

The deadline is absolute and monotonic for one investigation. Each model/tool operation and backoff uses the smaller applicable timeout and remaining deadline. Model turns count provider dispatches; tool calls count unique dispatched executions, including failed calls; retries count additional provider attempts globally across the investigation; duplicate calls and cached results do not consume another execution. Aggregate evidence accounting uses serialized normalized evidence records. Provider token usage is accounted after response; this code cannot guarantee a hard provider-side token or monetary cap.

Async cancellation stops the awaited coroutine and propagates to async providers/adapters. It cannot terminate a synchronous provider call already running in a worker thread. Four slots remain occupied until those operations actually finish; request-level timeout is passed where the client supports it. Pattern-based redaction is targeted filtering, not comprehensive secret detection, PII detection, or DLP. Blocking tool adapters must implement their own network timeouts.

## Verification

`PYTHONPATH=src python3 -m pytest -q`: **59 passed**, one existing Starlette/httpx deprecation warning. `tests/test_m1_execution.py`: **40 passed**. `python3 -m py_compile src/agent_forge/*.py` and `git diff --check` passed. No paid provider or live integration calls were made.

The suite exercises all three fixture applications through `investigate()`, provider/tool deadlines and cancellation, cumulative deadline consumption, retry success/exhaustion/permanent errors/rate limits, model and tool budgets, aggregate evidence limiting, redaction before model transmission, provenance preservation, and synchronous slot retention/recovery.

## Release status and remaining work

The initial independent review returned CHANGES REQUIRED. The cited H1, H2, and M1 findings were corrected and covered by new tests. The independent follow-up review appended to `m1-independent-review.md` verified the current source/test digests and returned APPROVED. The existing deleted `artifacts/eval_report.md` was inspected in Git history: it contains a legacy evaluation report with personal task text and cost figures and references removed tool behavior. Its deletion remains an existing uncommitted working-tree change and is excluded from the M1 file selection because ownership/intent was not established here.

The implementation checkpoint `f3a3f6ef2f40b746adde5f399e9bbd377765bd19` was verified in a detached isolated worktree: 59 tests passed, 59 collected, compilation passed, and diff check passed. Documentation of final integration and remote publication is recorded in the verification receipt. Durable state, worker recovery, and distributed cancellation remain M2.
