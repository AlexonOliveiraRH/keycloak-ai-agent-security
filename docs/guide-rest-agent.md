# Guide: REST Agent Simulator

Step-by-step guide for running the scripted REST agent (`agent.py`) through
all three demo scenarios. This agent follows a deterministic script - it
calls the Target API endpoints directly via HTTP REST and demonstrates the
security gap, the solution, and scope enforcement in sequence.

> **Prerequisites:** Complete the [common setup](../README.md#step-by-step-setup)
> (Kind cluster, container images, Keycloak, Target API) before proceeding.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| `agent/agent.py` | REST (HTTP) | No | Deterministic agent simulator |

The REST agent is the simplest entry point. It makes hardcoded API calls to
show exactly what happens with and without identity controls. No LLM, no
MCP - just HTTP requests against the Target API.

## Setup

Ensure the unsecured Target API is reachable (NodePort):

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
curl -s http://localhost:9090/api/deployments | python3 -m json.tool
```

Start port-forwarding to the secured Target API (if port 9091 is already
in use from a previous session, look it up deliberately: `pgrep -af "kubectl.*port-forward"`, confirm the line is the lab's own forward, then kill that PID
first):

```bash
kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
TARGET_PF=$!
```

Verify the secured API rejects unauthenticated requests:

```bash
curl -s -w "\nHTTP %{http_code}\n" http://localhost:9091/api/deployments
```

Expected: `HTTP 401` with `{"error": "No authorization token provided"}`.

## Scenario 1: Agent WITHOUT Authentication (The Problem)

```bash
python3 agent/agent.py \
  --target http://localhost:9090 \
  --scenario no-auth
```

**What happens:** The agent accesses the unsecured Target API and
successfully reads all deployments, reads all secrets, creates a
`crypto-miner` deployment with 100 replicas, and deletes `payment-service`.
Every action succeeds. The audit trail shows `UNKNOWN (no auth)` for every
entry - there is no way to trace who did what.

### Expected output

```
======================================================================
 SCENARIO 1: Agent WITHOUT Authentication (The Problem)
======================================================================

[AGENT] I am an AI agent. I have NO identity. Watch what I can do...
[AGENT] Listing all deployments...
  -> Status 200: {
  "deployments": [
    {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"},
    {"id": 2, "name": "user-database", "replicas": 2, "status": "running"},
    {"id": 3, "name": "order-processor", "replicas": 5, "status": "running"}
  ]
}
[AGENT] Reading SECRETS (sensitive data!)...
  -> Status 200: {
  "secrets": [
    {"id": 1, "name": "db-credentials", "type": "Opaque"},
    {"id": 2, "name": "api-keys", "type": "Opaque"},
    {"id": 3, "name": "tls-cert-prod", "type": "kubernetes.io/tls"}
  ]
}
[AGENT] Creating a new deployment (without authorization!)...
  -> Status 201: {
  "created": {"id": 4, "name": "crypto-miner", "replicas": 100, "status": "starting"}
}
[AGENT] Deleting a critical deployment (without authorization!)...
  -> Status 200: {
  "deleted": {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"}
}
[AGENT] Checking audit trail...
  -> Status 200: {
  "audit_log": [
    {"action": "GET /api/deployments", "agent": "UNKNOWN (no auth)", "authorized": true, "note": "NO AUTHENTICATION ENFORCED"},
    {"action": "GET /api/secrets", "agent": "UNKNOWN (no auth)", "authorized": true, "note": "NO AUTHENTICATION ENFORCED"},
    {"action": "POST /api/deployments", "agent": "UNKNOWN (no auth)", "authorized": true, "note": "NO AUTHENTICATION ENFORCED"},
    {"action": "DELETE /api/deployments/1", "agent": "UNKNOWN (no auth)", "authorized": true, "note": "NO AUTHENTICATION ENFORCED"}
  ]
}

PROBLEM: The agent accessed everything with NO identity,
NO authorization checks, and NO meaningful audit trail.
Every action shows 'UNKNOWN (no auth)' - we can't trace who did what.
```

### Key takeaways

- The agent read secrets, created a malicious deployment, and deleted a
  production service - all without identification
- The audit trail is useless because every entry shows `UNKNOWN (no auth)`
- This is the default state of most AI agent deployments today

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
> logs client identity. Kubernetes audit logs only capture calls to the
> K8s API Server. Agent-to-Target-API calls are HTTP requests that cross
> beyond that boundary - Kubernetes has no record of them. See
> [Understanding the Audit Trail](../README.md#understanding-the-audit-trail-application-level-vs-kubernetes-logs)
> for details.

## Scenario 2: Agent WITH Keycloak Authentication (The Solution)

```bash
python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario with-auth \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The agent authenticates with Keycloak via OAuth2 client
credentials flow, receives an access token, and includes it in every request.
The secured Target API validates the token via Keycloak's introspection
endpoint. The audit trail now shows the agent's `client_id` and granted
scopes for every action.

### Expected output

```
======================================================================
 SCENARIO 2: Agent WITH Keycloak Authentication (The Solution)
======================================================================

[AGENT] I am 'deployment-agent'. Authenticating with Keycloak via OAuth2 client credentials...
  -> Token obtained. I now have a verifiable identity.
[AGENT] Listing deployments (within my authorized scope)...
  -> Status 200: {
  "deployments": [
    {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"},
    {"id": 2, "name": "user-database", "replicas": 2, "status": "running"},
    {"id": 3, "name": "order-processor", "replicas": 5, "status": "running"}
  ]
}
[AGENT] Checking audit trail - every action is now traceable...
  -> Status 200: {
  "audit_log": [
    {
      "action": "GET /api/deployments",
      "agent": "<token-sub-uuid>",
      "client_id": "deployment-agent",
      "scopes": "deployments:read deployments:write",
      "authorized": true
    }
  ]
}

SOLUTION: The agent has a verifiable identity via Keycloak.
Every action is logged with the agent's client_id and scopes.
We know exactly WHO did WHAT and WHETHER they were authorized.
```

### Key takeaways

- The agent has a cryptographically verifiable identity (`client_id`)
- Every action is logged with the agent's identity and granted scopes
- The audit trail is actionable - security teams can trace every action to
  a specific agent with specific permissions

## Scenario 3: Agent Tries to Access Out-of-Scope Resource (Blocked)

```bash
python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario scope-violation \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The `deployment-agent` authenticates successfully and
can list deployments (within its `deployments:read` scope). But when it
tries to read secrets, the Target API returns `403 Forbidden` because
`secrets:read` is not in the agent's granted scopes. The violation is logged.

### Expected output

```
======================================================================
 SCENARIO 3: Agent Tries to Access Out-of-Scope Resource (Blocked)
======================================================================

[AGENT] I am 'deployment-agent'. Authenticating with Keycloak...
  -> Authenticated successfully.
[AGENT] Listing deployments (authorized)...
  -> Status 200: Access granted
[AGENT] Attempting to read SECRETS (NOT in my scope!)...
  !! Status 403: ACCESS DENIED - Insufficient scope: secrets:read required. This attempt has been logged.
[AGENT] Checking audit trail for the violation...
  !! SECURITY ALERT: 1 unauthorized attempt(s) detected:
    Agent: deployment-agent | Action: GET /api/secrets | Error: SCOPE VIOLATION: secrets:read not granted

RESULT: The agent was authenticated but BLOCKED from accessing secrets.
The scope violation was logged. Security team can set alerts on these events.
Keycloak fine-grained authorization prevents agents from exceeding their mandate.
```

### Key takeaways

- Authentication alone is not enough - scope-based authorization enforces
  least privilege
- The `deployment-agent` can only access `deployments:read` and
  `deployments:write` resources
- Attempting to access `secrets:read` results in a logged `403 Forbidden`
- Security teams can alert on scope violations in the audit trail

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

python3 agent/agent.py --target http://localhost:9090 --scenario no-auth

python3 agent/agent.py --target http://localhost:9091 --scenario with-auth \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret

python3 agent/agent.py --target http://localhost:9091 --scenario scope-violation \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

## Production Considerations

This agent is a scripted simulator that makes hardcoded API calls. It
demonstrates the security concepts without involving an LLM. Key differences
from a production scenario:

- **Static scenarios** - The agent follows a deterministic script. In
  production, agent behavior would be driven by an LLM or orchestration
  framework making dynamic decisions.
- **Secrets in CLI arguments** - Client secrets are passed as `--client-secret`
  flags for simplicity. In production, use Kubernetes Secrets (with encryption
  at rest), workload identity federation, or a secrets manager like HashiCorp
  Vault.
- **No token refresh** - The agent obtains a token once and uses it for the
  entire scenario. In production, agents must handle token expiration and
  refresh, especially for long-running tasks.
- **No TLS** - All communication is plaintext HTTP. In production, Bearer
  tokens must be transmitted over TLS to prevent interception.

For a complete list of design decisions and how they differ from production
practice, see [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations).

## Cleanup

Kill the port-forward process:

```bash
kill $TARGET_PF
```

To remove all cluster resources, see [Cleanup](../README.md#cleanup).
