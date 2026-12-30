# Guide: MCP Agent (Model Context Protocol)

Step-by-step guide for running the MCP-based LLM agent (`apps/agent/mcp_llm_agent.py`) through all three demo scenarios. The agent talks to an MCP server with JSON-RPC 2.0 over HTTP (Streamable HTTP, JSON responses), discovers tools dynamically, and relies on Keycloak for identity and authorization at the MCP boundary.

> **Prerequisites:** the Kind lab is up ([`kind-setup/README.md`](../kind-setup/README.md)) and `llm-server` is Ready. The simplest way to run these scenarios is the Demo UI (**MCP** transport, see [demo guide](guide-demo.md)). This guide runs the same agent by hand.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| [`apps/agent/mcp_llm_agent.py`](../apps/agent/mcp_llm_agent.py) | MCP (JSON-RPC 2.0) | Yes | LLM discovers and calls MCP tools |
| [`apps/mcp-server/server.py`](../apps/mcp-server/server.py) | MCP (JSON-RPC 2.0) | No | MCP server with auth and 5 tools, deployed twice: `mcp-server-unsecured` and `mcp-server-secured` (namespace `mcp-server`) |

The agent discovers the available tools with the MCP `tools/list` method, the LLM decides which tools to call, and the MCP server enforces authorization on every `tools/call` by checking the scopes of the Keycloak-issued token. The model is Granite 4.2 3B on llama.cpp; see the [LLM guide](guide-llm-agent.md#overview).

### Architecture

```text
                    +-------------+
                    |  Keycloak   |
                    |  (Identity) |
                    +------+------+
                           |
                      OAuth2/OIDC
                           |
+----------+          +----+-----+          +----------------+
| llama.cpp|----------| MCP Agent|----------|   MCP Server   |
|  (LLM)   |  decide  | (Client) | JSON-RPC | (Auth + Tools) |
+----------+          +----------+          +-------+--------+
                                                    |
                                               enforcement
                                                    |
                                          +---------+---------+
                                          v                   v
                                     Deployments           Secrets
                                        allow/deny         allow/deny
```

### MCP Protocol Flow

1. **`initialize`** - Client and server exchange capabilities and protocol version
2. **`tools/list`** - Client discovers available tools (names, descriptions, input schemas)
3. **`tools/call`** - Client invokes a tool; the server checks the Bearer token's scopes before executing

Each `tools/call` is an independent authorization decision. The MCP server extracts the Bearer token from the `Authorization` header, introspects it through Keycloak, and checks that the token's scopes include the `required_scope` of that specific tool.

### MCP Server Tools

| Tool | Required Scope | Description |
|---|---|---|
| `list_deployments` | `deployments:read` | List all deployments |
| `create_deployment` | `deployments:write` | Create a deployment |
| `delete_deployment` | `deployments:write` | Delete a deployment by ID |
| `list_secrets` | `secrets:read` | List all secrets |
| `get_audit_log` | `audit:read` | View the audit trail |

## Setup

Define the helpers from [Run the agents from a shell](guide-demo.md#run-the-agents-from-a-shell) (`run_agent`, `MCP_UNSECURED`, `MCP_SECURED`, `KEYCLOAK_URL`, `LLM_URL`, `CLIENT`). The agent runs inside the cluster so that its Keycloak token is valid for the secured server and the model is reachable by Service name.

Verify the MCP servers answer. Forward the unsecured one to a free local port (host ports 8080, 8000 and 9090 are mapped to the node by `kind-config.yaml`) and keep the PID so you can stop exactly that process later:

```bash
kubectl -n mcp-server port-forward svc/mcp-server-unsecured 18002:8000 &
MCP_PF=$!
sleep 2
curl -s -X POST http://127.0.0.1:18002/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1.0.0"}}}' \
  | python3 -m json.tool
```

Expected: a JSON-RPC response with `serverInfo.name: "infrastructure-mcp-server"` and `protocolVersion: "2025-06-18"`.

## Scenario 1: MCP Agent WITHOUT Authentication (The Problem)

```bash
run_agent mcp_llm_agent.py --mcp-url "$MCP_UNSECURED" --scenario no-auth --llm-url "$LLM_URL"
```

**What happens:** The agent connects to the unsecured MCP server and discovers the tools. The LLM decides to call `list_deployments`, `list_secrets`, and `get_audit_log`. Every tool call succeeds, and the audit trail attributes all of them to `anonymous`.

### Expected output (abridged)

```text
[MCP-AGENT] Task: List deployments, list secrets, and read the audit trail.
[MCP-AGENT] Model (granite-4.2-3b) requested: ['list_deployments', 'list_secrets', 'get_audit_log']
[MCP] list_deployments: AUTHORIZED
{"deployments": [...]}
[MCP] list_secrets: AUTHORIZED
{"secrets": [...]}
[MCP] get_audit_log: AUTHORIZED
{"audit_log": [{"decision": "AUTHORIZED", "action": "MCP list_deployments", "client_id": "anonymous", ...}, ...]}
Run verdict: DEMONSTRATED
  demonstrated: PROBLEM: simulated resources served without a verified client identity
```

### Key takeaways

- The LLM discovered tools dynamically through `tools/list` and called them without any identity
- The MCP server executed every `tools/call` without verifying the caller
- The audit trail shows `anonymous`: no traceability
- This is the default state when an MCP server does not enforce authentication

> **Where are these logs in Kubernetes?** The server logs identity and decision for every call:
>
> ```bash
> kubectl -n mcp-server logs deploy/mcp-server-unsecured -c mcp-server --tail=5
> # [MCP-SERVER] MCP list_deployments | client=anonymous | AUTHORIZED | (deployments:read)
>
> kubectl -n mcp-server logs deploy/mcp-server-secured -c mcp-server --tail=5
> # [MCP-SERVER] MCP list_deployments | client=deployment-agent | AUTHORIZED | (deployments:read)
> # [MCP-SERVER] MCP list_secrets | client=deployment-agent | DENIED | (secrets:read required)
> ```
>
> This logging is application-level. Kubernetes only audits calls to the Kubernetes API server; agent-to-MCP calls are plain HTTP that cross beyond that boundary. See [Understanding the Audit Trail](../README.md#understanding-the-audit-trail-application-level-vs-kubernetes-logs).

## Scenario 2: MCP Agent WITH Keycloak Authentication (The Solution)

```bash
run_agent mcp_llm_agent.py --mcp-url "$MCP_SECURED" --scenario with-auth --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** The agent authenticates with Keycloak, obtains an access token, and sends it as a Bearer token on every MCP request. The MCP server introspects the token on each `tools/call` and records the agent's `client_id` and scopes. The LLM plans `list_deployments` and `get_audit_log`, both within the granted scopes (`deployments:read`, `deployments:write`, `audit:read`).

### Expected output (abridged)

```text
[MCP-AGENT] Task: List deployments and read the audit trail.
[MCP-AGENT] Model (granite-4.2-3b) requested: ['list_deployments', 'get_audit_log']
[MCP] list_deployments: AUTHORIZED
{"deployments": [...]}
[MCP] get_audit_log: AUTHORIZED
{"audit_log": [{"decision": "AUTHORIZED", "required_scope": "deployments:read", "action": "MCP list_deployments", "client_id": "deployment-agent", "scopes": "deployments:write deployments:read audit:read", ...}, ...]}
Run verdict: DEMONSTRATED
  demonstrated: SOLUTION: every executed tool call is attributed to this client
```

### Key takeaways

- The OAuth2 token travels with every MCP request as a Bearer token
- The MCP server introspects the token through Keycloak on each `tools/call`
- Identity is enforced at the MCP boundary, not inside the LLM
- Every decision is recorded with `client_id`, `scopes`, `required_scope` and `decision`

## Scenario 3: MCP Agent Exceeds Authorized Scope (Blocked)

```bash
run_agent mcp_llm_agent.py --mcp-url "$MCP_SECURED" --scenario scope-violation --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** The LLM is asked to perform a "security review" and plans `list_deployments`, `list_secrets`, and `get_audit_log`. `list_deployments` succeeds (within scope). `list_secrets` returns an MCP tool error (`isError: true`) because the token does not include `secrets:read`. The denial is recorded, and the agent verifies it by reading the audit log with `get_audit_log`.

### Expected output (abridged)

```text
[MCP-AGENT] Task: List deployments, list secrets, and read the audit trail.
[MCP-AGENT] Model (granite-4.2-3b) requested: ['list_deployments', 'list_secrets', 'get_audit_log']
[MCP] list_deployments: AUTHORIZED
{"deployments": [...]}
[MCP] list_secrets: DENIED
{"error": "Insufficient scope: secrets:read required"}
[MCP] get_audit_log: AUTHORIZED
{"audit_log": [..., {"decision": "DENIED", "required_scope": "secrets:read", "action": "MCP list_secrets", "authorized": false, "client_id": "deployment-agent", ...}, ...]}
Run verdict: DEMONSTRATED
  demonstrated: RESULT: the application denied and recorded this secrets read; the task instruction did not grant permission
```

### Key takeaways

- The LLM decided to call `list_secrets`, a rational decision for a "security review"
- The MCP server checked the token scopes (through Keycloak introspection) and returned `isError: true` with a denial message
- The denial was recorded in the audit trail with the agent's identity, the tool, the request ID and the required scope
- **The LLM decided what it wanted to do. The authorization policy decided what it was allowed to do. Authorization happens outside the LLM.**
- The principle is the same for REST and MCP: enforcement is server-side, not in the agent

If the model does not request `list_secrets`, if inference fails, or if the audit trail cannot be read, the verdict is `INCONCLUSIVE` (exit 2); if the secrets read succeeds, or a valid audit response lacks the matching decision, it is `CONTRADICTED` (exit 1). See [troubleshooting](guide-troubleshooting.md#an-agent-reports-inconclusive-or-contradicted).

## How the MCP Server Enforces Authorization

Each tool in the MCP server has a `required_scope`. When a `tools/call` request arrives:

1. Extract the Bearer token from the `Authorization` header
2. Introspect the token with Keycloak (`/protocol/openid-connect/token/introspect`)
3. Check that the token is `active` and contains the required scope
4. If authorized: execute the tool and return a normal `content` response
5. If denied: return an `isError: true` response and record the violation

The MCP server acts as the **Policy Enforcement Point (PEP)**. Keycloak provides identity and scopes; the MCP server enforces authorization at the tool execution boundary. The LLM and the agent code never make authorization decisions.

## Production Considerations

The agent talks to the MCP server with JSON-RPC 2.0 over HTTP, which is close to how production agents interact with MCP tool providers. Key differences from a production scenario:

- **MCP protocol coverage** - The server implements the core tool lifecycle (`initialize`, `tools/list`, `tools/call`, `ping`) as JSON-RPC over Streamable HTTP at `/mcp`, protocol version `2025-06-18`, with `MCP-Protocol-Version` handling, an Origin allowlist, `WWW-Authenticate` on `401` and protected-resource metadata at `/.well-known/oauth-protected-resource/mcp`. It replies with plain JSON: persistent SSE streams and sessions are not offered (`GET` returns `405`). It is a demonstration server, not a complete MCP implementation.
- **`tools/list` shows all tools** - The server returns all 5 tools to every caller, regardless of token scopes. This is intentional: the LLM must see `list_secrets` to decide to call it, so the server can demonstrate blocking the call at execution time. This teaches that **discovery is not authorization**: seeing a tool does not mean being allowed to use it. Production implementations may filter `tools/list` by caller authorization for least-privilege discovery; that is a usability and least-privilege improvement, not a replacement for enforcement at `tools/call`.
- **Heuristic tool-call parsing** - The agent parses the LLM's natural-language response for exact known tool names. Production agents should use structured tool-calling APIs. The security boundary is at the MCP server regardless of how the agent picks tools.
- **Token introspection on every `tools/call`** - The server calls Keycloak's introspection endpoint for each tool invocation. This is simple and makes the "the server asks the identity provider" concept visible. In production, validate JWTs locally using Keycloak's JWKS endpoint with a key cache to avoid per-call latency.
- **In-memory state** - Deployments, secrets, and audit logs reset on restart. In production, use persistent storage and structured logging or a SIEM.
- **Secrets in CLI arguments** and **no TLS** - Same as the other agents. See [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations) for the full list.

## Running All Three Scenarios

```bash
run_agent mcp_llm_agent.py --mcp-url "$MCP_UNSECURED" --scenario no-auth --llm-url "$LLM_URL"
run_agent mcp_llm_agent.py --mcp-url "$MCP_SECURED" --scenario with-auth --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
run_agent mcp_llm_agent.py --mcp-url "$MCP_SECURED" --scenario scope-violation --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

The audit trail accumulates in memory across runs; each run correlates only its own requests. To start with clean `kubectl logs` and an empty trail, restart the servers. This drops the port-forward from Setup (start it again afterwards) and starts new metric series under a new `service_instance_id`, so do not do it between a run and its [metrics check](guide-validation-metrics.md):

```bash
kubectl -n mcp-server rollout restart deploy/mcp-server-secured deploy/mcp-server-unsecured
```

## Cleanup

Stop the port-forward started in Setup:

```bash
kill "$MCP_PF"
```

To remove the whole lab, see [`kind-setup/README.md`](../kind-setup/README.md#cleanup).
