# Milestone 0 verification

Publication review added a regression covering each missing Slack credential. The working-tree suite now passes 19 tests. An unconfigured Slack callback returns HTTP 503 while the health and tool routes remain available.

Baseline on the pre-existing dirty checkout: `PYTHONPATH=src python3 -m pytest -q` passed 8 tests in 0.75s. Existing source/tests and the audit set provided the compatibility baseline.

Final suite: the same command passed 18 tests in 0.41s, including all eight original tests. The installed Starlette/httpx TestClient deprecation warning appeared on both runs. An additional suite run during implementation passed with a Python audit hook rejecting socket.connect and socket.getaddrinfo. No live evaluation, model, provider or deployment was required.

Replay the three cases with `PYTHONPATH=src python3 -m pytest -q tests/test_investigation.py -k test_application`. All three use the same scoped entry point, registry and deterministic chat client. Each returns one cited observation from its fixture. Unauthorized requests, foreign service arguments and invalid arguments are rejected before adapter invocation. A failing adapter yields no successful evidence. Wrong citations or foreign evidence cannot validate a completed report.

At implementation time the repository ignored these two milestone reports and the new test module. The publication review added narrow tracking exceptions. Live interoperability, semantic entailment, redaction coverage and hosted isolation were outside this verification.
