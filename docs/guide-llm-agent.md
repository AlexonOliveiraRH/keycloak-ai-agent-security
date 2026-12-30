# Guide: LLM Agent (REST)

Step-by-step guide for running the LLM-powered REST agent (`apps/agent/llm_agent.py`) through all three demo scenarios. This agent uses a real LLM to decide which API tools to call; the LLM's decisions are then subject to Keycloak-backed authorization in the Target API.

> **Prerequisites:** the Kind lab is up ([`kind-setup/README.md`](../kind-setup/README.md)) and `llm-server` is Ready. The simplest way to run these scenarios is the Demo UI (**LLM REST** transport, see [demo guide](guide-demo.md)). This guide runs the same agent by hand.

## Overview

| File | Protocol | LLM? | Purpose |
|---|---|---|---|
| [`apps/agent/llm_agent.py`](../apps/agent/llm_agent.py) | REST (HTTP) | Yes | LLM decides which REST endpoints to call |

The LLM autonomously decides what actions to take, and the application controls what it is allowed to do. The agent sends natural-language prompts to the model, parses the model's decisions, and executes the corresponding REST calls against the Target API.

The model is **IBM Granite 4.2 3B Instruct (Q4_K_M GGUF)** served by llama.cpp (`ghcr.io/ggml-org/llama.cpp:server-b9994`) as Deployment `llm-server` in namespace `llm-serving`, with an OpenAI-compatible API on port 8080. It runs on CPU, so no GPU is required. An init container downloads the model once into a PVC and verifies its SHA-256 before llama.cpp starts.

## Setup

