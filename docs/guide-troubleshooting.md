# Troubleshooting

Use the exact failing stage and its output. Keep tokens, secrets, and kubeconfig files out of tickets, screenshots, and repository files. All commands assume the context `kind-kubecon-demo` (`kubectl config use-context kind-kubecon-demo`).

## Cluster creation fails with "address already in use"

`kind-setup/kind-config.yaml` maps host ports **8080** (Keycloak NodePort 30080), **9090** (30090) and **8000** (30100) to the node. If another process holds one of them, `kind create cluster` fails. Find the holder and stop it deliberately, or change the `hostPort` values in the config:

```bash
ss -ltnp | grep -E ':(8080|9090|8000)\b'
```

For the same reason, never `kubectl port-forward` to host 8080, 9090 or 8000 after the cluster exists; the lab's own examples use 18088 (Demo UI), 9191 (Prometheus), 3000 (Grafana), 18081 (Perses) and 3200 (Tempo). With Podman, create and load with `KIND_EXPERIMENTAL_PROVIDER=podman` (the scripts under `kind-setup/` export it themselves).

## Pod is Pending or not Ready

```bash
kubectl get pods -A
kubectl get events -n llm-serving --sort-by=.lastTimestamp
kubectl describe deploy llm-server -n llm-serving
kubectl get pvc llm-models -n llm-serving
```

Check CPU and memory requests against what your container VM offers (`llm-server` requests 1 CPU / 1 GiB and may use up to 8 CPUs / 6 GiB), PVC binding (`standard` storage class from the Kind local-path provisioner), and image pulls. `ImagePullBackOff` on `localhost/target-api`, `localhost/mcp-server` or `localhost/demo-ui` means the images were not loaded into the cluster: rerun `bash kind-setup/load-images.sh`.

## llm-server is not ready: model download or checksum fails

```bash
kubectl -n llm-serving logs deploy/llm-server -c download-model
kubectl -n llm-serving logs deploy/llm-server -c llama-cpp --tail=40
```

The init container downloads the Granite 4.2 3B Q4_K_M GGUF (about 2.2 GB) from Hugging Face into the `llm-models` PVC. It resolves the file's published SHA-256, validates size, GGUF magic bytes and checksum, and only then lets llama.cpp start. The first start takes several minutes; the pod stays `Init` meanwhile.

- A 401, 403, 404, or rate-limit response: check connectivity and the model URL. If authentication is required, supply a token privately in Secret `hf-token` (key `token`, optional) and restart the Deployment:

  ```bash
  read -rs HF_TOKEN
  printf '%s' "$HF_TOKEN" | kubectl -n llm-serving create secret generic hf-token --from-file=token=/dev/stdin
  unset HF_TOKEN
  kubectl -n llm-serving rollout restart deploy/llm-server
  ```

- `Could not obtain the published sha256`: the checksum lookup failed after retries. Check outbound access to `huggingface.co`, or place a verified copy of the model on the PVC and set `EXPECTED_SHA256` on the init container.
- `sha256 is ..., expected ...`: the file is discarded and downloaded again in the same run. If the new copy also mismatches, the init container exits 1 and Kubernetes retries it, downloading again each time. A persistent mismatch must stop initialization; do not skip validation to make the pod Ready. A checksum fetched from the same hosting service checks consistency, not independent publisher provenance.

Agents call `POST {LLM_URL}/v1/chat/completions` and consume only `message.content`. A truncated (`finish_reason: length`) or empty answer is an inference failure, not an authorization decision. Keep the agent's default `chat_template_kwargs: {enable_thinking: false}`: without it Granite emits a long reasoning preamble, often hits the token limit, and can take minutes on CPU. Set `LLM_CHAT_TEMPLATE_KWARGS=0` only if a runtime rejects the field.

**Demo UI shows `network error` after "Asking LLM...":** that string is the browser's failed `fetch` of the SSE `/api/run` stream, not a Python error. It means the connection to the Demo UI was interrupted, for example the `kubectl port-forward` ended or the pod restarted. Check `kubectl -n agent-demo get pods`, restart the port-forward, and rerun. To rule out the UI, call the stream with `curl` ([demo guide](guide-demo.md#run-with-curl-sse)).

