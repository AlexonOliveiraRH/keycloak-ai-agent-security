# Guide: Monitoring Agent Authorization

`kind-setup/apply.sh` deploys the observability stack together with the applications, so there is nothing to install after the demo. This guide explains what is running, how a request becomes a metric and a trace, and how to open and read each UI.

> **Prerequisites:** the Kind lab is up ([`kind-setup/README.md`](../kind-setup/README.md)) and you have run at least one scenario ([demo guide](guide-demo.md)). Counters stay empty until traffic flows.

## What is deployed

| Component | Where | Purpose |
|---|---|---|
| cert-manager | `cert-manager`, from `operators/cert-manager` | Certificates for the OpenTelemetry Operator webhook |
| OpenTelemetry Operator | `opentelemetry-operator-system`, from `operators/opentelemetry` | Injects the OpenTelemetry auto-instrumentation into pods and runs the Collector |
| `Instrumentation` CRs `target-api` and `mcp-server` | `agent-demo` and `mcp-server` | Auto-instrumentation settings (OTLP exporter, `tracecontext` + `baggage` propagators, sampler `parentbased_traceidratio` at 1) |
| `OpenTelemetryCollector` `otel-collector` | `agent-demo` (Service `otel-collector-collector`) | Receives OTLP on 4317/4318, derives metrics with the `spanmetrics` connector, exposes them on 8889, forwards traces to Tempo |
| Prometheus | `agent-demo` (`prometheus` :9090) | Scrapes the Collector every 10 s |
| Tempo | `agent-demo` (`tempo` :3200) | Trace storage and query; also receives Keycloak's own traces (`service.name=keycloak`) |
| Grafana | `agent-demo` (`grafana` :3000) | Dashboard and Explore over Prometheus and Tempo |
| Perses | `agent-demo` (`perses` :8080) | Dashboards (metrics and a trace search) over the same Prometheus and Tempo |

The sources are under [`operators/`](../operators), [`deploy/base/agent-demo`](../deploy/base/agent-demo) (Collector, Prometheus, Tempo, Instrumentation) and [`deploy/overlays/kind/monitoring`](../deploy/overlays/kind/monitoring) (Grafana, Perses).

## How a request becomes a metric

The applications contain no OpenTelemetry SDK setup. Each Deployment carries an annotation such as `instrumentation.opentelemetry.io/inject-python: agent-demo/target-api` (`inject-nodejs` for `demo-ui`), and the Operator's admission webhook adds an init container (`opentelemetry-auto-instrumentation-python` or `-nodejs`) when the pod is created. The applications record each authorization decision as span attributes (`decision`, `client_id`, `action`, `detail`, `transport`).

```text
target-api / mcp-server / demo-ui            agent-demo namespace
  (auto-instrumented, traces only)
        |  OTLP (4318)
        v
  OpenTelemetry Collector --- spanmetrics ---> :8889 <--- Prometheus (scrape 10s) ---> Grafana, Perses
        |  OTLP (4317)
        v
      Tempo ------------------------------------------------------------------------> Grafana, Perses
```

Two series are derived from the spans:

| Metric | Labels (selection) | Meaning |
|---|---|---|
| `agent_auth_requests_total` | `service_name`, `k8s_deployment_name`, `decision`, `client_id`, `action`, `transport`, `service_instance_id` | Every authorization decision (`authorized`, `denied`, `unauthorized`) |
| `agent_scope_violations_total` | same, plus `detail` | Decisions where a valid token lacked the required scope (`decision=denied`) |

These are **aggregated counters**, not an event log. Individual decisions are available through the audit trail (`get_audit_log` for MCP, `/api/audit` for REST) and the application logs.

Confirm the injection and the Collector:

```bash
kubectl get instrumentation -A
kubectl -n agent-demo get pod -l app=target-api-secured -o jsonpath='{.items[0].spec.initContainers[*].name}{"\n"}'
kubectl -n agent-demo logs deploy/otel-collector-collector --tail=20
```

