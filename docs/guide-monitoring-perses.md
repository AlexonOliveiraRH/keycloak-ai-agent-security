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

## Step 2: Rebuild Images with Autoinstrumentation

This step is identical to the Grafana guide. The monitoring-enabled
Containerfiles wrap the apps with `opentelemetry-instrument` (traces only;
metrics come from collector spanmetrics).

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

```bash
kubectl -n target-api rollout restart deployment/target-api-secured
kubectl -n mcp-server rollout restart deployment/mcp-server-secured
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

## Step 4: Open the Perses Dashboard

Start port-forwarding to Perses:

```bash
kubectl -n monitoring port-forward svc/perses 8180:8080 &
PERSES_PF=$!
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
- **Event Log** - Table of the counter series, one row per label
  combination rather than one row per call

Here is what the dashboard looks like after running the REST agent
(Scenarios 2 and 3) and the MCP agent (Scenarios 1-3):

![Perses Dashboard - AI Agent Security](images/perses-dashboard.png)

The dashboard shows 11 authorized requests, 4 denied (scope violations),
4 ok, and 1 unauthorized. Two services are reporting (target-api and
mcp-server) with 1 active agent (deployment-agent). The bar charts break
down requests by agent and by service.

A word on the bottom table, despite its name. The panels query
`agent_auth_requests_total`, a Prometheus counter. Each row is one
combination of labels - action, client_id, decision, service - with the
number of times that combination occurred. It is not a chronological log
of individual calls: two identical requests increment one row rather than
adding a second. For per-call records, the in-memory audit trail is the
closer analogue, and a production system would send structured events to a
log store rather than infer them from counters.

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
kubectl delete -f monitoring/k8s-manifests-perses.yaml
```

Kill port-forward processes:

```bash
kill $PERSES_PF 2>/dev/null   # Perses
kill $PROM_PF 2>/dev/null   # Prometheus (if opened)
```

## CNCF Projects Used in This Extension

- [OpenTelemetry](https://opentelemetry.io/) (CNCF Graduated) -
  Observability framework for metrics, traces, and logs
- [Prometheus](https://prometheus.io/) (CNCF Graduated) -
  Monitoring and alerting toolkit with time-series database
- [Perses](https://perses.dev/) (CNCF Sandbox) -
  Dashboard-as-code platform with native Prometheus support
