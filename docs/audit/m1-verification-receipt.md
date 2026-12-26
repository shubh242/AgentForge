# M1 verification receipt

Date: 2026-12-25

## Commands and results

- `PYTHONPATH=src python3 -m pytest -q` — **59 passed**, one existing Starlette/httpx deprecation warning.
- `PYTHONPATH=src python3 -m pytest -q tests/test_m1_execution.py` — **40 passed**.
- `PYTHONPATH=src python3 -m pytest --collect-only -q` — **59 collected**.
- `python3 -m py_compile src/agent_forge/*.py` — passed.
- `git diff --check` — passed.
- `git check-ignore -v tests/test_m1_execution.py examples/m0-scenarios.json src/agent_forge/execution.py docs/audit/m1-verification-receipt.md` — regression test, fixture and source are not ignored; audit docs have a narrow repository-local exception.

All model/provider and adapter behavior was exercised with deterministic offline doubles. No paid model calls, live integrations, or deployment occurred.

## Acceptance matrix

| # | Gate | Status | Implementation and test evidence | Limitation |
|---:|---|---|---|---|
| 1 | Preserve M0 behavior | PASS | Full suite, 59 passed. | Existing deprecation warning remains. |
| 2 | Three fixture applications use one engine | PASS | `tests/test_investigation.py::test_application` calls `investigate()` for each fixture. | Fixture-backed only. |
| 3 | Direct `Agent.run()` and generalized entry point | PASS | `test_agent_run_uses_real_provider_execution_path_and_returns_response`; fixture tests. | Providers are deterministic doubles. |
| 4 | Async provider execution | PASS | Native async client setup and async provider tests. | Live SDK network behavior not invoked. |
| 5 | Synchronous provider concurrency bounded | PASS | `test_sync_provider_slots_remain_occupied_after_await_timeout_until_threads_finish`. | Running thread cannot be forcibly cancelled; supported SDK request timeout is still required. |
| 6 | Provider timeout and one deadline | PASS | `test_provider_timeout_uses_agent_execution_control_path`; fake-clock investigation deadline tests. | No live provider timing test. |
| 7 | Deadline during provider | PASS | `test_investigate_deadline_during_provider_returns_timeout`. | Uses injected clock. |
| 8 | Deadline during tool and evidence preservation | PASS | `test_investigate_deadline_during_tool_preserves_prior_evidence`. | Tool test double is cooperative. |
| 9 | Cumulative nested operation deadline | PASS | `test_cumulative_provider_tool_provider_time_consumes_one_deadline`. | Uses injected clock. |
| 10 | Deadline during retry backoff | PASS | `test_deadline_during_retry_backoff_does_not_dispatch_another_attempt`. | Uses injected clock. |
| 11 | Retry success and transient server errors | PASS | `test_retryable_provider_error_retries_once_then_succeeds`; 503 double. | SDK retries disabled; provider errors vary by SDK/version. |
| 12 | Retry exhaustion and shared retry accounting | PASS | `test_retry_exhaustion_and_permanent_auth_failure_have_bounded_attempts`; `test_retry_budget_is_shared_across_model_turns`. | Explicit 408/409 branches are not each separately tested. |
| 13 | Permanent auth/invalid request handling | PASS | Same test verifies 401 and 400 produce one attempt. | Classification follows status code/known SDK error class. |
| 14 | Rate-limit handling and cancellation in backoff | PASS | `test_rate_limit_retries_are_counted_at_application_layer`; existing retry cancellation test. | OpenRouter policy intentionally stops rate-limit retry. |
| 15 | Model-turn budget | PASS | `test_model_turn_budget_stops_before_extra_provider_dispatch`; `test_model_turn_budget_exhausts_after_permitted_tool_turn`. | Budget counts provider turns. |
| 16 | Tool budget, batch exhaustion, duplicates, failed calls | PASS | Batch, duplicate, and failed-tool production-path tests. | Duplicate/cached calls do not count as new executions. |
| 17 | Aggregate evidence cap and omission signal | PASS | `test_redaction_and_aggregate_evidence_limit_are_visible_before_model_call`. | Record serialized characters are the enforced measure. |
| 18 | Sensitive values filtered before model and terminal report | PASS | Synthetic structured fields, bearer/provider patterns and PEM private-key field/message tests; tool failure text test. | Targeted patterns only, not comprehensive detection. |
| 19 | Truncation/redaction status and provenance ownership | PASS | Whole payload cap, explicit partial/redacted status, source reference, ownership and citation tests. | Semantic entailment is not verified by citation checks. |
| 20 | Slack/MCP compatibility and no live calls | PASS | Existing app tests pass; all new execution tests are offline. | No live service verification. |
| 21 | Source/tests/fixtures trackable | PASS | `git check-ignore` check; `examples/m0-scenarios.json` and M1 test collected. | Docs remain subject to repository ignore exception. |
| 22 | Independent review | PASS | Follow-up review appended an APPROVED decision after verifying current source/test SHA-256 digests. | Review applies to the digested working-tree content. |
| 23 | Committed snapshot | PASS | Implementation commit `f3a3f6ef2f40b746adde5f399e9bbd377765bd19` passed isolated 59-test, compilation, collection, and diff-check verification. | Final publication integration is pending. |

## Git and release state

Implementation commit `f3a3f6ef2f40b746adde5f399e9bbd377765bd19` is on `milestone/m1-reliable-execution`. Its isolated snapshot reproduced the full offline suite. Branch push, main fast-forward, annotated tag push, and remote reference verification completed for the M1 checkpoint. Existing unrelated/pre-existing changes were not staged or reverted. The deleted historical evaluation report, untracked architecture file, and skills lock were excluded.

## Final publication record

- Implementation commit: `f3a3f6ef2f40b746adde5f399e9bbd377765bd19`.
- M1 review/report checkpoint: `3a1f3a04197c9ba6e73f14ef4b86494926c6474e`.
- At publication verification, `origin/milestone/m1-reliable-execution` and `origin/main` both resolved to `3a1f3a04197c9ba6e73f14ef4b86494926c6474e`.
- Annotated tag `m1-reliable-execution` was pushed. Remote tag object `5d50be8f4e2963e6287197b27130db17106a0f2c` peels to `3a1f3a04197c9ba6e73f14ef4b86494926c6474e`.
- This final receipt record is a docs-only follow-up commit; the milestone tag remains anchored to the independently reviewed and isolated-verified M1 checkpoint above.
- Unrelated working-tree deletion `artifacts/eval_report.md`, `architecture/`, and `skills-lock.json` were excluded from the milestone commits.
