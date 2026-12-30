# Troubleshooting

Use the exact failing stage and its output. Keep tokens, secrets, and kubeconfig files out of tickets, screenshots, and repository files. Do not overwrite or relabel a resource merely because `scripts/apply-workloads.sh` reports a foreign-object collision.

## Deployment or cleanup refuses an existing resource

Inspect only the named resource and its ownership:

```bash
oc get deployment target-api-secured -n agent-demo -o jsonpath='{.metadata.labels}{"\n"}'
oc get namespace agent-demo -o jsonpath='{.metadata.labels}{"\n"}'
```

If it belongs to another workload, preserve it. Use an appropriate dedicated cluster or deliberately retarget the complete configuration. An ownership label is not permission to adopt an unrelated object.

If cleanup cannot enumerate namespace contents, fix API access or discovery and rerun cleanup. Unknown contents must not be treated as empty.

## Pod is Pending or not Ready

```bash
oc get pods -n agent-demo
oc get pods -n llm-serving
oc get events -n llm-serving --sort-by=.lastTimestamp
oc describe deployment llm-server -n llm-serving
oc get pvc llm-models -n llm-serving
```

Check requests, available scheduling capacity, taints, quotas, PVC binding, and image pull access. Do not force-delete a pod to detach storage. Resolve storage attachment through the supported storage workflow and allow the owning controller to converge.

## Model download or checksum fails

```bash
oc logs deployment/llm-server -n llm-serving -c download-model
```

A 401, 403, 404, or rate-limit response requires checking repository access, license terms, URL, and token permissions. If authentication is required, supply `HF_TOKEN` privately, create/update Secret `hf-token` in `llm-serving` (key `token`), and re-apply `manifests/04-llm-server.yaml`.

A missing or mismatched expected checksum must stop initialization. Do not skip validation to make the pod Ready. The download is verified before the temporary file becomes the model file. A checksum fetched from the same hosting service checks consistency, not independent publisher provenance.

## MCP initialization fails

```bash
python3 scripts/verify-mcp.py --no-verify
oc logs deployment/mcp-server-secured -n mcp-server --tail=80
```

- HTTP 401: missing/inactive token or wrong MCP audience. Re-run `bash apps/keycloak/setup-realm.sh` and confirm audience mappers (`target-api`, `target-api-mcp`) on the agent clients.
- HTTP 503 from the application's authentication path: introspection is unavailable; this is not a scope denial.
- HTTP 403 before tool dispatch: inspect the Origin header and configured allowlist.
- HTTP 400/413: unsupported version header, malformed protocol input, or oversized request. During `initialize`, propose a nonempty string version and inspect the server's `result.protocolVersion`; it offers `2025-06-18` even if you requested another version. If your client supports it, send `notifications/initialized` and use `MCP-Protocol-Version: 2025-06-18` on subsequent requests. Without that header, the stateless server assumes `2025-03-26`, which this example does not implement, and returns 400.
- Missing expected tools: confirm the URL is the `mcp-server` Route `/mcp` (for example `https://mcp-server-secured-mcp-server.<domain>/mcp`), not the REST target-api or a Kubernetes management server.

Supported tools are `list_deployments`, `create_deployment`, `delete_deployment`, `list_secrets`, and `get_audit_log`. `tools/list` exposes names; it does not grant execution permission.

## Token issuance works, but introspection fails

Keycloak event `INTROSPECT_TOKEN_ERROR` / `Access token JWT check failed` /
`invalid_token` almost always means the token `iss` does not match the
hostname Keycloak reconstructs during introspection.

For the **in-cluster-only** layout (kind and OpenShift merge path):

- Mint and introspect with the same URL:
  `http://keycloak-service.keycloak.svc.cluster.local:8080`
- Do **not** set `KEYCLOAK_FRONTEND_HOSTNAME` on target-api / mcp-server.
  That env injects `X-Forwarded-Host` / `X-Forwarded-Proto` and will break
  JWT checks if it still points at an OpenShift Route hostname
  (`keycloak-keycloak.apps...`) while tokens were issued for the Service
  (or `localhost`).

```bash
# kind example — FRONTEND must be empty:
kubectl -n agent-demo set env deploy/target-api-secured KEYCLOAK_FRONTEND_HOSTNAME-
kubectl -n mcp-server set env deploy/mcp-server-secured KEYCLOAK_FRONTEND_HOSTNAME-
```

Only set `KEYCLOAK_FRONTEND_HOSTNAME` when tokens are minted via a *different*
external hostname than `KEYCLOAK_URL` (legacy Route-based clients). Then the
forwarded host must equal the token `iss` host exactly.

Re-apply corrected app manifests with `oc apply` (after placeholder substitution where needed). Re-run `bash apps/keycloak/setup-realm.sh` for realm/client fixes (re-runnable; 409 means already present). In production, constrain trusted proxies and validate TLS; never trust arbitrary incoming forwarded headers.

### Realm import stuck or HasErrors

