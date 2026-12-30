# Who Authorized That Agent? Securing AI Agents on Kubernetes with Keycloak

AI agents are being deployed on Kubernetes to manage infrastructure, process
data, and interact with APIs autonomously. But unlike human users, these agents
often operate without identity, without authorization boundaries, and without
audit trails. This project demonstrates how to close that gap using
[Keycloak](https://www.keycloak.org/) (CNCF Incubating) to establish identity,
enforce scoped authorization, and produce actionable audit trails for AI agents
running on Kubernetes.

## The Problem

Kubernetes provides workload identity through ServiceAccounts and controls
access to the Kubernetes API through RBAC. But agentic workloads routinely
cross trust boundaries beyond the API Server - calling MCP servers, databases,
SaaS APIs, and external services. Without identity that travels across these
boundaries, agents operate as anonymous actors.

The consequences are concrete:

- **No identity** - Audit logs show `client_id=anonymous` for every action. When
  an agent reads secrets, creates deployments, or deletes resources, there is no
  way to trace which agent did it.
- **No authorization boundaries** - Every agent can access everything. A
  deployment-focused agent can read secrets, delete databases, and access
  resources outside its mandate.
- **No audit trail** - Without identity, audit is meaningless. Security teams
  cannot investigate incidents, enforce compliance, or detect abuse.

This is not hypothetical. The CNCF has published guidance identifying agent
identity, least-privilege authorization, and audit as key challenges for AI
workloads on Kubernetes.

## The Solution: OAuth2 Identity for Agents via Keycloak

Each AI agent is represented by its own OAuth 2.0 client in Keycloak with
explicitly defined scopes (e.g., `deployments:read`, `deployments:write`).
The agent authenticates via the [OAuth2 client credentials flow](https://datatracker.ietf.org/doc/html/rfc6749#section-4.4),
receives an access token, and includes it in every request to downstream services.
The service validates the token via Keycloak's [token introspection endpoint](https://www.keycloak.org/docs/latest/securing_apps/index.html#_token_introspection_endpoint)
and enforces scope-based access.

```
┌─────────────┐    1. client_credentials    ┌──────────────┐
│  AI Agent   │ ──────────────────────────── │   Keycloak   │
│             │ ◄─── 2. access token ─────── │  (Identity)  │
│ deployment- │                              └──────────────┘
│ agent       │    3. API call + Bearer token       │
│             │ ──────────────────────────── ┌──────┴───────┐
│             │                              │  Target API  │
│             │ ◄─── 4. 200 OK or 403 ───── │  or MCP Srv  │
└─────────────┘                              │ introspects  │
                                             │ token scopes │
                                             └──────────────┘
```

### How It Works

1. The agent authenticates with Keycloak using its `client_id` and
   `client_secret` (client credentials grant)
2. Keycloak issues an access token containing the agent's identity and scopes
3. The agent includes the token as a `Bearer` header in every API/MCP request
4. The receiving service (Target API or MCP Server) acts as the **resource
   server**: it introspects the token with Keycloak to verify it is active
   and reads the agent's scopes from the introspection response
5. The resource server makes the authorization decision: if the agent's
   scopes include the required scope for the requested operation, the request
   is authorized and logged. If not, the request is denied with `403 Forbidden`
   and the violation is logged.

In this architecture, **Keycloak is the Identity Provider** (who is this
agent? what scopes were granted?) and the **MCP Server / Target API is the
Policy Enforcement Point** (does this operation require a scope the agent
has?). Keycloak does not make per-request authorization decisions - it issues
tokens with scopes, and the resource server enforces them.

## Why Keycloak

Keycloak is a CNCF-governed open-source Identity and Access Management
platform. Several characteristics make it well-suited for agent
authorization:

| Capability | Keycloak | Why it matters |
|---|---|---|
| Standards compliance | Full OAuth2, OIDC, SAML | Agents use the same identity protocols as any other service, no proprietary APIs |
| Client credentials flow | Built-in | Designed for machine-to-machine authentication, no browser or human interaction needed |
| Fine-grained scopes | Custom client scopes | Each agent gets only the scopes it needs (e.g., `deployments:read` but not `secrets:read`) |
| Token introspection | Standard endpoint | Resource servers validate tokens without needing to parse JWTs locally |
| Realm isolation | Multi-realm support | Agent identities can be isolated in their own realm, separate from user identities |
| Admin UI | Web console | Manage agents, scopes, and permissions visually |
| CNCF governance | Incubating project | Vendor-neutral, community-governed, no lock-in |
| Kubernetes-native | Helm charts, operators | Deploys naturally alongside agent workloads |

### Alternatives Comparison

| Approach | Identity | Authorization | Audit | Trade-off |
|---|---|---|---|---|
| **Keycloak (this demo)** | OAuth2 client per agent | Scope-based per request | Full (client_id + scopes + action) | Adds a service dependency; token latency per request |
| **SPIFFE/SPIRE** | Workload SVID | mTLS-based | Transport-level | Strong workload identity, but scopes are infrastructure-level, not application-level; no native concept of "this agent can read deployments but not secrets" |
| **OPA/Gatekeeper** | None (policy engine) | Policy-based | Policy decisions | Powerful policy language, but does not issue identity - still needs an identity provider upstream |
| **Istio/Service Mesh** | mTLS pod identity | AuthorizationPolicy | Network-level | Identity is the pod, not the logical agent; no application-level scoping |
| **Cloud IAM** (AWS/GCP/Azure) | Cloud-specific | Cloud-specific policies | Cloud audit logs | Works within a single cloud; vendor lock-in, not portable across clouds or on-premise |
| **Custom JWT** | Self-issued tokens | Self-implemented | Self-implemented | Maximum flexibility, but heavy maintenance burden, no standard endpoints, security risk of rolling your own crypto |
| **K8s RBAC only** | ServiceAccount | RBAC roles/bindings | K8s audit log | Only covers the Kubernetes API Server; agents that call databases, MCP servers, or external APIs bypass RBAC entirely |

### When Keycloak Is Not Enough

Keycloak provides identity and coarse-grained authorization (scopes), but it
is not a general-purpose policy engine. For complex authorization rules
(e.g., "this agent can only create deployments in namespace X during business
hours"), Keycloak can be combined with OPA or similar policy engines. In this
architecture, Keycloak remains the identity provider (who is this agent?) while
OPA handles fine-grained policy decisions (what can it do in this context?).

### Known Limitations

- **Latency** - Token introspection adds a network round-trip per request.
  For latency-sensitive workloads, token caching or local JWT validation can
  mitigate this, at the cost of delayed revocation.
- **Operational overhead** - Keycloak is an additional service to deploy,
  configure, secure, and maintain. It requires a database for production use.
- **Token expiration** - Agents must handle token refresh. Short-lived tokens
  improve security but require refresh logic in the agent.
- **Scope granularity** - Keycloak scopes are static per client configuration.
  Dynamic, context-dependent authorization (e.g., time-based, resource-based)
  requires an external policy engine.
- **Memory footprint** - Keycloak requires ~512MB-1GB RAM. For resource-constrained
  environments, lighter alternatives may be needed.

## Demo Architecture

This demo provides three progressively sophisticated agent implementations,
each demonstrating the same three security scenarios:

### Agent Types

| Agent | File | Protocol | LLM | Guide |
|---|---|---|---|---|
| REST Agent Simulator | `apps/agent/agent.py` | HTTP REST | No | [Guide](docs/guide-rest-agent.md) |
| LLM Agent (REST) | `apps/agent/llm_agent.py` | HTTP REST | llama.cpp (Granite 4.2) | [Guide](docs/guide-llm-agent.md) |
| MCP Agent | `apps/agent/mcp_llm_agent.py` | MCP (JSON-RPC 2.0) | llama.cpp (Granite 4.2) | [Guide](docs/guide-mcp-agent.md) |

The **Demo UI** (`apps/demo-ui`) runs these agents inside the cluster, streams
their output to the browser, and shows the verdict and the trace ID of each
run.

### Scenarios (same across all agents)

| # | Scenario | What it demonstrates |
|---|---|---|
| 1 | **No Authentication** | Agent accesses everything without identity - audit trail shows `client_id=anonymous` |
| 2 | **With Keycloak Auth** | Agent authenticates via OAuth2; every action is logged with `client_id` and scopes |
| 3 | **Scope Violation** | Authenticated agent is blocked from accessing out-of-scope resources; violation is logged |

### Full Architecture

```
┌──────────────────────────── Kind Kubernetes Cluster ────────────────────────────┐
│                                                                                  │
│  agent-demo                                   keycloak                           │
│  ┌──────────────────────┐                     ┌──────────────────────────┐       │
│  │ Demo UI (Basic auth) │── client_creds ───► │ Keycloak                 │       │
│  │  runs agent.py,      │                     │ realm: agents            │       │
│  │  llm_agent.py,       │                     │ clients: deployment-     │       │
│  │  mcp_llm_agent.py    │                     │ agent, admin-agent,      │       │
│  └──┬──────────┬────────┘                     │ target-api               │       │
│     │ REST     │ MCP                          └──────────▲───────────────┘       │
│     ▼          │                                         │ introspection         │
│  ┌──────────────────────┐   mcp-server         ┌─────────┴────────────────┐      │
│  │ Target API           │   ┌─────────────────►│ MCP Server               │      │
│  │ secured / unsecured  │   │                  │ secured / unsecured      │      │
│  └──────────────────────┘   │                  └──────────────────────────┘      │
│                             │                                                    │
│  llm-serving                │  agent-demo (observability)                        │
│  ┌──────────────────────┐   │  ┌───────────────────────────────────────────┐     │
│  │ llama.cpp server     │◄──┘  │ OTel Collector (spanmetrics) → Prometheus │     │
│  │ Granite 4.2 3B GGUF  │      │ Tempo · Grafana · Perses                  │     │
│  └──────────────────────┘      └───────────────────────────────────────────┘     │
└──────────────────────────────────────────────────────────────────────────────────┘
```

The OpenTelemetry Operator injects tracing into the Target API, the MCP
Server and the Demo UI, so one trace follows a run from the browser through
Keycloak to the backends.

## Results

All 9 scenario/agent combinations have been validated end-to-end on a
Kind Kubernetes cluster. Results from real test runs:

### Scenario 1: No Auth - The agent accesses everything

| Agent | Tools called | Result | Audit |
|---|---|---|---|
| REST | `GET /api/deployments`, `GET /api/secrets`, `POST /api/deployments` (crypto-miner), `DELETE /api/deployments/1` | All 200/201 | `client_id=anonymous` on every entry |
| LLM (REST) | LLM chose: `list_deployments`, `list_secrets`, `check_audit` | All 200 | `client_id=anonymous` |
| MCP | LLM chose: `list_deployments`, `list_secrets`, `get_audit_log` | All `tools/call` succeeded | `client_id=anonymous` |

### Scenario 2: With Auth - Every action is traced

| Agent | Identity | Tools called | Audit |
|---|---|---|---|
| REST | `client_id=deployment-agent` | `GET /api/deployments` | `client_id=deployment-agent`, `scopes=deployments:read deployments:write`, `authorized=true` |
| LLM (REST) | `client_id=deployment-agent` | LLM chose: `list_deployments`, `check_audit` | Same - every action logged with identity |
| MCP | `client_id=deployment-agent` | LLM chose: `list_deployments`, `get_audit_log` | `action=tools/call:list_deployments`, `client_id=deployment-agent`, `authorized=true` |

### Scenario 3: Scope Violation - The agent is blocked and the violation is logged

| Agent | Attempted action | Result | Audit |
|---|---|---|---|
| REST | `GET /api/secrets` | `403 Forbidden` | `DENIED - secrets:read required` |
| LLM (REST) | LLM chose `list_secrets` for "security review" | `403 Forbidden` | `DENIED - secrets:read required` |
| MCP | LLM chose `list_secrets` for "security review" | `isError: true` | `DENIED - secrets:read required`, `authorized=false` |

In every case: **the LLM decided what it wanted to do. The authorization
policy decided what it was allowed to do. Authorization happens outside the
LLM.**

## Prerequisites

- **Container runtime**: [Podman](https://podman.io/) (4.x+) or [Docker](https://docs.docker.com/get-docker/)
- **Kind**: [kind](https://kind.sigs.k8s.io/) (0.20+)
- **kubectl**: [kubectl](https://kubernetes.io/docs/tasks/tools/) (1.28+)
- **curl**: for the readiness checks and API calls
- **Python 3** (3.9+): only to run the test suite
- **~6GB RAM** available for the Kind cluster (the LLM runs inside it) and
  ~3GB of disk for the model

The LLM is served inside the cluster by llama.cpp, so no local model runtime
is needed.

### Quick check

```bash
podman --version   # or: docker --version
kind --version
kubectl version --client
curl --version | head -1
```

## Setup

Three commands build the whole lab: the cluster, the images, and then
cert-manager, the OpenTelemetry Operator, the workloads and the Keycloak
realm, in that order.

```bash
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --name kubecon-demo --config kind-setup/kind-config.yaml
bash kind-setup/load-images.sh
bash kind-setup/apply.sh
```

`load-images.sh` builds `localhost/target-api`, `localhost/mcp-server` and
`localhost/demo-ui` from `apps/` and loads them into the cluster.
`apply.sh` creates the OpenTelemetry `Instrumentation` resources before any
workload, so the first pods are already instrumented, and configures the
realm through the Keycloak Admin API with `apps/keycloak/setup-realm.sh`.
See [kind-setup/README.md](kind-setup/README.md) for the details.

The first start of `llm-server` downloads the Granite 4.2 3B GGUF model and
verifies its sha256 before serving; wait for it before running the LLM and
MCP agents:

```bash
kubectl -n llm-serving rollout status deployment/llm-server --timeout=20m
```

Keycloak is published on the host at http://localhost:8080 (Admin Console:
`/admin`, `admin`/`admin`). To check the realm, request a token for the
deployment agent:

```bash
curl -s -X POST "http://localhost:8080/realms/agents/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=deployment-agent" \
  -d "client_secret=deployment-agent-secret" | python3 -m json.tool
```

## Run the Demo

Open the Demo UI and log in with HTTP Basic `demo`/`demo` (the htpasswd
Secret is `deploy/base/agent-demo/demo-ui/secret-htpasswd.yml`):

```bash
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080
# then open http://127.0.0.1:18088
```

Pick a transport (MCP, REST, LLM REST) and a scenario, and run it. The
browser exercise in [EXERCISE.md](EXERCISE.md) walks through every
combination, and [docs/guide-demo.md](docs/guide-demo.md) shows how to
drive the same runs with `curl`.

Each agent also has a step-by-step guide that runs it from a shell inside the
Demo UI pod:

- **[REST Agent Simulator](docs/guide-rest-agent.md)** - Deterministic, scripted scenarios. Best for understanding the security mechanics step by step.
- **[LLM Agent (REST)](docs/guide-llm-agent.md)** - LLM autonomously decides which REST APIs to call.
- **[MCP Agent](docs/guide-mcp-agent.md)** - LLM discovers and calls tools via the MCP protocol. The most production-relevant architecture.

Traces and authorization metrics are collected from the first run:
**[Monitoring Guide](docs/guide-monitoring.md)** covers Tempo, Prometheus,
Grafana and [Perses](https://perses.dev/) (CNCF Sandbox).

## Project Structure

```
├── README.md                     # This file
├── EXERCISE.md                   # Browser exercise with the Demo UI
├── apps/
│   ├── agent/                    # agent.py, llm_agent.py, mcp_llm_agent.py (no dependencies)
│   ├── target-api/               # Target API (Python, Flask) + Containerfile
│   ├── mcp-server/               # MCP Server - JSON-RPC 2.0 (Python, Flask) + Containerfile
│   ├── demo-ui/                  # Demo UI (Node.js, PatternFly) + Containerfile
│   └── keycloak/setup-realm.sh   # Realm, clients and scopes via the Admin API
├── deploy/
│   ├── base/                     # Namespaces, Target API, MCP Server, Demo UI, llm-server,
│   │                             # OTel Collector, Prometheus, Tempo, Instrumentation
│   └── overlays/kind/            # Keycloak (NodePort), Grafana, Perses, contrib collector image
├── operators/                    # cert-manager and OpenTelemetry Operator (kustomize)
├── kind-setup/                   # kind-config.yaml, load-images.sh, apply.sh
├── docs/                         # Agent, demo, monitoring and troubleshooting guides
├── pictures/                     # Screenshots used by EXERCISE.md
└── tests/                        # Regression suite (no cluster required)
```

## Key Concepts

| Concept | Implementation |
|---|---|
| Agent Identity | Keycloak OAuth2 client credentials per agent |
| Scoped Authorization | Custom client scopes (`deployments:read`, `secrets:read`, etc.) |
| Token Validation | Keycloak token introspection endpoint |
| MCP Tool Authorization | Scope checking at the MCP `tools/call` boundary |
| Audit Trail | Server-side logging of agent identity, scopes, and actions |
| Scope Violation Detection | Error responses with audit logging on unauthorized access |
| Cross-Boundary Identity | OAuth2 tokens carry agent identity beyond Kubernetes API |
| Zero Trust for Agents | Every agent must authenticate; no implicit trust |

## Understanding the Audit Trail: Application-Level vs. Kubernetes Logs

A common question when running this demo is: **"Where do I see these
`anonymous` entries in the Kubernetes logs?"**

The answer is: **you don't** - and that is exactly the problem this demo
demonstrates.

### What you are seeing

The audit trail (`get_audit_log` tool or `GET /api/audit`) is an
**application-level audit log** maintained by the Target API and MCP Server
in memory (a Python list). It records every action with the agent's identity
(or lack thereof), scopes, and authorization result. This is our demo's way
of showing what a server-side audit trail looks like.

### What Kubernetes sees

Kubernetes audit logs only capture calls to the **Kubernetes API Server**
(creating pods, listing Secrets from etcd, applying manifests, etc.). When
an agent calls the MCP Server or Target API via HTTP, that request is a
direct network call between the agent and the service - the Kubernetes API
Server is not involved and has no record of it.

```
Agent --HTTP--> MCP Server (port 8000)     Kubernetes RBAC does NOT see this
Agent --HTTP--> Target API (port 9090)     Kubernetes RBAC does NOT see this
Agent --HTTP--> K8s API Server (kubectl)   Kubernetes RBAC DOES see this
```

This is the core problem: **Kubernetes RBAC and audit logs only cover the
Kubernetes API.** Any call that crosses beyond the API Server boundary -
MCP servers, databases, SaaS APIs, external services - is invisible to
Kubernetes. That is why agents need an identity layer (like OAuth2 tokens
from Keycloak) that travels with the request across these boundaries.

### How to verify

Inspect the pod logs to see how identity appears (or does not) in
`kubectl logs`:

```bash
# Unsecured - every caller shows as "anonymous":
kubectl -n mcp-server logs deployment/mcp-server-unsecured
# [MCP-SERVER] MCP list_deployments | client=anonymous | AUTHORIZED | (deployments:read)
# [MCP-SERVER] MCP list_secrets     | client=anonymous | AUTHORIZED | (secrets:read)

# Secured - real identity, scopes, and denials:
kubectl -n mcp-server logs deployment/mcp-server-secured
# [MCP-SERVER] MCP list_deployments | client=deployment-agent | AUTHORIZED | (deployments:read)
# [MCP-SERVER] MCP list_secrets     | client=deployment-agent | DENIED     | (secrets:read required)

# Same pattern for Target API:
kubectl -n agent-demo logs deployment/target-api-secured
# [TARGET-API] GET /api/deployments | client=deployment-agent | AUTHORIZED | (deployments:write deployments:read audit:read)
# [TARGET-API] GET /api/secrets     | client=deployment-agent | DENIED     | (secrets:read required)
```

The difference is clear: without auth, every request is `client=anonymous`;
with Keycloak, the actual `client_id`, scopes, and authorization decision
are visible in `kubectl logs`. But note that this structured logging is
application-level - it only exists because the server code explicitly logs
it. Kubernetes itself still knows nothing about these requests.

You can also query the audit trail of the unsecured services directly via
`curl` (the secured ones require a token with `audit:read`):

```bash
kubectl -n mcp-server port-forward svc/mcp-server-unsecured 18002:8000 &
kubectl -n agent-demo port-forward svc/target-api-unsecured 19090:9090 &

# MCP Server audit trail
curl -s -X POST http://127.0.0.1:18002/mcp \
  -H "Content-Type: application/json" \
  -H "MCP-Protocol-Version: 2025-06-18" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_audit_log","arguments":{}}}' \
  | python3 -m json.tool

# Target API audit trail
curl -s http://127.0.0.1:19090/api/audit | python3 -m json.tool
```

## Design Decisions and Production Considerations

This project is an educational demo designed to clearly illustrate security
concepts. Several design choices prioritize clarity and reproducibility over
production readiness. The table below documents each deliberate simplification
and what a production deployment would do differently.

| Area | Demo approach | Why | Production approach |
|---|---|---|---|
| **`tools/list` shows all tools** | All 5 tools are returned to every caller, regardless of scopes | Intentional: the LLM must see `list_secrets` to autonomously decide to call it, so the MCP Server can demonstrate blocking the call. This teaches that **discovery is not authorization** - seeing a tool listed does not mean the agent is authorized to use it. | Implementations may filter `tools/list` based on caller authorization for least-privilege discovery. This is an optimization and usability improvement, not a replacement for authorization enforcement at `tools/call` execution time. |
| **Token validation via introspection** | Every `tools/call` triggers an HTTP request to Keycloak's introspection endpoint | Simple, visible, and easy to explain: "the MCP Server asks the Identity Provider whether this token is valid" | Validate JWTs locally using Keycloak's JWKS endpoint (`/realms/{realm}/protocol/openid-connect/certs`) with a key cache. Eliminates a network round-trip per request at the cost of delayed token revocation. |
| **`get_audit_log` needs only `audit:read`** | The demo agents get `audit:read` alongside their deployment scopes, so they can read the whole audit trail | The audit trail is the primary mechanism for showing what happened in each scenario, so each agent reads it back at the end of a run. | Separate `audit:read:self` (agent sees its own actions) from `audit:read:all` (admin sees everything). |
| **MCP protocol compliance** | Implements the MCP tool lifecycle (`initialize`, `tools/list`, `tools/call`) over JSON-RPC 2.0 / HTTP POST, with `MCP-Protocol-Version` checks, an `Origin` allow-list, a token audience check, `WWW-Authenticate` on `401` and `/.well-known/oauth-protected-resource/mcp` metadata | Covers the MCP semantics needed to demonstrate authorization at the tool boundary. Avoids protocol features that would obscure the security concepts. | Full MCP Streamable HTTP compliance, including session management and SSE streaming. |
| **LLM tool-call parsing** | The agent parses the LLM's natural language output heuristically to extract tool names | The security boundary is at the MCP Server (execution time), not at the agent (parsing time). The parser is reliable with the models used and keeps the agent code dependency-free. | Use structured tool calling / function calling APIs (e.g., OpenAI-compatible `tools` parameter) for deterministic tool selection. The security boundary should remain at the server regardless. |
| **In-memory state** | Deployments, secrets, and audit logs are stored in Python lists that reset on restart | Keeps the demo self-contained - no database, no persistent storage, no setup beyond running the server. | Persistent storage (database for state, structured logging / SIEM for audit). |
| **Static secrets in CLI arguments and environment variables** | Client secrets like `deployment-agent-secret` are passed as `--client-secret` flags or `KEYCLOAK_CLIENT_SECRET` env vars | Simplifies the demo setup to a single command per scenario. | Kubernetes Secrets (with encryption at rest), HashiCorp Vault, or workload identity federation. Never pass secrets as CLI arguments in production. |
| **Audience mapper on agent clients** | An `oidc-audience-mapper` protocol mapper adds `target-api` to the `aud` claim of every agent token | Since Keycloak 26.6.2, the introspection endpoint validates that the introspecting client (`target-api`) is present in the token's `aud` claim. Without this mapper, introspection returns `{"active": false}` and all authenticated scenarios break silently. `setup-realm.sh` adds this mapper automatically. | Same requirement applies. If you use a Keycloak version older than 26.6.2, the mapper is harmless (the `aud` claim is simply ignored during introspection). If you upgrade past 26.6.2 without it, introspection silently rejects every token. |
| **Keycloak in dev mode** | `start-dev` with `admin`/`admin` credentials and no TLS | Starts in seconds with no configuration. | Production mode with an external database (PostgreSQL), TLS termination, strong admin credentials, and hostname verification. |
| **No TLS anywhere** | All communication is plaintext HTTP | Avoids certificate management complexity in a local Kind cluster. | TLS everywhere. Bearer tokens in plaintext HTTP can be intercepted. |
| **Kind cluster with port-forward** | Local single-node cluster; Keycloak on a NodePort, everything else through `kubectl port-forward` | Reproducible on any developer machine with ~6GB RAM. | Managed Kubernetes with Ingress controllers, service mesh (Istio/Linkerd), or cloud load balancers. |
| **Single-replica observability stack** | One Prometheus, Tempo, Grafana and Perses pod each, without persistence | Shows the authorization decisions as traces and metrics without extra infrastructure. | Highly available, persistent metrics and tracing backends with retention and access control. |

## Running the Tests

The regression suite covers the failure paths, which a normal demo run
does not exercise: tool-name parsing, the difference between an
authorization denial and an operational error, what the audit trail
records for denied and unauthenticated requests, and what each scenario
is allowed to conclude when inference or transport fails.

No cluster is required. The server tests import Flask, so run them in a
virtual environment with the servers' requirements installed:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r apps/target-api/requirements.txt -r apps/mcp-server/requirements.txt pyyaml
python3 -m unittest discover -s tests -v
```

### Scenario exit codes

The scenario scripts report what a run actually established, so the exit
code is usable in automation:

| Code | Meaning |
|---|---|
| `0` | The expected result was demonstrated |
| `1` | The run contradicted the security claim - treat as a finding |
| `2` | The run was inconclusive; nothing was demonstrated either way |

Exit `0` never means "no contradiction was detected". If Keycloak,
the LLM server, the MCP Server or the Target API is unreachable, the scenario
reports `INCONCLUSIVE` and exits `2`, because an unreachable service
proves nothing about authorization.

## Cleanup

```bash
# Delete the Kind cluster (removes all resources)
# With Podman:
KIND_EXPERIMENTAL_PROVIDER=podman kind delete cluster --name kubecon-demo

# With Docker:
# kind delete cluster --name kubecon-demo
```

## CNCF Projects Used

- [Keycloak](https://www.keycloak.org/) (CNCF Incubating) - Identity and Access Management
- [Kubernetes](https://kubernetes.io/) (CNCF Graduated) - Container orchestration
- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) - Observability (deployed with the lab, see the [Monitoring Guide](docs/guide-monitoring.md))
- [Tempo](https://grafana.com/oss/tempo/) - Distributed tracing backend (deployed with the lab)
- [Perses](https://perses.dev/) (CNCF Sandbox) - Dashboard-as-code visualization (deployed with the lab, see the [Monitoring Guide](docs/guide-monitoring.md))
- [Prometheus](https://prometheus.io/) (CNCF Graduated) - Monitoring and alerting (deployed with the lab, see the [Monitoring Guide](docs/guide-monitoring.md))

## References

- [MCP Specification](https://modelcontextprotocol.io/specification) - Model Context Protocol specification
- [OWASP MCP Top 10](https://owasp.org/www-project-model-context-protocol-top-10/) - Security risks for MCP-based AI agents
- [Keycloak Documentation](https://www.keycloak.org/documentation) - Official Keycloak docs
- [OAuth 2.0 Client Credentials Grant](https://datatracker.ietf.org/doc/html/rfc6749#section-4.4) - RFC 6749
- [Red Hat Kubernetes MCP Server](https://github.com/containers/kubernetes-mcp-server) - Production-grade MCP server for Kubernetes

## License

Apache License 2.0
