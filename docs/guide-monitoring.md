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
| [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/) | OpenTelemetry | Graduated | Receives traces via OTLP, derives auth metrics (spanmetrics), exports to Prometheus |
| [Jaeger](https://www.jaegertracing.io/) | Jaeger | Graduated | Trace UI for request/authorization spans |
| [Prometheus](https://prometheus.io/) | Prometheus | Graduated | Stores time-series metrics and serves queries |
| [Grafana](https://grafana.com/oss/grafana/) | Grafana | - (CNCF Landscape) | Dashboard visualization and alerting |

### Architecture

```
                             monitoring namespace
                         ┌────────────────────────────────────────────────┐
                         │                                                │
┌──────────────┐ traces  │  ┌────────────────┐ spanmetrics ┌───────────┐ │
│  Target API  │ ───────────│ OTel Collector │─────────────│ Prometheus│ │
│  (autoinstr) │  OTLP   │  │  :4318         │             │   :9090   │ │
└──────────────┘         │  └───────┬────────┘             └─────┬─────┘ │
                         │          │ traces                      │       │
┌──────────────┐ traces  │          ▼                             ▼       │
│  MCP Server  │ ───────────   ┌─────────┐                  ┌─────────┐  │
│  (autoinstr) │  OTLP   │     │ Jaeger  │                  │ Grafana │  │
└──────────────┘         │     │  :16686 │                  │  :3000  │  │
                         │     └─────────┘                  └─────────┘  │
                         └────────────────────────────────────────────────┘
```

Autoinstrumentation emits Flask/urllib spans. The apps only attach auth
decision attributes when a span is recording. The Collector's spanmetrics
connector turns those into Prometheus counters; traces are also forwarded
to Jaeger.

### Metrics Derived (collector spanmetrics)

| Metric | Type | Labels | Description |
|---|---|---|---|
| `agent_auth_requests_total` | Counter | `service_name`, `client_id`, `action`, `decision` | Every authorization decision (authorized, denied, unauthorized) |
| `agent_scope_violations_total` | Counter | `service_name`, `client_id`, `action`, `detail` | Scope violation attempts (`decision=denied`) |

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

## Step 2: Rebuild Images with Autoinstrumentation

The monitoring-enabled Containerfiles add Flask autoinstrumentation
(`opentelemetry-instrument`) and export **traces only**. Auth metrics are
derived in the collector via spanmetrics. The base Containerfiles stay
runnable without any OTEL packages.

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

> **Rebuilding for real.** The commands above reuse cached layers, which is
> what you want day to day. They do **not** re-resolve the OpenTelemetry
> packages: a cached `pip install` layer can be months old and still be
> reused, so the image may carry versions the index no longer serves. Two
> separate controls govern this - `--no-cache` discards the build layers,
> `--pull=always` refreshes the base image. Use both when you are updating
> dependencies or revalidating the lab:
>
> ```bash
> podman build --no-cache --pull=always -t localhost/target-api:latest \
>   -f target-api/Containerfile.monitoring target-api/
> podman build --no-cache --pull=always -t localhost/mcp-server:latest \
>   -f mcp-server/Containerfile.monitoring mcp-server/
> ```
>
> Confirm what actually landed in the image:
>
> ```bash
> podman run --rm localhost/target-api:latest \
>   python3 -c "import importlib.metadata as m; print(m.version('opentelemetry-sdk'))"
> ```


Load the updated images into Kind:

```bash
# With Podman:
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/target-api:latest --name kubecon-demo
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/mcp-server:latest --name kubecon-demo

# With Docker:
# kind load docker-image localhost/target-api:latest --name kubecon-demo
# kind load docker-image localhost/mcp-server:latest --name kubecon-demo
```

## Step 3: Roll Out the Instrumented Images

The monitoring images already wrap the process with
`opentelemetry-instrument` and point at the collector. Restart the secured
deployments so they pick up the new images:

```bash
kubectl -n target-api rollout restart deployment/target-api-secured
kubectl -n mcp-server rollout restart deployment/mcp-server-secured
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

Verify the apps start normally (no in-app `[OTEL]` banners — instrumentation
is outside the application code):

```bash
kubectl -n target-api logs deployment/target-api-secured | head -3
# Target API running on port 9090 - Mode: SECURED (Keycloak)

kubectl -n mcp-server logs deployment/mcp-server-secured | head -3
# MCP Server running on port 8000 - Mode: SECURED (Keycloak)
```

Traces are available in Jaeger:

```bash
kubectl -n monitoring port-forward svc/jaeger 16686:16686
# Open http://localhost:16686 and search for service target-api or mcp-server
```

## Step 4: Open the Grafana Dashboard

Start port-forwarding to Grafana:

```bash
kubectl -n monitoring port-forward svc/grafana 3000:3000 &
GRAFANA_PF=$!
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
- **Recent Authorization Events**: table of the counter series, one row
  per label combination - not one row per call

Here is what the dashboard looks like after running the REST agent
(Scenarios 2 and 3) and the MCP agent (Scenario 3):

![Grafana Dashboard - AI Agent Security](images/grafana-dashboard.png)

The dashboard shows 5 authorized requests, 2 denied (scope violations),
2 services reporting (target-api and mcp-server), and 1 active agent
(deployment-agent).

A word on what the bottom table is. The panels query
`agent_auth_requests_total`, a Prometheus counter. Each row is one
combination of labels - action, client_id, decision, service - with the
number of times that combination occurred. It is not a chronological log
of individual calls: two identical requests increment one row rather than
adding a second. For per-call records, the in-memory audit trail at
`/api/audit` is the closer analogue, and a production system would send
structured events to a log store rather than infer them from counters.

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

## Verifying the Pipeline Mechanically

Reading numbers off a dashboard tells you something is flowing, but not
whether *this* run produced them. Two traps make that harder than it looks:

- The counters live in the service processes, not in Prometheus. Restart a
  pod and a fresh series starts under a new `service_instance_id`, while the
  old one lingers until it goes stale. Summing by `service_name` then merges
  two runs into one total.
- A Prometheus with no series is not a baseline. It only means nothing has
  been scraped yet; the processes may already be holding counts.

`tests/verify_metrics.py` keeps the instance id and enforces both points.

**Prerequisite 1 - reach Prometheus.** The tool queries `localhost:9191`, so
open that forward first and leave it running:

```bash
kubectl -n monitoring port-forward svc/prometheus 9191:9090 &
PROM_PF=$!
```

**Prerequisite 2 - warm up both services.** The check compares instances
present in both snapshots. A service that has never reported has no series
in the baseline, and its first appearance would be indistinguishable from a
restart. So send one authorized and one denied call to *each* service before
taking the baseline:

```bash
KC="--keycloak-url http://localhost:8080 --client-id deployment-agent \
    --client-secret deployment-agent-secret"

for S in with-auth scope-violation; do
  python3 agent/agent.py --target http://localhost:9091 --scenario $S $KC
  python3 agent/mcp_llm_agent.py --mcp-url http://localhost:8001 \
    --scenario $S --model qwen2.5:1.5b $KC
done

sleep 15   # the exporter pushes every 5s; give Prometheus time to scrape
```

**Now take the baseline, repeat the sequence, and verify.** Do not restart
any pod between the two snapshots:

```bash
python3 tests/verify_metrics.py snapshot /tmp/before.json

for S in with-auth scope-violation; do
  python3 agent/agent.py --target http://localhost:9091 --scenario $S $KC
  python3 agent/mcp_llm_agent.py --mcp-url http://localhost:8001 \
    --scenario $S --model qwen2.5:1.5b $KC
done

sleep 15
python3 tests/verify_metrics.py snapshot /tmp/after.json
python3 tests/verify_metrics.py verify /tmp/before.json /tmp/after.json
```

`verify` exits 0 only when each service keeps the same instance across both
snapshots *and* every expected counter advanced - authorized and denied on
each service, plus a scope violation on each. Empty snapshots, a missing
warm-up, a pod restart and a pair that brackets no traffic all fail with a
message naming which one it was.

Use `compare` instead of `verify` to print the same table without enforcing
anything.

## Step 6: Explore Prometheus Directly (Optional)

If you already opened this forward for the verification step above,
reuse it and skip straight to the queries - running the command twice just
reports `address already in use`. Otherwise:

```bash
kubectl -n monitoring port-forward svc/prometheus 9191:9090 &
PROM_PF=$!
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

The metrics pipeline is: **Autoinstrumented app (traces) -> OTLP -> OTel
Collector (spanmetrics) -> Prometheus -> Grafana**, with traces also
forwarded to Jaeger. Auth counters are derived from span attributes, not
from in-app metric exporters.

## Disabling OpenTelemetry

To return to the base demo (no monitoring overhead), rebuild and redeploy
from the plain Containerfiles (no `opentelemetry-instrument`):

```bash
podman build -t localhost/target-api:latest -f target-api/Containerfile target-api/
podman build -t localhost/mcp-server:latest -f mcp-server/Containerfile mcp-server/
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/target-api:latest --name kubecon-demo
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/mcp-server:latest --name kubecon-demo
kubectl -n target-api rollout restart deployment/target-api-secured
kubectl -n mcp-server rollout restart deployment/mcp-server-secured
```

## Cleanup

Remove the monitoring stack (does not affect the main demo):

```bash
kubectl delete -f monitoring/k8s-manifests.yaml
```

Kill port-forward processes:

```bash
kill $GRAFANA_PF 2>/dev/null   # Grafana
kill $PROM_PF 2>/dev/null   # Prometheus (if opened)
```

## CNCF Projects Used in This Extension

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) -
  Observability framework for metrics, traces, and logs
- [Prometheus](https://prometheus.io/) (CNCF Graduated) -
  Monitoring and alerting toolkit with time-series database
