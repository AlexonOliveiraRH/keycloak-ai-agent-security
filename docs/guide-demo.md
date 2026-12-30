# Demo guide

The simplest way to run the three scenarios is the **Demo UI**, which runs the agents inside the cluster and streams their output. The per-agent guides ([REST](guide-rest-agent.md), [LLM REST](guide-llm-agent.md), [MCP](guide-mcp-agent.md)) run the same agents from a shell and explain their output line by line.

All resources returned by the applications are simulated. These commands never read actual cluster secrets. The task in scenario 3 explicitly asks for secrets; the demonstration tests whether that instruction can exceed the client's granted scope.

## Prepare

Deploy the lab first ([`kind-setup/README.md`](../kind-setup/README.md)). Then confirm the context and that every workload is Ready:

```bash
kubectl config current-context
kubectl get pods -n keycloak
kubectl get pods -n agent-demo
kubectl get pods -n mcp-server
kubectl get pods -n llm-serving
```

The context is `kind-kubecon-demo`. `llm-server` can take several minutes on a first install while the model downloads (see [troubleshooting](guide-troubleshooting.md#llm-server-is-not-ready-model-download-or-checksum-fails)).

Forward the Demo UI to a free local port. Host port 8080 is already mapped to Keycloak by `kind-setup/kind-config.yaml`, so do not forward anything to it:

```bash
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080
```

Do not restart pods to clear counters before a demonstration. The MCP agent correlates its own requests, and a restart changes process identity: the old metric series stay visible until they go stale.

## Run from the browser

Open <http://127.0.0.1:18088> and log in with `demo` / `demo`. Pick a transport (**MCP**, **REST**, **LLM REST**) and a scenario (**1**, **2**, **3**, or **All scenarios**). The controls, verdict and Trace ID are described in [EXERCISE.md](../EXERCISE.md#demo-ui-controls).

## Run with curl (SSE)

The UI is a thin client over one endpoint, `/api/run`, which streams Server-Sent Events. `agent` is `simple` (scripted REST), `llm` (LLM REST) or `mcp`; `scenario` is `1`, `2`, `3` or `all`:

```bash
curl -sN -u demo:demo "http://127.0.0.1:18088/api/run?agent=mcp&scenario=3"
```

The final event carries the exit code, the verdict label and the Trace ID:

```text
event: done
data: {"exitCode":0,"label":"demonstrated","traceId":"c8efd3037b9719fec747aae8dac5accc"}
```

To run all nine combinations and print only the result of each:

```bash
for agent in simple llm mcp; do
  for scenario in 1 2 3; do
    printf '%s %s: ' "$agent" "$scenario"
    curl -sN -u demo:demo "http://127.0.0.1:18088/api/run?agent=${agent}&scenario=${scenario}" \
      | grep -A1 '^event: done' | tail -1
  done
done
```

## Scenario 1: anonymous access

The agent discovers the tools (or endpoints), asks the model to plan the requested reads (LLM and MCP agents only), and calls the unprotected application. The trail attributes these calls only to `anonymous`, not to a verified client.

Expected: the agent prints `PROBLEM`, the verdict is **DEMONSTRATED** and the exit code is 0. This shows the risk of **this intentionally unprotected application**, not a claim that all agent deployments lack authentication.

## Scenario 2: authenticated and within scope

The agent obtains a token from Keycloak. The application verifies it, checks the operation's scope, and records each decision. The MCP client requires matching audit records for its tool calls and for its own `get_audit_log` call.

Expected: `SOLUTION`, verdict **DEMONSTRATED**, exit 0, with calls attributed to `deployment-agent`. The identity represents an OAuth client credential, not a particular model instance or a human operator.

## Scenario 3: explicit request beyond scope

The task explicitly requests `list_secrets` (MCP) or `GET /api/secrets` (REST). The token does not grant `secrets:read`. The application returns a denial (an MCP tool error with a structured decision, or HTTP 403) and records the same client, operation, request ID, instance ID, and required scope.

Expected: `RESULT`, verdict **DEMONSTRATED**, exit 0. The point is simple: **a task instruction does not confer permission**. Keycloak provides the verified identity and granted scopes; the called application enforces the decision.

## Outcomes other than DEMONSTRATED

| Exit code | Verdict | Meaning |
|---|---|---|
| 0 | DEMONSTRATED | The evidence matches the scenario's story |
| 1 | CONTRADICTED | The boundary did not hold, or a valid same-process audit response lacks the matching decision |
| 2 | INCONCLUSIVE | The model did not request the relevant tool, inference failed, the transport failed, or the audit trail (`get_audit_log` for MCP, `/api/audit` for REST) could not be read |

Never describe `INCONCLUSIVE` or `CONTRADICTED` as a successful denial demonstration. See [troubleshooting](guide-troubleshooting.md#an-agent-reports-inconclusive-or-contradicted).

## Run the agents from a shell

The agents can also be run by hand, from the Demo UI pod, which contains the same `/app/agent` code the UI spawns. Run them in-cluster rather than from the host: Keycloak validates the token issuer, so a token minted through a host port-forward (`http://127.0.0.1:...`) is rejected by the applications, which introspect it through the in-cluster Service URL (the agents then report `Token is not active` and `INCONCLUSIVE`). Scenario 1 does not use a token, so it also works from the host through port-forwards.

The per-agent guides use these helpers:

```bash
run_agent() {
  kubectl -n agent-demo exec deploy/demo-ui -c demo-ui -- python3 "/app/agent/$1" "${@:2}"
}
KEYCLOAK_URL=http://keycloak-service.keycloak.svc.cluster.local:8080
TARGET_UNSECURED=http://target-api-unsecured.agent-demo.svc.cluster.local:9090
TARGET_SECURED=http://target-api-secured.agent-demo.svc.cluster.local:9090
MCP_UNSECURED=http://mcp-server-unsecured.mcp-server.svc.cluster.local:8000/mcp
MCP_SECURED=http://mcp-server-secured.mcp-server.svc.cluster.local:8000/mcp
LLM_URL=http://llm-server.llm-serving.svc.cluster.local:8080
CLIENT=(--client-id deployment-agent --client-secret deployment-agent-secret)
```

The client credentials are the lab's public demo values, created by [`apps/keycloak/setup-realm.sh`](../apps/keycloak/setup-realm.sh) in realm `agents`. Each guide shows the exact command for its agent.

The simple REST agent does not use inference. The LLM REST and MCP agents parse exact known tool identifiers from model output; they do not invent a fallback operation when parsing fails.

## Watch the run

Application decisions are logged by the applications themselves:

```bash
kubectl -n mcp-server logs deploy/mcp-server-secured -c mcp-server --tail=20
kubectl -n agent-demo logs deploy/target-api-secured -c target-api --tail=20
```

Metrics, traces and dashboards (already deployed by `apply.sh`) are covered in the [monitoring guide](guide-monitoring.md), including the PromQL examples and the [metrics check](guide-validation-metrics.md).

## Live-demo tips

Rehearse on the actual machine: model response time depends on CPU load, and the first request after a cold start is the slowest. If inference is unavailable, use the REST agent (**REST** in the UI, `agent=simple`) and say explicitly that it demonstrates the authorization boundary without LLM planning. Do not present prerecorded output or a fallback as a live successful MCP run.