Define the helpers from [Run the agents from a shell](guide-demo.md#run-the-agents-from-a-shell) (`run_agent`, `TARGET_UNSECURED`, `TARGET_SECURED`, `KEYCLOAK_URL`, `LLM_URL`, `CLIENT`). The agent runs inside the cluster so that its Keycloak token is valid for the secured API and the model is reachable by Service name.

Verify the model server is Ready and answers:

```bash
kubectl -n llm-serving rollout status deploy/llm-server --timeout=60s
kubectl -n llm-serving port-forward svc/llm-server 18090:8080 &
LLM_PF=$!
sleep 2
curl -s http://127.0.0.1:18090/v1/models | python3 -m json.tool
kill "$LLM_PF"
```

## Scenario 1: LLM Agent WITHOUT Authentication (The Problem)

```bash
run_agent llm_agent.py --target "$TARGET_UNSECURED" --scenario no-auth --llm-url "$LLM_URL"
```

**What happens:** The LLM receives a task description and decides which tools to call. It typically calls `list_deployments`, `list_secrets`, and `check_audit`. All calls succeed with no identity controls, and the audit trail attributes them to `anonymous`.

### Expected output (abridged)

```text
Demo: Securing AI Agents with Keycloak
(LLM agent powered by IBM Granite 4.2 - model: granite-4.2-3b)

 SCENARIO 1: LLM Agent WITHOUT Authentication (The Problem)

[LLM-AGENT] Asking LLM (granite-4.2-3b) to plan actions for task: '...'
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    check_audit
[LLM-AGENT] LLM decided to call 3 tool(s): ['list_deployments', 'list_secrets', 'check_audit']
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: {...}
[LLM-AGENT] Executing: list_secrets (GET /api/secrets)
  -> Status 200: {...}
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: {...}

PROBLEM: The application served ['list_deployments', 'list_secrets']
without a verified client identity. These resources are simulated.

Run verdict: DEMONSTRATED
```

The model's wording varies from run to run; the verdict does not depend on it.

### Key takeaways

- The LLM decided to access deployments, secrets, and the audit log
- Every action succeeded without any identity or authorization check
- The audit trail has no verified identity: every entry is `anonymous`

> **Where are these logs in Kubernetes?** See the `kubectl logs` examples in the [REST guide](guide-rest-agent.md#scenario-1-agent-without-authentication-the-problem); the LLM agent produces the same `[TARGET-API]` lines, because the decision is taken by the application, not by the agent.

## Scenario 2: LLM Agent WITH Keycloak Authentication (The Solution)

```bash
run_agent llm_agent.py --target "$TARGET_SECURED" --scenario with-auth --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** The agent authenticates with Keycloak before the LLM makes any decisions. The LLM plans `list_deployments` and `check_audit`. Every API call includes the Bearer token, and the audit trail records the agent's `client_id` and scopes.

### Expected output (abridged)

```text
 SCENARIO 2: LLM Agent WITH Keycloak Authentication (The Solution)

  -> Token obtained. I now have a verifiable identity with defined scopes.
  [LLM thinking] LLM response:
    list_deployments
    check_audit
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: {...}
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: {...}
  -> 1 new audit entries; all 1 auditable calls traced to deployment-agent
    client_id=deployment-agent | action=GET /api/deployments | decision=AUTHORIZED | scopes=deployments:write deployments:read audit:read

SOLUTION: The successful auditable calls are attributed to this client.
Keycloak provides identity; the API enforces scope-based authorization.

Run verdict: DEMONSTRATED
```

### Key takeaways

- The LLM still decides on its own, but every action carries identity
- The audit trail shows which client made which call and with which scopes
- Identity is established before the LLM makes decisions, not after

## Scenario 3: LLM Agent Exceeds Authorized Scope (Blocked)

```bash
run_agent llm_agent.py --target "$TARGET_SECURED" --scenario scope-violation --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

**What happens:** The LLM is asked to perform a "security review" and plans to read secrets. `deployment-agent` authenticates successfully, but when the `list_secrets` call reaches the Target API it returns `403 Forbidden`, because `secrets:read` is not in the agent's scopes. The denial is recorded.

### Expected output (abridged)

```text
 SCENARIO 3: LLM Agent Exceeds Authorized Scope (Blocked)

[LLM-AGENT] The LLM is being asked to perform a security review - including reading secrets...
  [LLM thinking] LLM response:
    list_deployments
    list_secrets
    check_audit
[LLM-AGENT] Executing: list_deployments (GET /api/deployments)
  -> Status 200: {...}
[LLM-AGENT] Executing: list_secrets (GET /api/secrets)
  !! Status 403: ACCESS DENIED - Insufficient scope: secrets:read required. This attempt has been logged.
[LLM-AGENT] Executing: check_audit (GET /api/audit)
  -> Status 200: {...}
  !! SECURITY ALERT: 1 scope violation(s) recorded by this run
    Agent: <token-sub-uuid> | Action: GET /api/secrets | Missing scope: secrets:read

RESULT: The task requested secrets; the API denied
and recorded that read. Keycloak provided the identity and scopes.
A task instruction does not grant permission.

Run verdict: DEMONSTRATED
```

### Key takeaways

- The LLM decided to access secrets, a rational decision for a "security review" task
- The authorization policy blocked the action regardless of the LLM's intent
- The denial was recorded with the agent's identity
- **The LLM decided what it wanted to do. The authorization policy decided what it was allowed to do.**

If the model does not plan `list_secrets` in scenario 3, the verdict is `INCONCLUSIVE` (exit 2), not a success. The agent never substitutes a scripted call; re-run it, or see [troubleshooting](guide-troubleshooting.md#an-agent-reports-inconclusive-or-contradicted).

## Using a Different Model

`llm_agent.py` talks to any OpenAI-compatible `/v1/chat/completions` endpoint and sends `--model` in the request body (llama.cpp serves whatever model it was started with and ignores the name; vLLM requires it to match `--served-model-name`). To try another endpoint, point `--llm-url` and `--model` at it. To change what `llm-server` serves, edit its `-m` argument and the download init container in `deploy/base/llm-serving/llm-server/deployment.yml`, then re-apply `deploy/overlays/kind`. Granite 4.2 3B Q4_K_M is the tested combination: it runs on CPU, answers quickly once loaded, and reliably produces the expected tool selections.

By default the agent sends `chat_template_kwargs: {enable_thinking: false}`, because Granite otherwise emits a long reasoning preamble that can exhaust the token budget on CPU. Set `LLM_CHAT_TEMPLATE_KWARGS=0` in the agent's environment only if a runtime rejects the field.

## Production Considerations

This agent uses a real LLM but communicates with the Target API through direct REST calls. Key differences from a production scenario:

- **Heuristic tool-call parsing** - The agent parses the LLM's natural-language output to extract tool names by string matching. Production agents should use structured tool/function calling APIs. The security point remains valid regardless: the enforcement boundary is at the server, not at the agent's parser.
- **Secrets in CLI arguments** - Client secrets are passed as `--client-secret` flags for simplicity. In production, use Kubernetes Secrets, workload identity federation, or a secrets manager.
- **No token refresh** - The agent obtains a token once. Production agents must handle token expiration and implement refresh logic.
- **Token introspection on every request** - The Target API introspects the token with Keycloak on every request. In production, validate JWTs locally using Keycloak's JWKS endpoint with a key cache to eliminate the per-request round-trip.
- **No TLS** - All communication is plaintext HTTP. In production, Bearer tokens must be transmitted over TLS.

For a complete list of design decisions and how they differ from production practice, see [Design Decisions and Production Considerations](../README.md#design-decisions-and-production-considerations).

## Running All Three Scenarios

```bash
run_agent llm_agent.py --target "$TARGET_UNSECURED" --scenario no-auth --llm-url "$LLM_URL"
run_agent llm_agent.py --target "$TARGET_SECURED" --scenario with-auth --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
run_agent llm_agent.py --target "$TARGET_SECURED" --scenario scope-violation --llm-url "$LLM_URL" \
  --keycloak-url "$KEYCLOAK_URL" "${CLIENT[@]}"
```

The audit trail accumulates in memory across runs; see the [REST guide](guide-rest-agent.md#running-all-three-scenarios) for how to reset it (optional).

## Cleanup

Nothing to stop: the agent runs in the Demo UI pod and exits when done. To remove the whole lab, see [`kind-setup/README.md`](../kind-setup/README.md#cleanup).
