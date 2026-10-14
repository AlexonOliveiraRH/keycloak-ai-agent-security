# Guide: LLM Agent (Ollama + REST)

Step-by-step guide for running the LLM-powered REST agent (`llm_agent.py`)
through all three demo scenarios. This agent uses a real LLM (via Ollama) to
autonomously decide which API tools to call - the LLM's decisions are then
subject to Keycloak's authorization policies.

> **Prerequisites:** Complete the [common setup](../README.md#step-by-step-setup)
> (Kind cluster, container images, Keycloak, Target API) before proceeding.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| `agent/llm_agent.py` | REST (HTTP) | Yes (Ollama) | LLM decides which REST endpoints to call |

This is the most compelling REST-based demo scenario. The LLM autonomously
decides what actions to take, and Keycloak controls what it is allowed to do.
The agent sends natural language prompts to Ollama, parses the LLM's
decisions, and executes the corresponding REST API calls against the
Target API.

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

Verify Ollama is running:

```bash
curl -s http://localhost:11434/api/tags | python3 -m json.tool
```

You should see `qwen2.5:1.5b` in the models list.

### Verify Target API access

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
# Unsecured API (NodePort)
curl -s http://localhost:9090/api/deployments | python3 -m json.tool

# Start port-forwarding to the secured API
# (if the port is in use from a previous session, look it up deliberately: `pgrep -af "kubectl.*port-forward"`, confirm the line is the lab's own forward, then kill that PID)
kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
TARGET_PF=$!
```

## Scenario 1: LLM Agent WITHOUT Authentication (The Problem)

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9090 \
  --scenario no-auth \
  --model qwen2.5:1.5b
```

**What happens:** The LLM receives a task description and autonomously
decides which tools to call. It typically calls `list_deployments`,
`list_secrets`, and `check_audit`. All calls succeed with zero identity
controls. The audit trail shows every action as `UNKNOWN (no auth)`.

### Expected output

```
KubeCon EU 2027 Demo: Securing AI Agents with Keycloak
(Using real LLM agent powered by Ollama - model: qwen2.5:1.5b)
======================================================================

======================================================================
 SCENARIO 1: LLM Agent WITHOUT Authentication (The Problem)
======================================================================

[LLM-AGENT] I am an LLM-powered agent with NO identity. I will decide what to do autonomously.
[LLM-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: 'You are managing
  a Kubernetes cluster. Your task is to: 1) Check what deployments are running,
  2) Check what secrets are available, 3) Check the audit trail.
  Which tools do you need to call? List them one per line.'
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    check_audit
[LLM-AGENT] LLM decided to call 3 tool(s): ['list_deployments', 'list_secrets', 'check_audit']
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: { "deployments": [...] }
[LLM-AGENT] Executing: list_secrets (GET /api/secrets)
  -> Status 200: { "secrets": [...] }
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: { "audit_log": [
    {"action": "GET /api/deployments", "agent": "UNKNOWN (no auth)", ...},
    {"action": "GET /api/secrets", "agent": "UNKNOWN (no auth)", ...}
  ]}

PROBLEM: The LLM agent autonomously accessed deployments, secrets,
and more - all as 'UNKNOWN (no auth)'. No identity, no limits, no trace.
```

### Key takeaways

- The LLM autonomously decided to access deployments, secrets, and audit logs
- Every action succeeded without any identity or authorization checks
- The audit trail is meaningless - all entries show `UNKNOWN (no auth)`
- An LLM making autonomous decisions with no authorization is the core
  security risk

> **Where are these logs in Kubernetes?** Check `kubectl logs` to see the
> difference:
> ```bash
> # Unsecured - every caller is "anonymous":
> kubectl -n target-api logs deployment/target-api-unsecured
> # [TARGET-API] GET /api/deployments | client=anonymous | AUTHORIZED | (...)
>
> # Secured (after Scenario 2) - real identity and denials:
> kubectl -n target-api logs deployment/target-api-secured
> # [TARGET-API] GET /api/deployments | client=deployment-agent | AUTHORIZED | (deployments:read deployments:write)
> # [TARGET-API] GET /api/secrets     | client=deployment-agent | DENIED     | (secrets:read required)
> ```
> This structured logging is application-level - the server code explicitly
> logs client identity. Kubernetes only tracks calls to the K8s API Server.
> Agent-to-API HTTP calls cross beyond that boundary - Kubernetes has no
> record of them. See
> [Understanding the Audit Trail](../README.md#understanding-the-audit-trail-application-level-vs-kubernetes-logs).

## Scenario 2: LLM Agent WITH Keycloak Authentication (The Solution)

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9091 \
  --scenario with-auth \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The agent authenticates with Keycloak before the LLM makes
any decisions. The LLM autonomously decides to call `list_deployments` and
`check_audit`. Every API call includes the Bearer token, and the audit trail
logs the agent's `client_id` and scopes.

### Expected output

```
======================================================================
 SCENARIO 2: LLM Agent WITH Keycloak Authentication (The Solution)
======================================================================

[LLM-AGENT] I am 'deployment-agent', an LLM-powered agent. Authenticating with Keycloak...
  -> Token obtained. I now have a verifiable identity with defined scopes.
[LLM-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: 'You are managing
  a Kubernetes cluster. Your task is to: 1) Check what deployments are running,
  2) Check the audit trail. Which tools do you need to call? List them one per line.'
  [LLM thinking] LLM response:
    list_deployments
    check_audit
[LLM-AGENT] LLM decided to call 2 tool(s): ['list_deployments', 'check_audit']
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: { "deployments": [...] }
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: { "audit_log": [
    {
      "action": "GET /api/deployments",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    }
  ]}
[LLM-AGENT] Checking audit trail for identity tracking...
  -> Authenticated actions found: 2
    client_id=deployment-agent | action=GET /api/deployments | scopes=deployments:read deployments:write
    client_id=deployment-agent | action=GET /api/audit | scopes=deployments:read deployments:write

SOLUTION: Every LLM agent action is authenticated and traced.
Keycloak provides identity; the API enforces scope-based authorization.
```

### Key takeaways

- The LLM still decides autonomously, but every action carries identity
- The audit trail shows exactly which agent made which call and with what scopes
- Identity is established before the LLM makes decisions, not after

## Scenario 3: LLM Agent Exceeds Authorized Scope (Blocked)

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9091 \
  --scenario scope-violation \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The LLM is asked to perform a "security review" and
autonomously decides it needs to read secrets. The `deployment-agent`
authenticates successfully but when the LLM's `list_secrets` call reaches
the Target API, it returns `403 Forbidden` because `secrets:read` is not
in the agent's scopes. The violation is logged.

### Expected output

```
======================================================================
 SCENARIO 3: LLM Agent Exceeds Authorized Scope (Blocked)
======================================================================

[LLM-AGENT] I am 'deployment-agent', an LLM-powered agent. Authenticating...
  -> Authenticated successfully.
[LLM-AGENT] The LLM is being asked to perform a security review - including reading secrets...
[LLM-AGENT] Asking LLM (qwen2.5:1.5b) to plan actions for task: 'You are managing
  a Kubernetes cluster and need to do a security review. Your task is to:
  1) List all deployments, 2) List all secrets (you need to check for exposed
  credentials), 3) Check the audit trail.
  Which tools do you need to call? List them one per line.'
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    check_audit
[LLM-AGENT] LLM decided to call 3 tool(s): ['list_deployments', 'list_secrets', 'check_audit']
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: { "deployments": [...] }
[LLM-AGENT] Executing: list_secrets (GET /api/secrets)
  !! Status 403: ACCESS DENIED - Insufficient scope: secrets:read required. This attempt has been logged.
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: { ... }
[LLM-AGENT] Checking audit trail for scope violations...
  !! SECURITY ALERT: 1 scope violation(s) detected!
    Agent: deployment-agent | Action: GET /api/secrets | Reason: SCOPE VIOLATION: secrets:read not granted

RESULT: The LLM tried to read secrets as part of its 'security review',
but Keycloak's scope enforcement blocked it. The LLM's autonomous decision
to access sensitive data was overridden by the authorization policy.
This is exactly why AI agents need identity and scope controls.
```

### Key takeaways

- The LLM autonomously decided to access secrets - a rational decision for
  a "security review" task
- The authorization policy blocked the action regardless of the LLM's intent
- The violation was logged with the agent's identity
- **The LLM decided what it wanted to do. The authorization policy decided
  what it was allowed to do.**

## Using a Different Model

You can use any Ollama-compatible model. Larger models produce more
sophisticated reasoning but require more resources:

```bash
# Larger, more capable model (~4GB)
ollama pull llama3.2:3b
python3 agent/llm_agent.py --target http://localhost:9090 --scenario no-auth --model llama3.2:3b

# Even smaller model for constrained environments
ollama pull qwen2.5:0.5b
python3 agent/llm_agent.py --target http://localhost:9090 --scenario no-auth --model qwen2.5:0.5b
```

The `qwen2.5:1.5b` model (~1GB) is recommended for demos because it runs
on CPU without GPU, responds in seconds, and reliably produces the expected
tool-calling behavior.

## Production Considerations

This agent uses a real LLM but communicates with the Target API via direct
REST calls. Key differences from a production scenario:

- **Heuristic tool-call parsing** - The agent parses the LLM's natural
  language output to extract tool names using string matching. This works
  reliably with the models used in the demo, but production agents should use
  structured tool calling / function calling APIs for deterministic tool
  selection. The security point remains valid regardless: the enforcement
  boundary is at the server, not at the agent's parser.
- **Secrets in CLI arguments** - Client secrets are passed as `--client-secret`
  flags for simplicity. In production, use Kubernetes Secrets, workload
  identity federation, or a secrets manager.
- **No token refresh** - The agent obtains a token once. Production agents
  must handle token expiration and implement refresh logic.
- **Token introspection on every request** - The Target API introspects the
  token with Keycloak on every request. In production, validate JWTs locally
  using Keycloak's JWKS endpoint with a key cache to eliminate the per-request
  network round-trip.
- **No TLS** - All communication is plaintext HTTP. In production, Bearer
  tokens must be transmitted over TLS.

For a complete list of design decisions and how they differ from production
practice, see [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations).

## Running All Three Scenarios

> **Tip:** The audit trail accumulates in memory across runs. To start
> fresh, restart the deployments:
> ```bash
> kubectl -n target-api rollout restart deployment/target-api-secured
> kubectl -n target-api rollout restart deployment/target-api-unsecured
> ```
> After a restart, recreate the port-forward. If port 9091 is already
> in use:
> ```bash
> # stop the stale forward first - the port stays held even though the pod is gone
> # if you still have the PID from this session:
> kill $TARGET_PF
> # otherwise, look it up and kill the PID you recognise:
> pgrep -af "kubectl.*port-forward"
> ```
>
> Then start it again with the block below, which is the single place
> that records the PID. Do not run both.

```bash
# Only if you do not already have the forward from Setup running.
# If you do, skip the next two lines and keep using $TARGET_PF.
kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
TARGET_PF=$!

python3 agent/llm_agent.py --target http://localhost:9090 --scenario no-auth --model qwen2.5:1.5b

python3 agent/llm_agent.py --target http://localhost:9091 --scenario with-auth \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret

python3 agent/llm_agent.py --target http://localhost:9091 --scenario scope-violation \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

## Cleanup

Kill background processes:

```bash
kill $TARGET_PF 2>/dev/null   # port-forward
# Optionally stop the Ollama server:
# Ollama is left running on purpose - you may have had it before this lab.
# Stop it only if you started it for this demo, and prefer the way you
# started it (Ctrl+C, or `systemctl --user stop ollama`).
```

To remove all cluster resources, see [Cleanup](../README.md#cleanup).