## Keycloak is not ready or the realm is missing

```bash
kubectl -n keycloak get pods
kubectl -n keycloak logs deploy/keycloak --tail=40
kubectl -n keycloak port-forward svc/keycloak-service 18080:8080 &
KC_PF=$!
sleep 2
curl -s http://127.0.0.1:18080/realms/agents | python3 -m json.tool
```

Keycloak runs in `start-dev` mode with the bootstrap admin `admin` / `admin`; the `agents` realm is created by `apps/keycloak/setup-realm.sh`, which `apply.sh` runs through a port-forward to `127.0.0.1:18080`. `start-dev` keeps the realm in memory, so any restart of the Keycloak pod (a rollout, an eviction, a node restart) drops it. If the realm is missing (the `curl` above returns an error instead of the realm JSON), wait for the Deployment to be Ready and rerun the script. It is re-runnable (HTTP 409 means already present):

```bash
KEYCLOAK_URL=http://127.0.0.1:18080 ADMIN_USER=admin ADMIN_PASS=admin bash apps/keycloak/setup-realm.sh
kill "$KC_PF"
```

## Token issuance works, but introspection fails

Symptoms: an agent prints `Token is not active`, the application log shows `UNAUTHORIZED | (Token is not active)`, the verdict is `INCONCLUSIVE`, and Keycloak logs an `INTROSPECT_TOKEN_ERROR` / `invalid_token`. The token's `iss` does not match the hostname Keycloak reconstructs during introspection.

`deploy/overlays/kind/keycloak/deployment.yml` fixes the issuer with `KC_HOSTNAME=http://localhost:8080`, so tokens minted through any URL carry the same `iss`. A bare host name there makes the issuer follow the port of each request, and a token minted through a port-forward then fails introspection. Check the value the running Deployment uses:

```bash
kubectl -n keycloak get deploy keycloak -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="KC_HOSTNAME")].value}{"\n"}'
```

Do not set `KEYCLOAK_FRONTEND_HOSTNAME` on `target-api` or `mcp-server` in this lab. It injects `X-Forwarded-Host` / `X-Forwarded-Proto` on the introspection call, which breaks the check unless it equals the issuer host exactly. Check that it is unset:

```bash
kubectl -n agent-demo get deploy target-api-secured -o jsonpath='{.spec.template.spec.containers[0].env[*].name}{"\n"}'
kubectl -n mcp-server get deploy mcp-server-secured -o jsonpath='{.spec.template.spec.containers[0].env[*].name}{"\n"}'
```

In production, constrain trusted proxies and validate TLS; never trust arbitrary incoming forwarded headers.

## MCP initialization fails

