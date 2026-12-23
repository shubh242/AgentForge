# AgentForge

AgentForge investigates operational incidents using read-only tools for alerts, logs, GitHub changes, and runbooks. Its Python investigation engine returns a structured report with observed facts, hypotheses, evidence references, and unknowns.

## Try the offline examples

Use Python 3.11 or later. From the repository root, create a virtual environment and install the project dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Run the three example investigations, then the complete regression suite:

```sh
PYTHONPATH=src python -m pytest -v tests/test_investigation.py -k test_application
PYTHONPATH=src python -m pytest -q
```

The [example configurations](examples/m0-scenarios.json) describe a payment failure after a timeout change, a webhook retry backlog, and an AI application's tool failures. The [scenario tests](tests/test_investigation.py) run all three through the same engine with a deterministic model and fixture data. They need no provider credentials.

## How an investigation works

Call [investigate()](src/agent_forge/investigation.py) with a request, application configuration, capability registry, model client, and model name. The engine checks the application's allowed capabilities and service scope before invoking an adapter. It assigns evidence IDs and checks report references against evidence collected for that investigation. Citation checks establish which records a claim refers to. Assessing whether those records support the conclusion still requires judgment.

## Local HTTP service

```sh
PYTHONPATH=src python -m uvicorn agent_forge.main:app --host 127.0.0.1
```

Use `GET /` for health and `GET /mcp/tools` for the tool catalog. The MCP-style HTTP facade executes individual tools directly. Keep it on a trusted interface because it has no caller authentication. The optional Slack adapter accepts `/triage` and mentions when both `SLACK_BOT_TOKEN` and `SLACK_SIGNING_SECRET` are configured. See [.env.example](.env.example) for live connector settings.

Milestone 0 keeps investigation state in memory. See the [implementation report](docs/audit/m0-implementation-report.md) and [verification receipt](docs/audit/m0-verification-receipt.md) for the scope and tested behavior.
