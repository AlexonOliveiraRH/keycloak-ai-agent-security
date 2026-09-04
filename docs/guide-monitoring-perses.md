# Guide: Monitoring with Perses (Alternative to Grafana)

Alternative monitoring setup using Perses instead of Grafana for
dashboard visualization. Same OTel Collector and Prometheus pipeline,
different dashboard UI.

> **This is Option 2.** If you prefer Grafana, follow
> [guide-monitoring.md](guide-monitoring.md) instead. Do not deploy
> both at the same time - they share the same namespace and some
> resources (OTel Collector, Prometheus).

> **Prerequisites:** Complete the [main demo setup](../README.md#step-by-step-setup)
> and run at least one agent guide before proceeding.

## Why Perses?

[Perses](https://perses.dev/) is a CNCF Sandbox project for
dashboarding as code with native Prometheus support. It offers a
clean web UI, a REST API for dashboard management, and a
dashboard-as-code model where dashboards are defined as structured
JSON/YAML rather than opaque blobs.

| Aspect | Grafana (Option 1) | Perses (Option 2) |
|---|---|---|
| CNCF Status | CNCF Landscape | CNCF Sandbox |
| Dashboard format | JSON (Grafana-specific) | Open specification (JSON/YAML) |
| Provisioning | File-based ConfigMaps | File-based provisioning (native) |
| Authentication | admin/admin | None (open access) |
| Resource footprint | ~200MB RAM | ~50MB RAM |
| Plugin ecosystem | Extensive | Growing (panels, datasources) |

## Overview

This extension deploys:

| Component | Project | CNCF Status | Purpose |
|---|---|---|---|
| [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) | OpenTelemetry | Graduated | Receives metrics via OTLP, exports to Prometheus |
| [Prometheus](https://prometheus.io/) | Prometheus | Graduated | Stores time-series metrics |
| [Perses](https://perses.dev/) | Perses | Sandbox | Dashboard visualization |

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
│  (secured)   │  HTTP   │                         │  Perses   │   │
└──────────────┘         │                         │   :8080   │   │
                         │                         └───────────┘   │
                         └──────────────────────────────────────────┘
```

## Step 1: Deploy the Monitoring Stack with Perses

```bash
kubectl apply -f monitoring/k8s-manifests-perses.yaml
```

Wait for all components to be ready:

```bash
kubectl -n monitoring rollout status deployment/otel-collector --timeout=120s
kubectl -n monitoring rollout status deployment/prometheus --timeout=120s
kubectl -n monitoring rollout status deployment/perses --timeout=120s
```

Verify the stack:

```bash
kubectl -n monitoring get pods
```

Expected output:

```
NAME                              READY   STATUS    RESTARTS   AGE
otel-collector-xxxxxxxxx-xxxxx    1/1     Running   0          30s
perses-xxxxxxxxx-xxxxx            1/1     Running   0          30s
prometheus-xxxxxxxxx-xxxxx        1/1     Running   0          30s
```

## Step 2: Rebuild Images with OpenTelemetry

This step is identical to the Grafana guide. The monitoring-enabled
Containerfiles add the OpenTelemetry Python SDK to the existing images.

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

## Step 4: Open the Perses Dashboard

Start port-forwarding to Perses:

```bash
kubectl -n monitoring port-forward svc/perses 8180:8080 &
```

> **Note:** Port 8080 on the host is already used by Keycloak
> (Kind NodePort mapping), so we use port 8180 for Perses.

Open the dashboard directly at:
http://localhost:8180/projects/monitoring/dashboards/agent-security

No login is required. Alternatively, from the home page, click
**monitoring** in the left sidebar under Projects, then select
**agent-security**.

The **AI Agent Security - Authorization Dashboard** is pre-provisioned
with four sections:

- **Overview** - Stat panels: auth decisions, scope violations,
  services reporting, agents active
- **Trends** - Time series: authorization decisions and scope
  violations over time
- **Breakdown** - Bar charts: requests by agent and by service
- **Event Log** - Table: all authorization events with full labels

Here is what the dashboard looks like after running the REST agent
(Scenarios 2 and 3) and the MCP agent (Scenarios 1-3):

![Perses Dashboard - AI Agent Security](images/perses-dashboard.png)

The dashboard shows 11 authorized requests, 4 denied (scope violations),
4 ok, and 1 unauthorized. Two services are reporting (target-api and
mcp-server) with 1 active agent (deployment-agent). The bar charts
break down requests by agent and by service, and the event log table
at the bottom lists every authorization event with full context.

## Step 5: Run Agent Scenarios and Watch the Dashboard

Recreate port-forwards (they were lost when pods restarted in Step 3):

```bash
kill $(lsof -t -i:9091) 2>/dev/null
kill $(lsof -t -i:8001) 2>/dev/null

kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
kubectl -n mcp-server port-forward svc/mcp-server-secured 8001:8000 &
```

Run any of the agent scenarios from the main guides:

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

Switch to the Perses dashboard in your browser. Within ~10 seconds
you should see the panels populate with authorization data.

### What to try

1. Run Scenario 2 (with-auth) several times - see the authorized
   counter climb in the Overview section
2. Run Scenario 3 (scope-violation) - see the violations panel and
   the time series spike
3. Click **Edit** on the dashboard to explore the panel configuration
   and PromQL queries
4. Use the Perses REST API to export the dashboard as JSON:
   ```bash
   curl -s http://localhost:8180/api/v1/projects/monitoring/dashboards/agent-security | python3 -m json.tool
   ```

## Step 6: Explore Prometheus Directly (Optional)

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
```

## Dashboard as Code

The Perses dashboard is defined as JSON files in the ConfigMap
`perses-provisioning` inside `monitoring/k8s-manifests-perses.yaml`.
Perses uses its native file-based provisioning to read these files
at startup and re-apply them periodically.

To modify the dashboard:

1. Edit the `dashboard.json` entry in the ConfigMap
2. Apply the updated manifest: `kubectl apply -f monitoring/k8s-manifests-perses.yaml`
3. Delete the Perses pod to pick up the new ConfigMap:
   `kubectl -n monitoring delete pod -l app=perses`

Alternatively, edit the dashboard interactively in the Perses UI
(click **Edit**) and export the result via the REST API.

## Disabling OpenTelemetry

To return to the base demo (no monitoring overhead):

```bash
kubectl -n target-api set env deployment/target-api-secured ENABLE_OTEL- OTEL_EXPORTER_OTLP_ENDPOINT-
kubectl -n mcp-server set env deployment/mcp-server-secured ENABLE_OTEL- OTEL_EXPORTER_OTLP_ENDPOINT-
```

## Cleanup

Remove the monitoring stack (does not affect the main demo):

```bash
kubectl delete -f monitoring/k8s-manifests-perses.yaml
```

Kill port-forward processes:

```bash
kill $(lsof -t -i:8180) 2>/dev/null   # Perses
kill $(lsof -t -i:9191) 2>/dev/null   # Prometheus (if opened)
```

## CNCF Projects Used in This Extension

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) -
  Observability framework for metrics, traces, and logs
- [Prometheus](https://prometheus.io/) (CNCF Graduated) -
  Monitoring and alerting toolkit with time-series database
- [Perses](https://perses.dev/) (CNCF Sandbox) -
  Dashboard-as-code platform with native Prometheus support