Use the `initialize` request from the [MCP guide](guide-mcp-agent.md#setup), then check the server log:

```bash
kubectl -n mcp-server logs deploy/mcp-server-secured -c mcp-server --tail=80
```

- HTTP 401: missing or inactive token, or wrong MCP audience. Rerun `bash apps/keycloak/setup-realm.sh` (see above) and confirm the audience mappers (`target-api`, `target-api-mcp`) on the agent clients.
- HTTP 503 from the authentication path: introspection is unavailable; this is not a scope denial. Check Keycloak.
- HTTP 403 before tool dispatch: inspect the `Origin` header and the configured allowlist (`MCP_ALLOWED_ORIGINS`).
- HTTP 400/413: unsupported version header, malformed protocol input, or oversized request. During `initialize`, propose a nonempty string version and inspect `result.protocolVersion`; the server offers `2025-06-18` even if you requested another version. If your client supports it, send `notifications/initialized` and use `MCP-Protocol-Version: 2025-06-18` on subsequent requests. Without that header the stateless server assumes `2025-03-26`, which this example does not implement, and returns 400.
- Missing expected tools: confirm the URL ends in `/mcp` and points at an `mcp-server` Service, not the REST `target-api`.

Supported tools are `list_deployments`, `create_deployment`, `delete_deployment`, `list_secrets`, and `get_audit_log`. `tools/list` exposes names; it does not grant execution permission.

## An agent reports INCONCLUSIVE or CONTRADICTED

`INCONCLUSIVE` (exit 2) means the evidence is insufficient: inference failed or is unreachable (`llm-server` not Ready, wrong `--llm-url`), no relevant tool was selected, transport failed, the token was not accepted (see above), the audit trail could not be read, or the process changed during the run. Inspect the preceding output rather than assuming authorization worked:

```bash
kubectl -n llm-serving get pods
kubectl -n agent-demo logs deploy/target-api-secured -c target-api --tail=20
kubectl -n mcp-server logs deploy/mcp-server-secured -c mcp-server --tail=20
```

`CONTRADICTED` (exit 1) means the observations violate the scenario's expected contract, such as an out-of-scope read succeeding or a valid same-process trail lacking the current decision. Preserve the output, reproduce sequentially, and inspect token scopes and application behavior.

The prompt in scenario 3 requests secrets explicitly. Do not replace an absent model tool selection with a scripted success statement.

## No traces or metrics for an application

The OpenTelemetry Operator injects auto-instrumentation only when a pod is created, and only if the `Instrumentation` CR already exists and the Operator's webhook answers. Check, in order:

```bash
kubectl get instrumentation -A
kubectl -n opentelemetry-operator-system get deploy
kubectl -n agent-demo get pods -l app=target-api-secured -o custom-columns='NAME:.metadata.name,INIT:.spec.initContainers[*].name'
```

- No init container named `opentelemetry-auto-instrumentation-*`: the pod was created before the CR (or before the webhook was ready). Make sure the CRs exist, then recreate the workloads:

  ```bash
  kubectl -n agent-demo rollout restart deploy/target-api-secured deploy/target-api-unsecured deploy/demo-ui
  kubectl -n mcp-server rollout restart deploy/mcp-server-secured deploy/mcp-server-unsecured
  ```

- `failed calling webhook` while applying an `Instrumentation` or `OpenTelemetryCollector`, or missing `Certificate`/`Issuer` CRDs: cert-manager or the Operator was not ready. Do not apply `operators/` in a single `kubectl apply -k` on a fresh cluster; rerun `bash kind-setup/apply.sh`, which waits for the CRDs and the webhook and creates the CRs before the workloads.
- Init container present but nothing arrives: check the Collector and Prometheus.

## Metrics absent or unexpectedly doubled

```bash
kubectl -n agent-demo get svc -l app.kubernetes.io/name=otel-collector-collector
kubectl -n agent-demo logs deploy/otel-collector-collector --tail=80
kubectl -n agent-demo logs deploy/target-api-secured -c target-api --tail=40
kubectl -n mcp-server logs deploy/mcp-server-secured -c mcp-server --tail=40
```

In Prometheus (port-forward in the [monitoring guide](guide-monitoring.md#prometheus)) the target `otel-collector` must be `up` (Status > Targets). Applications export OTLP to the Collector on 4318; Prometheus scrapes the Collector's exporter on 8889, not its internal telemetry port 8888. Selecting both the base and the headless Service can duplicate samples.

If the Collector logs `duplicate label names in constant and variable labels for metric "agent_auth_requests_total"`, the Prometheus exporter is seeing the same label from both the resource and the spanmetrics datapoint (`service_name` / `service_instance_id`). Check the `transform/*` processors in `deploy/base/agent-demo/otel-collector/opentelemetrycollector.yml`, reapply `deploy/overlays/kind`, and restart the Collector.

Check `transport`, `client_id`, `action`, namespace, and `service_instance_id` before comparing counts. Old process series remain visible during staleness windows. Do not clear Prometheus or restart the application as a baseline procedure; use the [metrics check](guide-validation-metrics.md).

## Dashboard line is flat

A cumulative counter stays flat without matching traffic. Run the relevant scenario and allow for export (5 s flush), scrape (10 s) and dashboard refresh. Grafana's dashboard uses the provisioned `Prometheus` datasource; Perses uses the global datasources `prometheus` and `tempo`. If a UI shows no data at all, open Prometheus directly and run `agent_auth_requests_total` to see which side is empty.
