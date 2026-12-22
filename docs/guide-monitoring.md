# Guide: Monitoring Agent Authorization with OpenTelemetry

Optional extension that adds real-time observability to the agent
authorization demo. After completing this guide, you can visualize
authorization decisions, scope violations, and agent activity in Grafana,
and inspect traces in Tempo.

> **Prerequisites:** Complete the [main demo setup](../README.md#step-by-step-setup)
> and run at least one agent guide before proceeding. This guide builds
> on top of the existing cluster and does not replace the main demo.

## Overview

This extension uses the **OpenTelemetry Operator** (not a hand-rolled
Collector Deployment). Apps stay free of an in-process OTEL SDK: the
Operator injects Python autoinstrumentation; the Collector derives auth
Prometheus series from span attributes via **spanmetrics**.

| Component | Purpose |
|---|---|
| cert-manager + OpenTelemetry Operator | Installs/webhook-injects autoinstrumentation |
| `OpenTelemetryCollector` CR | Receives OTLP traces, spanmetrics → Prometheus scrape |
| `Instrumentation` CR | Python inject config (traces only) |
| Tempo | Trace storage / query (Grafana Tempo datasource) |
| Prometheus | Time-series for auth counters |
| Grafana | Metrics dashboards + Tempo Explore |

### Architecture

```
                             monitoring namespace
                         ┌────────────────────────────────────────────────┐
                         │                                                │
┌──────────────┐ traces  │  ┌────────────────┐ spanmetrics ┌───────────┐ │
│  Target API  │ ───────────│ OTel Collector │─────────────│ Prometheus│ │
│  (injected)  │  OTLP   │  │  (Operator CR) │             │   :9090   │ │
└──────────────┘         │  └───────┬────────┘             └─────┬─────┘ │
                         │          │ traces                      │       │
┌──────────────┐ traces  │          ▼                             ▼       │
│  MCP Server  │ ───────────   ┌─────────┐                  ┌─────────┐  │
│  (injected)  │  OTLP   │     │  Tempo  │                  │ Grafana │  │
└──────────────┘         │     │  :3200  │                  │  :3000  │  │
                         │     └─────────┘                  └─────────┘  │
                         └────────────────────────────────────────────────┘
```

### Metrics Derived (collector spanmetrics)

| Metric | Type | Labels | Description |
|---|---|---|---|
| `agent_auth_requests_total` | Counter | `service_name`, `client_id`, `action`, `decision` | Every authorization decision |
| `agent_scope_violations_total` | Counter | `service_name`, `client_id`, `action`, `detail` | Scope violations (`decision=denied`) |

## Step 1: Install Operator Prerequisites

```bash
kubectl apply -f monitoring/cert-manager.yml
kubectl -n cert-manager wait --for=condition=Available deploy --all --timeout=180s

kubectl apply -f monitoring/opentelemetry-operator.yml
kubectl -n opentelemetry-operator-system rollout status deploy/opentelemetry-operator-controller-manager --timeout=180s
```

## Step 2: Deploy Tempo, Prometheus, and Grafana

```bash
kubectl apply -f monitoring/k8s-manifests.yaml
kubectl -n monitoring rollout status deployment/tempo --timeout=120s
kubectl -n monitoring rollout status deployment/prometheus --timeout=120s
kubectl -n monitoring rollout status deployment/grafana --timeout=120s
```

## Step 3: Deploy the Collector and Instrumentation CRs

```bash
kubectl apply -f monitoring/otel-collector.yaml
kubectl apply -f monitoring/instrumentation.yaml
kubectl -n mcp-server delete pod --all --wait=false
kubectl -n target-api delete pod --all --wait=false
```

The Collector Service is `otel-collector` (Operator naming for CR `otel`).
Prometheus already scrapes `otel-collector:8889`.

## Step 4: Ensure Apps Are Injected

Pod templates in `target-api/manifests.yaml` and `mcp-server/manifests.yaml`
already set:

```yaml
annotations:
  instrumentation.opentelemetry.io/inject-python: "monitoring/otel"
```

Re-apply and restart so the webhook injects the init container:

```bash
kubectl apply -f target-api/manifests.yaml
kubectl apply -f mcp-server/manifests.yaml
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

Confirm injection:

```bash
kubectl -n target-api get pod -l mode=secured -o jsonpath='{.items[0].spec.initContainers[*].name}{"\n"}'
# … opentelemetry-auto-instrumentation-python …
```

Plain app images (`Containerfile`, Flask only) are enough: the Operator injects
the OpenTelemetry packages, so the images carry no instrumentation code.

## Step 5: Open Grafana (metrics + traces)

```bash
kubectl -n monitoring port-forward svc/grafana 3000:3000 &
```

Open http://localhost:3000 (admin/admin). Datasources are provisioned:

- **Prometheus** (default) — auth counters / dashboards
- **Tempo** — Explore → search `target-api` / `mcp-server`

After agent traffic:

```bash
kubectl -n monitoring port-forward svc/otel-collector 8889:8889
curl -s localhost:8889/metrics | grep agent_auth_requests
```

### Generate traffic (same as before)

Recreate port-forwards (they were lost when pods restarted in Step 3):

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
kill $TARGET_PF 2>/dev/null
kill $MCP_PF 2>/dev/null

kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
TARGET_PF=$!
kubectl -n mcp-server port-forward svc/mcp-server-secured 8001:8000 &
MCP_PF=$!
```

```bash
python3 agent/agent.py --target http://localhost:9091 --scenario with-auth \
  --keycloak-url http://localhost:8080 --client-id deployment-agent \
  --client-secret deployment-agent-secret

python3 agent/agent.py --target http://localhost:9091 --scenario scope-violation \
  --keycloak-url http://localhost:8080 --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

Useful PromQL:

```promql
agent_auth_requests_total
agent_auth_requests_total{decision="denied"}
sum by (client_id, detail) (agent_scope_violations_total)
```

## What This Demonstrates

| Main demo | With monitoring |
|---|---|
| `kubectl logs` for authorization events | Grafana dashboard + Tempo traces |
| Manual log inspection | Autoinstrumentation + collector spanmetrics |
| No historical trends | Prometheus time-series storage |

Pipeline: **Operator-injected app (traces) → OTLP → Collector (spanmetrics) → Prometheus → Grafana**, with traces stored in **Tempo**.

## Disabling OpenTelemetry

Remove the inject annotation (or set it to `"false"`) and restart, or
delete the Instrumentation CR. Apps keep working without injection.

```bash
kubectl delete -f monitoring/instrumentation.yaml
kubectl -n target-api rollout restart deployment/target-api-secured
kubectl -n mcp-server rollout restart deployment/mcp-server-secured
```

## Cleanup

```bash
kubectl delete -f monitoring/k8s-manifests.yaml
kubectl delete -f monitoring/otel-collector.yaml
kubectl delete -f monitoring/instrumentation.yaml
# Optional: remove the Operator and cert-manager when nothing else needs them
# kubectl delete -f monitoring/opentelemetry-operator.yml
# kubectl delete -f monitoring/cert-manager.yml
```

## Further Reading

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated)
- [OpenTelemetry Operator](https://github.com/open-telemetry/opentelemetry-operator)
- [Grafana Tempo](https://grafana.com/oss/tempo/)
- [Prometheus](https://prometheus.io/) (CNCF Graduated)
