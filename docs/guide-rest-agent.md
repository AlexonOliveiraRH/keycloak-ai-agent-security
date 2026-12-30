# Guide: REST Agent Simulator

Step-by-step guide for running the scripted REST agent (`apps/agent/agent.py`) through all three demo scenarios. This agent follows a deterministic script: it calls the Target API endpoints directly over HTTP and demonstrates the security gap, the solution, and scope enforcement in sequence.

> **Prerequisites:** the Kind lab is up ([`kind-setup/README.md`](../kind-setup/README.md)). The simplest way to run these scenarios is the Demo UI (**REST** transport, see [demo guide](guide-demo.md)). This guide runs the same agent by hand.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| [`apps/agent/agent.py`](../apps/agent/agent.py) | REST (HTTP) | No | Deterministic agent simulator |
| [`apps/target-api/app.py`](../apps/target-api/app.py) | REST (HTTP) | No | Target API, deployed twice: `target-api-unsecured` and `target-api-secured` (namespace `agent-demo`) |

The REST agent is the simplest entry point. It makes hardcoded API calls to show exactly what happens with and without identity controls. No LLM, no MCP - just HTTP requests against the Target API.

## Setup

Define the helpers from [Run the agents from a shell](guide-demo.md#run-the-agents-from-a-shell) (`run_agent`, `TARGET_UNSECURED`, `TARGET_SECURED`, `KEYCLOAK_URL`, `CLIENT`). The agent runs inside the cluster so that its Keycloak token is valid for the secured API.

To call the APIs yourself with `curl`, forward the secured one to a free port (not 8080 or 9090, which `kind-config.yaml` maps to the node) and keep the PID so you can stop exactly that process later:

```bash
kubectl -n agent-demo port-forward svc/target-api-secured 19091:9090 &
TARGET_PF=$!
sleep 2
curl -s -w "\nHTTP %{http_code}\n" http://127.0.0.1:19091/api/deployments
```

Expected: `HTTP 401` with `{"error":"Missing or invalid Authorization header"}`.

## Scenario 1: Agent WITHOUT Authentication (The Problem)

```bash
run_agent agent.py --target "$TARGET_UNSECURED" --scenario no-auth
```

**What happens:** The agent accesses the unsecured Target API and reads all deployments, reads the (fictional) secret metadata, creates a simulated `crypto-miner` deployment with 100 replicas, and deletes it again. Every action succeeds. The audit trail attributes every entry to `anonymous`: there is no verified identity.

### Expected output (abridged)

```text
 SCENARIO 1: Agent WITHOUT Authentication (The Problem)

[AGENT] I am an AI agent. I have NO identity. Watch what I can do...
[AGENT] Listing all deployments...
  -> Status 200: {"deployments": [...]}
[AGENT] Reading fictional secret metadata...
  -> Status 200: {"secrets": [...]}
[AGENT] Adding a simulated deployment without a token...
  -> Status 201: {"created": {"name": "crypto-miner", "replicas": 100, ...}}
[AGENT] Deleting the simulated deployment (id=5) without a token...
  -> Status 200: {"deleted": {...}}
[AGENT] Checking audit trail...
  -> Status 200: {"audit_log": [{"action": "GET /api/deployments", "client_id": "anonymous", "decision": "AUTHORIZED", ...}, ...]}

PROBLEM: The API served deployments and fictional secret metadata
without a token. No verified client identity accompanied these reads.

Run verdict: DEMONSTRATED
```

### Key takeaways

- The agent read secret metadata, created a suspicious deployment, and deleted one, all without identification
- The audit trail is not actionable: every entry shows `anonymous`
- Nothing in the API stops this; it is what an unprotected endpoint looks like

> **Where are these logs in Kubernetes?** The applications log identity and decision themselves:
>
> ```bash
> kubectl -n agent-demo logs deploy/target-api-unsecured -c target-api --tail=5
> # [TARGET-API] GET /api/deployments | client=anonymous | AUTHORIZED | (deployments:read deployments:write secrets:read secrets:write)
>
> kubectl -n agent-demo logs deploy/target-api-secured -c target-api --tail=5
> # [TARGET-API] GET /api/deployments | client=deployment-agent | AUTHORIZED | (deployments:write deployments:read audit:read)
> # [TARGET-API] GET /api/secrets | client=deployment-agent | DENIED | (secrets:read required)
> ```
>
> This logging is application-level. Kubernetes audit logs only capture calls to the Kubernetes API server; agent-to-API HTTP calls cross beyond that boundary. See [Understanding the Audit Trail](../README.md#understanding-the-audit-trail-application-level-vs-kubernetes-logs).

## Scenario 2: Agent WITH Keycloak Authentication (The Solution)

```bash
run_agent agent.py --target "$TARGET_SECURED" --scenario with-auth \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** The agent authenticates with Keycloak through the OAuth2 client credentials flow, receives an access token, and includes it in every request. The secured Target API validates the token through Keycloak's introspection endpoint. The audit trail now shows the agent's `client_id` and granted scopes for every action.

### Expected output (abridged)

```text
 SCENARIO 2: Agent WITH Keycloak Authentication (The Solution)

[AGENT] I am 'deployment-agent'. Authenticating with Keycloak via OAuth2 client credentials...
  -> Token obtained. I now have a verifiable identity.
[AGENT] Listing deployments (within my authorized scope)...
  -> Status 200: {"deployments": [...]}
[AGENT] Checking the audit trail for this deployment read...
  -> 1 new audit entries

SOLUTION: The agent has a verifiable identity via Keycloak.
This call was recorded as: GET /api/deployments by
client_id=deployment-agent, decision=AUTHORIZED,
scopes=deployments:write deployments:read audit:read.

Run verdict: DEMONSTRATED
```

### Key takeaways

- The agent has a verifiable identity (`client_id`) issued by Keycloak
- Every action is logged with the agent's identity and granted scopes
- The audit trail is actionable: a security team can trace each action to a specific client with specific permissions

## Scenario 3: Agent Tries to Access Out-of-Scope Resource (Blocked)

```bash
run_agent agent.py --target "$TARGET_SECURED" --scenario scope-violation \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** `deployment-agent` authenticates and can list deployments (`deployments:read`). When it reads secrets, the Target API returns `403 Forbidden` because `secrets:read` is not among its granted scopes. The denial is recorded.

### Expected output (abridged)

```text
 SCENARIO 3: Agent Tries to Access Out-of-Scope Resource (Blocked)

[AGENT] Listing deployments (authorized)...
  -> Status 200: Access granted
[AGENT] Attempting to read SECRETS (NOT in my scope!)...
  !! Status 403: ACCESS DENIED - Insufficient scope: secrets:read required. This attempt has been logged.
[AGENT] Checking audit trail for the violation...
  !! SECURITY ALERT: 1 unauthorized attempt(s) recorded by this run:
    Agent: <token-sub-uuid> | Action: GET /api/secrets | Missing scope: secrets:read

RESULT: The agent was authenticated but BLOCKED from accessing secrets.

Run verdict: DEMONSTRATED
  demonstrated: secrets read refused with 403
  demonstrated: the refusal of GET /api/secrets was recorded for deployment-agent
```

### Key takeaways

- Authentication alone is not enough: scope-based authorization enforces least privilege
- `deployment-agent` holds `deployments:read`, `deployments:write` and `audit:read`, not `secrets:read`
- The attempt results in a recorded `403 Forbidden` that you can alert on (see the `agent_scope_violations_total` counter in the [monitoring guide](guide-monitoring.md))

If the agent prints `Token is not active` and an `INCONCLUSIVE` verdict, it was run from the host instead of in-cluster; see [troubleshooting](guide-troubleshooting.md#token-issuance-works-but-introspection-fails).

## Running All Three Scenarios

```bash
run_agent agent.py --target "$TARGET_UNSECURED" --scenario no-auth
run_agent agent.py --target "$TARGET_SECURED" --scenario with-auth \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
run_agent agent.py --target "$TARGET_SECURED" --scenario scope-violation \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

`--scenario all` runs the three in order. The audit trail accumulates in memory across runs. To start fresh, restart the Target API deployments (the agent only judges entries recorded by its own run, so this is optional):

```bash
kubectl -n agent-demo rollout restart deploy/target-api-secured deploy/target-api-unsecured
```

A restart drops the port-forward from Setup (stop it and start it again) and starts new metric series under a new `service_instance_id`, so do not do it between a run and its [metrics check](guide-validation-metrics.md).

## Production Considerations

This agent is a scripted simulator that makes hardcoded API calls. It demonstrates the security concepts without involving an LLM. Key differences from a production scenario:

- **Static scenarios** - The agent follows a deterministic script. In production, agent behavior would be driven by an LLM or orchestration framework making dynamic decisions.
- **Secrets in CLI arguments** - Client secrets are passed as `--client-secret` flags for simplicity. In production, use Kubernetes Secrets (with encryption at rest), workload identity federation, or a secrets manager.
- **No token refresh** - The agent obtains a token once and uses it for the entire scenario. In production, agents must handle token expiration and refresh, especially for long-running tasks.
- **No TLS** - All communication is plaintext HTTP. In production, Bearer tokens must be transmitted over TLS to prevent interception.

For a complete list of design decisions and how they differ from production practice, see [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations).

## Cleanup

Stop the port-forward started in Setup:

```bash
kill "$TARGET_PF"
```

To remove the whole lab, see [`kind-setup/README.md`](../kind-setup/README.md#cleanup).