```bash
bash apps/keycloak/setup-realm.sh
curl -sk "https://keycloak-keycloak.${CLUSTER_DOMAIN}/realms/agents" | python3 -m json.tool
oc logs -n keycloak -l job-name --tail=80
```

Confirm the Keycloak pod is Ready and Secret `keycloak-initial-admin` exists before running `apps/keycloak/setup-realm.sh`. The script is re-runnable (HTTP 409 = already exists).

## Agent reports INCONCLUSIVE or CONTRADICTED

`INCONCLUSIVE` means the evidence is insufficient: inference failed, no relevant tool was selected, transport failed, the audit trail could not be read, or the process changed. Inspect the preceding result rather than assuming authorization worked.

`CONTRADICTED` means the observations violate the scenario's expected contract, such as an out-of-scope read succeeding or a valid same-process trail lacking the current decision. Preserve the output, reproduce sequentially, and inspect token scopes and application behavior.

The prompt in scenario 3 requests secrets explicitly. Do not replace an absent model tool selection with a scripted success statement.

Agents call `POST {LLM_URL}/v1/chat/completions` with an explicit `model` (default `granite-4.2-3b`, matching vLLM `--served-model-name`). They consume only `message.content` and treat a truncated (`finish_reason: length`) or empty answer as an inference failure, not an authorization decision.

**HTTP 503 from the LLM Route after switching to vLLM:** OpenShift returns “Application is not available” when the Route’s `spec.port.targetPort` does not match the Service port. Keep Service port name `http` (cluster port 8080 → pod listen port, often `8000` for vLLM) and set the Route to `targetPort: http` (the name, not `8080`). Empty Endpoints while the pod is still loading the model also produce 503 — wait until the pod is Ready.

**HTTP 504 Gateway Time-out on chat completions:** the edge Route’s default HAProxy timeout is 30s; vLLM on CPU often needs longer. Annotate the LLM Route with `haproxy.router.openshift.io/timeout: 120s`, or point in-cluster clients (demo-ui) at `http://llm-server.llm-serving.svc.cluster.local:8080` instead of the public Route.

**Demo UI shows `network error` after “Asking LLM…”:** that string is the browser’s failed `fetch` of the SSE `/api/run` stream, not a Python urllib message. The demo-ui Route defaults to a 30s HAProxy timeout; while the agent blocks on Granite/vLLM there is no SSE traffic, so the router closes the connection. Annotate `demo-ui` with `haproxy.router.openshift.io/timeout: 300s`. Also keep `chat_template_kwargs: {enable_thinking: false}` (agent default; set `LLM_CHAT_TEMPLATE_KWARGS=0` only if a runtime rejects it) — without it Granite emits a long thinking preamble, often hits `finish_reason: length`, and can take minutes on CPU.

## Metrics absent or unexpectedly doubled

```bash
oc get svc -n agent-demo -l app.kubernetes.io/name=otel-collector-collector
oc get servicemonitor otel-collector-monitor -n agent-demo -o yaml
oc logs deployment/target-api-secured -n agent-demo --tail=80
oc logs deployment/mcp-server-secured -n mcp-server --tail=80
oc logs deployment/otel-collector-collector -n agent-demo --tail=80
python3 scripts/verify_metrics.py --transport all
```

The application exports to port 4318. Prometheus scrapes the base Service's named `prometheus` port on 8889, not the Collector's internal telemetry port on 8888. Selecting both the base and headless Service can duplicate samples.

If the Collector logs `duplicate label names in constant and variable labels for metric "agent_auth_requests_total"`, the Prometheus exporter is seeing the same label from both the resource and the spanmetrics datapoint (typical for `service_name` / `service_instance_id` on RH OTel 0.158). Re-apply `manifests/06-monitoring.yaml` so `transform/dedupe-prom-labels` runs before the exporter, then restart the Collector pods if the CR did not roll them.

Check `transport`, `client_id`, action, namespace, and `service_instance_id` before comparing counts. Old process series can remain visible during staleness windows. Do not clear Prometheus or restart the application as a baseline procedure.

## Perses dashboard missing

```bash
oc get uiplugin monitoring -o yaml
oc get persesglobaldatasource thanos-querier-global-datasource -o yaml
oc get persesdashboard agent-security -n agent-demo -o yaml
```

Use **Observe > Dashboards (Perses)** and project **agent-demo**. The UIPlugin must be type `Monitoring` with `monitoring.perses.enabled: true`. Dashboard fields belong under `spec.config`. Check availability conditions, user permissions, datasource resolution, and the COO documentation for your version.

The lab preserves existing shared objects. If an administrator-managed plugin or datasource is incompatible, coordinate its configuration with the owner. Do not install an upstream standalone Perses server as a substitute for the console integration.

## Dashboard line is flat or an alert is inactive

A cumulative counter stays flat without matching traffic. Run the relevant scenario and allow for export, scrape, and refresh delays. An `increase(...[5m])` alert additionally needs a suitable sample window and rule evaluation. See [metrics acceptance](guide-validation-metrics.md) for a mechanical check.