The Operator injects only when a pod is created, and the `Instrumentation` CR must already exist at that moment, which is why `apply.sh` creates the CRs before the workloads. If you recreate a workload in a cluster that lacks them, see [troubleshooting](guide-troubleshooting.md#no-traces-or-metrics-for-an-application).

## Generate traffic

Run a scenario from the Demo UI ([demo guide](guide-demo.md)) or with `curl`, and keep its Trace ID:

```bash
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080 &
DEMO_PF=$!
sleep 2
curl -sN -u demo:demo "http://127.0.0.1:18088/api/run?agent=mcp&scenario=all" | grep -A1 '^event: done'
```

Allow about 20 seconds for span export, the Collector's metric flush (5 s) and a Prometheus scrape (10 s) before reading counters.

## Prometheus

```bash
kubectl -n agent-demo port-forward svc/prometheus 9191:9090 &
PROM_PF=$!
```

Open <http://127.0.0.1:9191> (host port 9090 is mapped to the node by `kind-config.yaml`, so use another port). Useful queries:

```promql
sum by (service_name, transport, decision) (agent_auth_requests_total)
```

```promql
sum by (client_id, action, detail) (agent_scope_violations_total)
```

```promql
sum by (transport) (increase(agent_auth_requests_total[5m]))
```

Check the raw Collector output without Prometheus:

```bash
kubectl -n agent-demo port-forward svc/otel-collector-collector 8889:8889 &
COLLECTOR_PF=$!
sleep 2
curl -s http://127.0.0.1:8889/metrics | grep agent_auth_requests_total
```

## Grafana

```bash
kubectl -n agent-demo port-forward svc/grafana 3000:3000 &
GRAFANA_PF=$!
```

Open <http://127.0.0.1:3000> (`admin` / `admin`; anonymous viewing is also enabled). The datasources **Prometheus** (default) and **Tempo** are provisioned.

- **Dashboards > AI Agent Security - Authorization Dashboard**: totals for decisions and violations, trends over time, requests by agent and by service, and recent events. Run scenario 3 and watch the denied series and the scope-violation panel move.
- **Explore > Tempo** (sign in as `admin` first: the anonymous Viewer role has no access to Explore and is sent back to the home page): paste the Trace ID from the Demo UI (TraceQL `{ trace:id = "<id>" }`, or the Trace ID query type) to see the `demo-ui` span and the application spans of that run.

## Perses

```bash
kubectl -n agent-demo port-forward svc/perses 18081:8080 &
PERSES_PF=$!
```

Perses has no login here. Project `monitoring` contains two dashboards:

- <http://127.0.0.1:18081/projects/monitoring/dashboards/agent-security> - the same authorization panels as the Grafana dashboard.
- <http://127.0.0.1:18081/projects/monitoring/dashboards/agent-traces> - a trace search; fill in the **Trace ID** variable with the ID shown by the Demo UI.

## Tempo API

Tempo's query API is also reachable directly:

```bash
kubectl -n agent-demo port-forward svc/tempo 3200:3200 &
TEMPO_PF=$!
sleep 2
curl -s "http://127.0.0.1:3200/api/search?tags=service.name%3Dtarget-api&limit=5"
curl -s "http://127.0.0.1:3200/api/traces/<trace-id>"
```

## Reading the results

- A flat line means no new matching requests arrived. A restarted pod starts new counters under a new `service_instance_id`, and the old series stay visible until they go stale; overlap during that window is not evidence that one run produced a particular number of events.
- Compare `anonymous` against `deployment-agent` in the `client_id` label: scenario 1 produces `anonymous` / `authorized`; scenario 3 produces `deployment-agent` / `denied` with `detail="secrets:read required"`.
- For a mechanical check that both transports' counters advanced on stable instances, use the [metrics check](guide-validation-metrics.md).

## Cleanup

Stop the port-forwards you started by PID:

```bash
kill "$DEMO_PF" "$PROM_PF" "$COLLECTOR_PF" "$GRAFANA_PF" "$PERSES_PF" "$TEMPO_PF"
```

## Further Reading

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) and the [OpenTelemetry Operator](https://github.com/open-telemetry/opentelemetry-operator)
- [Grafana Tempo](https://grafana.com/oss/tempo/)
- [Prometheus](https://prometheus.io/) (CNCF Graduated)
- [Perses](https://perses.dev/) (CNCF Sandbox)
