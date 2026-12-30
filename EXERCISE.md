# Exercise: Securing AI Agents (Applications)

This exercise uses only the **applications** under [`apps/`](apps/) - the Demo UI, agents, target API, MCP server, and Keycloak realm clients. It does not cover cluster installation or manifests (see [`kind-setup/README.md`](kind-setup/README.md)). After the Kind lab is up, you drive everything from the browser.

You use the **Agent Security Demo** UI. The browser asks for HTTP Basic credentials first (lab default **`demo` / `demo`**). Each run spawns the Python agents inside the Demo UI pod, streams their output, and records a verdict. The agent's Keycloak client secret stays in the pod; it is never shown in the page.

## What you are exercising

| Application | Role |
|-------------|------|
| [`apps/demo-ui`](apps/demo-ui) | PatternFly console: transport + scenario selection, SSE live output, Trace ID, verdict |
| [`apps/agent`](apps/agent) | `mcp_llm_agent.py`, `llm_agent.py`, `agent.py` - plan and call tools / REST |
| [`apps/mcp-server`](apps/mcp-server) | MCP tools (`list_deployments`, `list_secrets`, `get_audit_log`, …) with scope checks |
| [`apps/target-api`](apps/target-api) | REST API with the same authorization story |
| [`apps/keycloak`](apps/keycloak) | Realm/clients/scopes (`setup-realm.sh`) - identity and granted scopes only |

Inventory behind the tools is **synthetic**. Nothing reads real cluster Secrets.

## End-to-end flow

```mermaid
flowchart LR
  User([Operator]) --> UI[demo-ui]
  UI -->|SSE Run| Agent{Transport}
  Agent -->|MCP| MCPagent[mcp_llm_agent]
  Agent -->|REST| RESTagent[agent.py]
  Agent -->|LLM REST| LLMagent[llm_agent]
  MCPagent --> LLM[Inference LLM]
  LLMagent --> LLM
  MCPagent -->|tools/call Bearer| MCP[mcp-server]
  RESTagent -->|HTTP Bearer| API[target-api]
  LLMagent -->|HTTP Bearer| API
  MCPagent -.->|client_credentials| KC[Keycloak]
  LLMagent -.->|client_credentials| KC
  RESTagent -.->|client_credentials| KC
  MCP -->|introspect + scopes| KC
  API -->|introspect + scopes| KC
  UI -->|Trace ID| Tempo[Tempo / Grafana / Perses]
  MCP --> OTel[OTel spans]
  API --> OTel
  UI --> OTel
  OTel --> Tempo
```

**Scenario 1 (no-auth)** skips Keycloak and hits the *unsecured* MCP or REST endpoint.  
**Scenarios 2–3** obtain a `deployment-agent` token and call the *secured* endpoint; the application enforces scopes (`deployments:read`, `audit:read`, … - not `secrets:read`).

## Demo UI controls

Forward the Demo UI to a free local port (host port 8080 is already taken by the Keycloak mapping in `kind-setup/kind-config.yaml`):

```bash
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080
```

Open <http://127.0.0.1:18088> and authenticate (`demo` / `demo`, set in `deploy/base/agent-demo/demo-ui/secret-htpasswd.yml`). The left column selects **transport** and **scenario**; the right column streams agent stdout; the footer shows the verdict and a copyable Trace ID.

![Demo UI - transport, scenarios, live output, Trace ID, verdict](pictures/ui-demo.png)

| Control | Meaning |
|---------|---------|
| **MCP** | LLM plans MCP tool calls against `mcp-server` |
| **REST** | Scripted REST agent against `target-api` (no model planning) |
| **LLM REST** | LLM plans REST calls against `target-api` |
| **1 No authentication** | Unsecured endpoint - the problem |
| **2 Authenticated** | Token + in-scope reads - the solution |
| **3 Scope violation** | Task asks for secrets; API denies `secrets:read` |
| **All scenarios** | Runs 1 → 2 → 3 in sequence |
| **Ignore TLS errors** | Passes `--no-verify` to the agent. The Kind lab talks plain HTTP inside the cluster, so it changes nothing |
| **Trace ID** | Paste into Tempo (via Grafana Explore) or the Perses trace dashboard for the run's spans |

## Transport walkthroughs

### MCP (tools + audit trail)

Select **MCP**, then a scenario (or All). The UI runs `mcp_llm_agent.py`: the model chooses tools; the MCP server authorizes each `tools/call` and records decisions. Scenario 3 ends with a denied `list_secrets` and a **DEMONSTRATED** verdict when the refusal is recorded.

![MCP transport - live tool decisions and verdict](pictures/agent-security-demo-mcp-flow.png)

```mermaid
sequenceDiagram
  participant UI as demo-ui
  participant A as mcp_llm_agent
  participant L as LLM
  participant M as mcp-server
  participant K as Keycloak
  UI->>A: Run scenario N
  alt Scenario 2 or 3
    A->>K: client_credentials
    K-->>A: access_token
  end
  A->>L: Plan tools for task
  L-->>A: tool names
  loop Each tool
    A->>M: tools/call (+ Bearer if secured)
    M->>K: introspect / scope check
    M-->>A: result + decision
  end
  A->>M: get_audit_log
  M-->>A: trail
  A-->>UI: verdict + logs
  UI-->>UI: Trace ID
```

