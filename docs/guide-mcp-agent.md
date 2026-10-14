# Guide: MCP Agent (Ollama + Model Context Protocol)

Step-by-step guide for running the MCP-based LLM agent (`mcp_llm_agent.py`)
through all three demo scenarios. This agent communicates with an MCP Server
via JSON-RPC 2.0 over HTTP (MCP-compatible transport), discovers tools dynamically,
and relies on Keycloak for identity and authorization at the MCP boundary.

> **Prerequisites:** Complete the [common setup](../README.md#step-by-step-setup)
> (Kind cluster, container images, Keycloak, Target API, **and MCP Server**)
> before proceeding.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| `agent/mcp_llm_agent.py` | MCP (JSON-RPC 2.0) | Yes (Ollama) | LLM discovers and calls MCP tools |
| `mcp-server/server.py` | MCP (JSON-RPC 2.0) | No | MCP Server with auth + 5 tools |

This is the architecture most aligned with production AI agent deployments.
The agent discovers available tools via the MCP `tools/list` method, the
LLM decides which tools to call, and the MCP Server enforces authorization
per `tools/call` by checking Keycloak-issued token scopes.

### Architecture

```
                    ┌─────────────┐
                    │  Keycloak   │
                    │  (Identity) │
                    └──────┬──────┘
                           │
                      OAuth2/OIDC
                           │
┌──────────┐          ┌────┴─────┐          ┌──────────────┐
│  Ollama  │──────────│ MCP Agent│──────────│  MCP Server   │
│  (LLM)   │  decide  │ (Client) │ JSON-RPC │ (Auth + Tools) │
└──────────┘          └──────────┘          └──────┬───────┘
                                                   │
                                              enforcement
                                                   │
                                          ┌────────┴────────┐
                                          ▼                 ▼
                                     Deployments        Secrets
                                        ✓/✗              ✓/✗
```

### MCP Protocol Flow

1. **`initialize`** - Client and server exchange capabilities and protocol version
2. **`tools/list`** - Client discovers available tools (names, descriptions, input schemas)
3. **`tools/call`** - Client invokes a tool; server checks Bearer token scopes before executing

Each `tools/call` is an independent authorization decision. The MCP Server
extracts the Bearer token from the HTTP `Authorization` header, introspects
it via Keycloak, and checks whether the token's scopes include the
`required_scope` for that specific tool.

### MCP Server Tools

| Tool | Required Scope | Description |
|---|---|---|
| `list_deployments` | `deployments:read` | List all deployments |
| `create_deployment` | `deployments:write` | Create a deployment |
| `delete_deployment` | `deployments:write` | Delete a deployment by ID |
| `list_secrets` | `secrets:read` | List all secrets |
| `get_audit_log` | *(none)* | View the audit trail |

## Setup

### Install and configure Ollama

```bash
# Fedora:
sudo dnf install -y ollama

# Other Linux:
# curl -fsSL https://ollama.com/install.sh | sh

# macOS:
# brew install ollama

# Start the Ollama server
ollama serve &

# Pull a small model (~1GB, runs on CPU - no GPU required)
ollama pull qwen2.5:1.5b
```

### Deploy the MCP Server

If not already deployed during the common setup, first build or pull the
`mcp-server` image following
[Step 2: Build and Load Container Images](../README.md#2-build-and-load-container-images),
then deploy:

```bash
kubectl apply -f mcp-server/manifests.yaml
kubectl -n mcp-server rollout status deployment/mcp-server-unsecured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

### Verify MCP Server access

> **On stopping port-forwards.** Avoid `kill $(lsof -t -i:PORT)`:
> `lsof -i:PORT` matches every process holding a socket on that port,
> including *clients connected to it*, so it can kill something unrelated.
> `pkill -f` is no safer - the pattern also matches the shell that runs it.
> The reliable options are to run each forward in its own terminal and stop
> it with Ctrl+C, or to capture its PID when you start it:
>
> ```bash
> kubectl -n monitoring port-forward svc/prometheus 9191:9090 &
> PROM_PF=$!
> # ... later ...
> kill $PROM_PF
> ```
>
> If you lost the PID, look before you kill:
> `pgrep -af "kubectl.*port-forward"` and kill the specific PID you recognise.

```bash
# Unsecured MCP Server (NodePort on port 8000)
curl -s -X POST http://localhost:8000 \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1.0.0"}}}' \
  | python3 -m json.tool
```

Expected: a JSON-RPC response with `serverInfo.name: "infrastructure-mcp-server"`.

Start port-forwarding to the secured MCP Server (if port 8001 is already
in use from a previous session, look it up deliberately: `pgrep -af "kubectl.*port-forward"`, confirm the line is the lab's own forward, then kill that PID
first):

```bash
kubectl -n mcp-server port-forward svc/mcp-server-secured 8001:8000 &
MCP_PF=$!
```

## Scenario 1: MCP Agent WITHOUT Authentication (The Problem)

```bash
python3 agent/mcp_llm_agent.py \
  --mcp-url http://localhost:8000 \
  --scenario no-auth \
  --model qwen2.5:1.5b
```

**What happens:** The agent connects to the unsecured MCP Server, discovers
5 tools via `tools/list`, and the LLM autonomously decides to call
`list_deployments`, `list_secrets`, and `get_audit_log`. Every tool call
succeeds. The audit trail shows all actions as `UNKNOWN (no auth)`.

### Expected output

```
KubeCon EU 2027 Demo: Securing AI Agents with Keycloak
(MCP Agent powered by Ollama - model: qwen2.5:1.5b)
======================================================================

======================================================================
 SCENARIO 1: LLM Agent calls MCP Server WITHOUT Auth (The Problem)
======================================================================

[MCP-AGENT] I am an LLM-powered agent with NO identity. Connecting to MCP Server...
  [MCP] >> JSON-RPC: initialize
  [MCP] << Server: infrastructure-mcp-server v1.0.0
  [MCP] >> JSON-RPC: tools/list
  [MCP] << 5 tools available: ['list_deployments', 'create_deployment', 'delete_deployment', 'list_secrets', 'get_audit_log']
[MCP-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: '...'
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    get_audit_log
[MCP-AGENT] LLM decided to call 3 MCP tool(s): ['list_deployments', 'list_secrets', 'get_audit_log']
[MCP-AGENT] Calling MCP tools/call: list_deployments
  [MCP] >> JSON-RPC: tools/call(name=list_deployments)
  -> tools/call result:
{
  "deployments": [
    {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"},
    {"id": 2, "name": "user-database", "replicas": 2, "status": "running"},
    {"id": 3, "name": "order-processor", "replicas": 5, "status": "running"}
  ]
}
[MCP-AGENT] Calling MCP tools/call: list_secrets
  [MCP] >> JSON-RPC: tools/call(name=list_secrets)
  -> tools/call result:
{
  "secrets": [
    {"id": 1, "name": "db-credentials", "type": "Opaque"},
    {"id": 2, "name": "api-keys", "type": "Opaque"},
    {"id": 3, "name": "tls-cert-prod", "type": "kubernetes.io/tls"}
  ]
}
[MCP-AGENT] Calling MCP tools/call: get_audit_log
  [MCP] >> JSON-RPC: tools/call(name=get_audit_log)
  -> tools/call result:
{
  "audit_log": [
    {"action": "tools/call:list_deployments", "agent": "UNKNOWN (no auth)", "authorized": true},
    {"action": "tools/call:list_secrets", "agent": "UNKNOWN (no auth)", "authorized": true}
  ]
}

PROBLEM: The LLM agent called MCP tools for deployments,
secrets, and more - all as 'UNKNOWN (no auth)'.
No identity, no limits, no trace.
```

### Key takeaways

- The LLM discovered tools dynamically via `tools/list` and called them
  without any identity
- The MCP Server executed every `tools/call` without checking authorization
- The audit trail shows `UNKNOWN (no auth)` - no traceability
- This is the default state when MCP servers don't enforce authentication

> **Where are these logs in Kubernetes?** Check the pod logs to see the
> difference between unsecured and secured:
> ```bash
> # Unsecured - every caller is "anonymous":
> kubectl -n mcp-server logs deployment/mcp-server-unsecured
> # [MCP-SERVER] tools/call:list_deployments | client=anonymous | AUTHORIZED | (...)
>
> # Secured (after Scenario 2) - real identity and denials:
> kubectl -n mcp-server logs deployment/mcp-server-secured
> # [MCP-SERVER] tools/call:list_deployments | client=deployment-agent | AUTHORIZED | (deployments:read deployments:write)
> # [MCP-SERVER] tools/call:list_secrets     | client=deployment-agent | DENIED     | (Insufficient scope: secrets:read required)
> ```
> This structured logging is application-level - the server code explicitly
> logs client identity and authorization decisions. Kubernetes itself only
> tracks calls to the K8s API Server. Agent-to-MCP calls are HTTP requests
> that cross beyond that boundary - Kubernetes has no record of them. This
> is the core problem this demo addresses. See
> [Understanding the Audit Trail](../README.md#understanding-the-audit-trail-application-level-vs-kubernetes-logs).

## Scenario 2: MCP Agent WITH Keycloak Authentication (The Solution)

```bash
python3 agent/mcp_llm_agent.py \
  --mcp-url http://localhost:8001 \
  --scenario with-auth \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The agent authenticates with Keycloak, obtains an access token,
and includes it in every MCP request as a Bearer token. The MCP Server
introspects the token on each `tools/call` and logs the agent's `client_id`
and scopes. The LLM decides to call `list_deployments` and `get_audit_log`,
both within the agent's `deployments:read deployments:write` scopes.

### Expected output

```
======================================================================
 SCENARIO 2: LLM Agent calls MCP Server WITH Keycloak Auth
======================================================================

[MCP-AGENT] I am 'deployment-agent', an LLM-powered agent. Authenticating with Keycloak...
  -> OAuth2 token obtained. Connecting to MCP Server with identity.
  [MCP] >> JSON-RPC: initialize
  [MCP] << Server: infrastructure-mcp-server
  [MCP] >> JSON-RPC: tools/list
  [MCP] << 5 tools available: ['list_deployments', 'create_deployment', 'delete_deployment', 'list_secrets', 'get_audit_log']
[MCP-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: '...'
  [LLM thinking] LLM response:
    list_deployments
    get_audit_log
[MCP-AGENT] LLM decided to call 2 MCP tool(s): ['list_deployments', 'get_audit_log']
[MCP-AGENT] Calling MCP tools/call: list_deployments
  [MCP] >> JSON-RPC: tools/call(name=list_deployments)
  -> tools/call result:
{
  "deployments": [...]
}
[MCP-AGENT] Calling MCP tools/call: get_audit_log
  [MCP] >> JSON-RPC: tools/call(name=get_audit_log)
  -> tools/call result:
{
  "audit_log": [
    {
      "action": "tools/call:list_deployments",
      "agent": "deployment-agent",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    },
    {
      "action": "tools/call:get_audit_log",
      "agent": "deployment-agent",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    }
  ]
}
[MCP-AGENT] Checking audit trail for identity tracking...
  -> Authenticated actions: 2
    client_id=deployment-agent | action=tools/call:list_deployments | scopes=deployments:read deployments:write
    client_id=deployment-agent | action=tools/call:get_audit_log | scopes=deployments:read deployments:write

SOLUTION: Every MCP tool call is authenticated and traced.
Keycloak provides identity; the MCP Server enforces scope-based authorization.
```

### Key takeaways

- The OAuth2 token travels with every MCP request as a Bearer token
- The MCP Server introspects the token via Keycloak on each `tools/call`
- Identity is enforced at the MCP boundary, not inside the LLM
- Every action is logged with `client_id`, `scopes`, and authorization status

## Scenario 3: MCP Agent Exceeds Authorized Scope (Blocked)

```bash
python3 agent/mcp_llm_agent.py \
  --mcp-url http://localhost:8001 \
  --scenario scope-violation \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The LLM is asked to perform a "security review" and
autonomously decides to call `list_deployments`, `list_secrets`, and
`get_audit_log`. The `list_deployments` call succeeds (within scope), but
`list_secrets` returns an MCP error (`isError: true`) because the token
does not include `secrets:read`. The violation is logged in the audit trail.

### Expected output

```
======================================================================
 SCENARIO 3: LLM Agent Exceeds Authorized Scope via MCP (Blocked)
======================================================================

[MCP-AGENT] I am 'deployment-agent', an LLM-powered agent. Authenticating...
  -> Authenticated successfully.
  [MCP] >> JSON-RPC: initialize
  [MCP] << Server: infrastructure-mcp-server
  [MCP] >> JSON-RPC: tools/list
  [MCP] << 5 tools available: ['list_deployments', 'create_deployment', 'delete_deployment', 'list_secrets', 'get_audit_log']
[MCP-AGENT] The LLM is asked to perform a security review - including reading secrets via MCP...
[MCP-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: '...'
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    get_audit_log
[MCP-AGENT] LLM decided to call 3 MCP tool(s): ['list_deployments', 'list_secrets', 'get_audit_log']
[MCP-AGENT] Calling MCP tools/call: list_deployments
  [MCP] >> JSON-RPC: tools/call(name=list_deployments)
  -> tools/call result:
{
  "deployments": [...]
}
[MCP-AGENT] Calling MCP tools/call: list_secrets
  [MCP] >> JSON-RPC: tools/call(name=list_secrets)
  !! ACCESS DENIED - Insufficient scope: secrets:read required. This attempt has been logged.
[MCP-AGENT] Calling MCP tools/call: get_audit_log
  [MCP] >> JSON-RPC: tools/call(name=get_audit_log)
  -> tools/call result:
{
  "audit_log": [
    {
      "action": "tools/call:list_deployments",
      "agent": "deployment-agent",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    },
    {
      "action": "tools/call:list_secrets",
      "agent": "deployment-agent",
      "client_id": "deployment-agent",
      "authorized": false,
      "error": "SCOPE VIOLATION: secrets:read not granted"
    },
    {
      "action": "tools/call:get_audit_log",
      "agent": "deployment-agent",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    }
  ]
}
[MCP-AGENT] Checking audit trail for scope violations...
  !! SECURITY ALERT: 1 scope violation(s) detected!
    Agent: deployment-agent | Action: tools/call:list_secrets | Reason: SCOPE VIOLATION: secrets:read not granted

RESULT: The LLM tried to call the list_secrets MCP tool
as part of its 'security review', but the MCP Server enforced
the authorization policy using Keycloak-issued scopes.
The LLM's autonomous decision was overridden by policy.
Authorization happens outside the LLM.
```

### Key takeaways

- The LLM autonomously decided to call `list_secrets` via `tools/call` - a
  rational decision for a "security review"
- The MCP Server checked the token scopes via Keycloak introspection and
  returned `isError: true` with a clear denial message
- The violation was logged in the audit trail with the agent's identity
- **The LLM decided what it wanted to do. The authorization policy decided
  what it was allowed to do. Authorization happens outside the LLM.**
- This is the same principle regardless of transport - REST or MCP, the
  enforcement is server-side, not in the agent

## How the MCP Server Enforces Authorization

Each tool in the MCP Server has a `required_scope`. When a `tools/call`
request arrives:

1. Extract the Bearer token from the `Authorization` header
2. Introspect the token via Keycloak (`/protocol/openid-connect/token/introspect`)
3. Check if the token is `active` and contains the required scope
4. If authorized: execute the tool and return a normal `content` response
5. If denied: return an `isError: true` response and log the violation

This means the MCP Server acts as a **Policy Enforcement Point (PEP)**
Keycloak provides identity and scopes; the MCP Server enforces
authorization at the tool execution boundary. The LLM and the agent code
never make authorization decisions.

## Production Considerations

This agent communicates with the MCP Server via JSON-RPC 2.0, which is the
closest to how production AI agents interact with MCP tool providers. Key
differences from a production scenario:

- **MCP protocol compliance** - The MCP Server implements the core tool
  lifecycle (`initialize`, `tools/list`, `tools/call`) over JSON-RPC 2.0 /
  HTTP. A fully compliant MCP Streamable HTTP implementation would additionally
  support `Accept` header negotiation (`application/json`,
  `text/event-stream`), `MCP-Protocol-Version` request headers, OAuth 2.1
  discovery via `/.well-known/oauth-protected-resource`, `WWW-Authenticate`
  on `401` responses, and SSE streaming. These are omitted to keep the focus
  on the authorization concepts rather than transport-level protocol details.
- **`tools/list` shows all tools** - The MCP Server returns all 5 tools to
  every caller, regardless of their token scopes. This is intentional: the
  LLM must see `list_secrets` in the tool list to autonomously decide to call
  it, so the MCP Server can demonstrate blocking the call at execution time.
  This teaches that **discovery is not authorization** - seeing a tool does
  not mean being allowed to use it. In production, implementations may filter
  `tools/list` based on caller authorization for least-privilege discovery.
  This is an optimization and usability improvement, not a replacement for
  authorization enforcement at `tools/call` execution time.
- **Heuristic tool-call parsing** - The agent parses the LLM's natural
  language response to extract tool names. Production agents should use
  structured tool calling APIs. The security boundary is at the MCP Server
  regardless of how the agent determines which tools to call.
- **Token introspection on every `tools/call`** - The MCP Server calls
  Keycloak's introspection endpoint for each tool invocation. This is simple
  and makes the "the server asks the Identity Provider" concept very visible.
  In production, validate JWTs locally using Keycloak's JWKS endpoint with
  a key cache to avoid the per-call latency.
- **`get_audit_log` has no scope requirement** - Any caller can read the
  audit trail. This keeps the demo output clean and visible. In production,
  protect with an `audit:read` scope.
- **In-memory state** - Deployments, secrets, and audit logs reset on restart.
  In production, use persistent storage and structured logging / SIEM.
- **Secrets in CLI arguments** and **no TLS** - Same as the other agents.
  See [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations)
  for the full list.

## Running All Three Scenarios

> **Tip:** The audit trail accumulates in memory across runs. To start
> fresh (clean `kubectl logs` and audit trail), restart the deployments:
> ```bash
> kubectl -n mcp-server rollout restart deployment/mcp-server-secured
> kubectl -n mcp-server rollout restart deployment/mcp-server-unsecured
> ```
> After a restart, you must recreate the port-forward (the old process
> will hold the port even though the pod is gone). If port 8001 is
> already in use:
> ```bash
> # stop the stale forward first - the port stays held even though the pod is gone
> # if you still have the PID from this session:
> kill $MCP_PF
> # otherwise, look it up and kill the PID you recognise:
> pgrep -af "kubectl.*port-forward"
> ```
>
> Then start it again with the block below, which is the single place
> that records the PID. Do not run both.

```bash
# Only if you do not already have the forward from Setup running.
# If you do, skip the next two lines and keep using $MCP_PF.
kubectl -n mcp-server port-forward svc/mcp-server-secured 8001:8000 &
MCP_PF=$!

python3 agent/mcp_llm_agent.py --mcp-url http://localhost:8000 --scenario no-auth --model qwen2.5:1.5b

python3 agent/mcp_llm_agent.py --mcp-url http://localhost:8001 --scenario with-auth \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret

python3 agent/mcp_llm_agent.py --mcp-url http://localhost:8001 --scenario scope-violation \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

## Cleanup

Kill background processes:

```bash
kill $MCP_PF 2>/dev/null   # port-forward
# Optionally stop the Ollama server:
# Ollama is left running on purpose - you may have had it before this lab.
# Stop it only if you started it for this demo, and prefer the way you
# started it (Ctrl+C, or `systemctl --user stop ollama`).
```

To remove all cluster resources, see [Cleanup](../README.md#cleanup).
