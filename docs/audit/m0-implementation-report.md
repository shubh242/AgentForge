# Milestone 0 implementation

The new Python entry point is `investigate(request, app, registry, provider, model, adapter=...)`. It returns the resolved context, attempted adapter executions, and a validated report. Construct ApplicationConfig from the config object in any example and pass a configured chat-completions client. Fixture tests show the complete invocation.

| File | Change |
|---|---|
| src/agent_forge/domain.py | Application and service configuration, budget, investigation identifiers, evidence, executions, fact and hypothesis contracts, report checks |
| src/agent_forge/registry.py | Single catalog of eleven read-only operations with typed arguments and validated dispatch |
| src/agent_forge/investigation.py | Per-request scope, bound adapter, normalization, report parsing and fallback |
| src/agent_forge/agent.py | Shared registry and model injection, configurable turn and call ceilings, cooperative retry sleep |
| src/agent_forge/legacy_prompt.py | Existing Slack investigation instructions isolated from scoped requests |
| src/agent_forge/tools/triage_tools.py | Configured service bindings, explicit payments environment compatibility, tightened query/window/state validation |
| src/agent_forge/mcp_server.py | Existing HTTP tool metadata and invocation routes generated from the registry |
| examples/m0-scenarios.json | Three example application configs and deterministic log records |
| tests/test_investigation.py | Parametrized cross-app execution, missing provenance, ownership, validation, rejection, binding, failure and uncertainty checks |

Previously Slack used the agent's hand-written schemas and dispatcher while the HTTP facade maintained a second catalog. Both now use the same registered schemas and existing connector methods. Slack retains the free-text report and legacy provider selection. Direct MCP calls retain raw results. The structured Python entry point adds ownership, capability and window checks around the same planning loop. A fresh engine instance owns each investigation's evidence. Cached calls reuse evidence IDs. Retrieval errors have a separate execution status.

The host must supply trusted config, provider, registry and adapters. Scope identifiers provide correlation and reference checks. The host still controls identity, connector destinations, read permissions and credential handling. Payload filtering removes common secret keys and bearer strings, with limited protection for sensitive free text. Citation validation establishes membership in the investigation. A reviewer still needs to judge whether a cited record supports the statement. The fixtures exercise plumbing and abstention, without measuring model quality.

Operational limitations include process-local state, synchronous model calls, provider-specific retry behavior, global live connector credentials, and budgets for turns and calls only. Existing Slack and HTTP callers require a separate migration to consume structured reports. Some connectors supply limited source metadata. Real-world timestamp and payload variants require adapter contract fixtures.

Next milestone estimate: 20–36 engineering hours for provider deadlines and cancellation, payload and token budgets, expanded redaction and provider-shaped fixture/replay tests. Assumes one developer, existing connectors and offline verification. Durable jobs, web UI and hosted security remain later milestones.