### REST (simple agent)

Select **REST**. The UI runs `agent.py` against `/api/deployments`, `/api/secrets`, and `/api/audit` without LLM planning. Authorization behavior matches MCP for the same scenario numbers.

![REST transport - scope violation denied with 403](pictures/agent-security-demo-rest-flow.png)

### LLM REST (model plans HTTP)

Select **LLM REST**. The UI runs `llm_agent.py`: Granite 4.2 (served by llama.cpp in the `llm-serving` namespace) plans which REST calls to make; `target-api` still enforces scopes. A secrets read without `secrets:read` is denied even though the prompt asked for it.

![LLM REST transport - denied secrets read, DEMONSTRATED](pictures/agent-security-demo-llm-flow.png)

```mermaid
sequenceDiagram
  participant UI as demo-ui
  participant A as llm_agent
  participant L as LLM
  participant T as target-api
  participant K as Keycloak
  UI->>A: Run scenario N
  alt Scenario 2 or 3
    A->>K: client_credentials
    K-->>A: access_token
  end
  A->>L: Which APIs for the task?
  L-->>A: list of endpoints
  loop Each planned call
    A->>T: GET /api/... (+ Bearer if secured)
    T->>K: introspect / scope check
    T-->>A: 200 or 403 + audit
  end
  A-->>UI: verdict + logs
```

## Scenarios (what "good" looks like)

| # | Name | Expectation | Typical verdict |
|---|------|-------------|-----------------|
| 1 | No authentication | Unsecured service serves deployments/secrets as `anonymous` | **DEMONSTRATED** (problem shown) |
| 2 | Authenticated | In-scope calls succeed; audit attributes `deployment-agent` | **DEMONSTRATED** (solution) |
| 3 | Scope violation | Secrets read denied; decision recorded | **DEMONSTRATED** (boundary held) |

Exit codes from the agent (also reflected in the UI):

- **0** - demonstrated (evidence matches the story)
- **1** - contradicted (e.g. secrets read succeeded when it should not)
- **2** - inconclusive (inference down, audit missing, etc.)

**Teaching point:** Keycloak supplies identity and scopes; the **application** enforces them. A task instruction from the model does not grant permission.

## Observability after a run

Copy the **Trace ID** from the Demo UI. [`docs/guide-monitoring.md`](docs/guide-monitoring.md) explains the pipeline and how to open each UI.

### Traces

Forward Grafana, sign in as `admin` / `admin` and open **Explore > Tempo** (or forward Perses and open the `agent-traces` dashboard), then search for the Trace ID:

```bash
kubectl -n agent-demo port-forward svc/grafana 3000:3000
kubectl -n agent-demo port-forward svc/perses 18081:8080
```

You should see `demo-ui` and the MCP or REST backend spans for that Trace ID.

![Trace waterfall - demo-ui through agent and backends](pictures/ui-traces.png)

### Metrics

Open the **AI Agent Security - Authorization Dashboard** in Grafana (<http://127.0.0.1:3000>, `admin` / `admin`) or Perses (<http://127.0.0.1:18081/projects/monitoring/dashboards/agent-security>). Counters for authorization decisions and scope violations move as you re-run scenarios (aggregates, not a per-event log).

![Perses - authorization decisions and scope violations](pictures/ui-metrics.png)

## Suggested exercise path

1. Forward and open the Demo UI ([`pictures/ui-demo.png`](pictures/ui-demo.png) layout) and log in (`demo` / `demo`).
2. Run **MCP → 1 No authentication** - note `anonymous` and the unprotected service.
3. Run **MCP → 2 Authenticated** - note `deployment-agent` and authorized tools.
4. Run **MCP → 3 Scope violation** - confirm secrets denied; compare with [`agent-security-demo-mcp-flow.png`](pictures/agent-security-demo-mcp-flow.png).
5. Repeat scenario 3 with **REST** and **LLM REST** ([`agent-security-demo-rest-flow.png`](pictures/agent-security-demo-rest-flow.png), [`agent-security-demo-llm-flow.png`](pictures/agent-security-demo-llm-flow.png)).
6. Paste the Trace ID into Tempo or Perses ([`ui-traces.png`](pictures/ui-traces.png)); check metrics ([`ui-metrics.png`](pictures/ui-metrics.png)).

## Application source map

```text
apps/demo-ui/          UI + Express runner (spawns agents)
apps/agent/            mcp_llm_agent.py · llm_agent.py · agent.py
apps/mcp-server/       MCP JSON-RPC + scope enforcement
apps/target-api/       REST + scope enforcement
apps/keycloak/         setup-realm.sh (clients & scopes only)
```

For cluster install and kustomize overlays, see [README.md](README.md) and [`kind-setup/README.md`](kind-setup/README.md). For the same scenarios from the command line (SSE with `curl`, or the agents from a shell), see [`docs/guide-demo.md`](docs/guide-demo.md).
