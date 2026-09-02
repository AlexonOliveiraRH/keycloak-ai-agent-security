# Guide: Monitoring Agent Authorization with OpenTelemetry

Optional extension that adds real-time observability to the agent
authorization demo. After completing this guide, you can visualize
authorization decisions, scope violations, and agent activity in a
Grafana dashboard - the kind of monitoring a security team would use
in production.

> **Prerequisites:** Complete the [main demo setup](../README.md#step-by-step-setup)
> and run at least one agent guide before proceeding. This guide builds
> on top of the existing cluster and does not replace the main demo.

## Overview

This extension deploys:

| Component | Project | CNCF Status | Purpose |
|---|---|---|---|
| [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) | OpenTelemetry | Graduated | Receives metrics from the servers via OTLP and exports to Prometheus |
| [Prometheus](https://prometheus.io/) | Prometheus | Graduated | Stores time-series metrics and serves queries |
| [Grafana](https://grafana.com/oss/grafana/) | Grafana | - (CNCF Landscape) | Dashboard visualization and alerting |

### Architecture

```
                             monitoring namespace
                         ┌──────────────────────────────────────────┐
                         │                                          │
┌──────────────┐  OTLP   │  ┌────────────────┐    ┌─────────────┐  │
│  Target API  │ ───────────│ OTel Collector │───│ Prometheus  │  │
│  (secured)   │  HTTP   │  │  :4318 → :8889 │    │    :9090    │  │
└──────────────┘         │  └────────────────┘    └──────┬──────┘  │
                         │          ▲                     │         │
┌──────────────┐  OTLP   │          │                     ▼         │
│  MCP Server  │ ────────────────────┘             ┌───────────┐   │
│  (secured)   │  HTTP   │                         │  Grafana  │   │
└──────────────┘         │                         │   :3000   │   │
                         │                         └───────────┘   │
                         └──────────────────────────────────────────┘
```

The Target API and MCP Server send authorization metrics via OTLP HTTP
to the OpenTelemetry Collector. The Collector exports them in Prometheus
format. Prometheus scrapes the Collector. Grafana reads from Prometheus
and renders the pre-configured dashboard.

### Metrics Exported

| Metric | Type | Labels | Description |
|---|---|---|---|
| `agent_auth_requests_total` | Counter | `service_name`, `client_id`, `action`, `decision` | Every authorization decision (authorized, denied, unauthorized) |
| `agent_scope_violations_total` | Counter | `service_name`, `client_id`, `action`, `detail` | Scope violation attempts with the required scope |

## Step 1: Deploy the Monitoring Stack

```bash
kubectl apply -f monitoring/k8s-manifests.yaml
```

Wait for all components to be ready:

```bash
kubectl -n monitoring rollout status deployment/otel-collector --timeout=120s
kubectl -n monitoring rollout status deployment/prometheus --timeout=120s
kubectl -n monitoring rollout status deployment/grafana --timeout=120s
```

Verify the stack:

```bash
kubectl -n monitoring get pods
```

Expected output:

```
NAME                              READY   STATUS    RESTARTS   AGE
grafana-xxxxxxxxx-xxxxx           1/1     Running   0          30s
otel-collector-xxxxxxxxx-xxxxx    1/1     Running   0          30s
prometheus-xxxxxxxxx-xxxxx        1/1     Running   0          30s
```

## Step 2: Rebuild Images with OpenTelemetry

The monitoring-enabled Containerfiles add the OpenTelemetry Python SDK
to the existing images. The instrumentation only activates when
`ENABLE_OTEL=true` is set - the default behavior is unchanged.

```bash
# With Podman:
podman build -t localhost/target-api:latest \
  -f target-api/Containerfile.monitoring target-api/
podman build -t localhost/mcp-server:latest \
  -f mcp-server/Containerfile.monitoring mcp-server/

# With Docker:
# docker build -t localhost/target-api:latest \
#   -f target-api/Containerfile.monitoring target-api/
# docker build -t localhost/mcp-server:latest \
#   -f mcp-server/Containerfile.monitoring mcp-server/
```

Load the updated images into Kind:

```bash
# With Podman:
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/target-api:latest --name kubecon-demo
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/mcp-server:latest --name kubecon-demo

# With Docker:
# kind load docker-image localhost/target-api:latest --name kubecon-demo
# kind load docker-image localhost/mcp-server:latest --name kubecon-demo
```

## Step 3: Enable OpenTelemetry on the Secured Deployments

Set the `ENABLE_OTEL` environment variable and point to the OTel
Collector. This enables metric export without changing any other
configuration:

```bash
# Target API (secured)
kubectl -n target-api set env deployment/target-api-secured \
  ENABLE_OTEL=true \
  OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector.monitoring.svc.cluster.local:4318

# MCP Server (secured)
kubectl -n mcp-server set env deployment/mcp-server-secured \
  ENABLE_OTEL=true \
  OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector.monitoring.svc.cluster.local:4318
```

Wait for the rollout:

```bash
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

Verify OTel is active in the pod logs:

```bash
kubectl -n target-api logs deployment/target-api-secured | head -3
# Target API running on port 9090 - Mode: SECURED (Keycloak)
# [OTEL] Metrics enabled -> http://otel-collector.monitoring.svc.cluster.local:4318

kubectl -n mcp-server logs deployment/mcp-server-secured | head -3
# MCP Server running on port 8000 - Mode: SECURED (Keycloak)
# ...
# [OTEL] Metrics enabled -> http://otel-collector.monitoring.svc.cluster.local:4318
```

## Step 4: Open the Grafana Dashboard

Start port-forwarding to Grafana:

```bash
kubectl -n monitoring port-forward svc/grafana 3000:3000 &
```

Open http://localhost:3000 in your browser.

- Login: `admin` / `admin` (skip the password change prompt)
- The **AI Agent Security - Authorization Dashboard** is
  pre-provisioned under **Dashboards**

> **Tip:** Anonymous access is enabled as `Viewer`, so you can also
> access the dashboard without logging in.

At this point the dashboard will be empty - metrics will appear after
you run agent scenarios.

## Step 5: Run Agent Scenarios and Watch the Dashboard

Recreate port-forwards (they were lost when pods restarted in Step 3):

```bash
kill $(lsof -t -i:9091) 2>/dev/null
kill $(lsof -t -i:8001) 2>/dev/null

kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
kubectl -n mcp-server port-forward svc/mcp-server-secured 8001:8000 &
```

Now run any of the agent scenarios from the main guides. For example,
the REST agent:

```bash
# Scenario 2: Authenticated
python3 agent/agent.py --target http://localhost:9091 --scenario with-auth \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret

# Scenario 3: Scope violation
python3 agent/agent.py --target http://localhost:9091 --scenario scope-violation \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

Switch to the Grafana dashboard in your browser. Within ~10 seconds
you should see:

- **Authorization Decisions**: counters for `authorized`, `denied`,
  and `unauthorized` requests
- **Scope Violations**: the red counter incrementing when an agent
  exceeds its scope
- **Requests by Agent**: bar chart showing `deployment-agent` activity
- **Requests by Service**: split between `target-api` and `mcp-server`
- **Authorization Decisions Over Time**: stacked bars showing
  the timeline of decisions
- **Scope Violations Over Time**: red bars at the moment of each
  violation attempt
- **Recent Authorization Events**: table with every metric point and
  its labels

Here is what the dashboard looks like after running the REST agent
(Scenarios 2 and 3) and the MCP agent (Scenario 3):

![Grafana Dashboard - AI Agent Security](images/grafana-dashboard.png)

The dashboard shows 5 authorized requests, 2 denied (scope violations),
2 services reporting (target-api and mcp-server), and 1 active agent
(deployment-agent). The table at the bottom lists every authorization
event with full context: action, client_id, decision, service, and
OpenTelemetry SDK version.

### What to try

Run multiple scenarios in sequence while watching the dashboard:

1. Run Scenario 2 (with-auth) several times - see the green
   `authorized` counter climb
2. Run Scenario 3 (scope-violation) - see the red `denied` counter
   and the violations panel light up
3. Run the MCP agent scenarios - see both `target-api` and `mcp-server`
   appear in the Services panel
4. If you configured the `admin-agent` client (all scopes), run
   scenarios with it to see a different `client_id` in the dashboard

## Step 6: Explore Prometheus Directly (Optional)

Port-forward to Prometheus if you want to query metrics directly:

```bash
kubectl -n monitoring port-forward svc/prometheus 9191:9090 &
```

Open http://localhost:9191 and try:

```promql
# All authorization decisions
agent_auth_requests_total

# Only denied requests
agent_auth_requests_total{decision="denied"}

# Scope violations by agent
sum by (client_id, detail) (agent_scope_violations_total)

# Authorization rate by service
sum by (service_name, decision) (rate(agent_auth_requests_total[5m]))
```

## What This Demonstrates

In the main demo, authorization decisions are visible in `kubectl logs`
and the application audit trail. This monitoring extension shows what a
production deployment would look like:

| Main demo | With monitoring |
|---|---|
| `kubectl logs` to see authorization events | Grafana dashboard with real-time visualization |
| Manual log inspection | Automated metric collection via OpenTelemetry |
| No historical trends | Prometheus time-series storage |
| No alerting | Grafana alerting on scope violations (configurable) |

The metrics pipeline is: **Application (OTel SDK) -> OTLP -> OTel
Collector -> Prometheus -> Grafana**. This is the same architecture
used in production Kubernetes environments for observability.

## Disabling OpenTelemetry

To return to the base demo (no monitoring overhead):

```bash
kubectl -n target-api set env deployment/target-api-secured ENABLE_OTEL- OTEL_EXPORTER_OTLP_ENDPOINT-
kubectl -n mcp-server set env deployment/mcp-server-secured ENABLE_OTEL- OTEL_EXPORTER_OTLP_ENDPOINT-
```

The `-` suffix on the env var name removes it. The pods will restart
and return to the default behavior (no OTel, no metric export).

## Cleanup

Remove the monitoring stack (does not affect the main demo):

```bash
kubectl delete -f monitoring/k8s-manifests.yaml
```

Kill port-forward processes:

```bash
kill $(lsof -t -i:3000) 2>/dev/null   # Grafana
kill $(lsof -t -i:9191) 2>/dev/null   # Prometheus (if opened)
```

## CNCF Projects Used in This Extension

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) -
  Observability framework for metrics, traces, and logs
- [Prometheus](https://prometheus.io/) (CNCF Graduated) -
  Monitoring and alerting toolkit with time-series database
