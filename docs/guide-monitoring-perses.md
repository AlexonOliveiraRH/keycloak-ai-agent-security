# Guide: Monitoring with Perses (Alternative to Grafana)

Alternative monitoring setup using Perses instead of Grafana for
dashboard visualization. Same Operator + Tempo + Prometheus pipeline,
different dashboard UI.

> **This is Option 2.** If you prefer Grafana, follow
> [guide-monitoring.md](guide-monitoring.md) instead. Do not deploy
> both `k8s-manifests.yaml` and `k8s-manifests-perses.yaml` at the same
> time — they share the `monitoring` namespace (Tempo, Prometheus).

> **Prerequisites:** Complete the [main demo setup](../README.md#step-by-step-setup)
> and run at least one agent guide before proceeding.

## Why Perses?

[Perses](https://perses.dev/) is a CNCF Sandbox project for
dashboarding as code with native Prometheus support.

| Aspect | Grafana (Option 1) | Perses (Option 2) |
|---|---|---|
| CNCF Status | CNCF Landscape | CNCF Sandbox |
| Dashboard format | JSON (Grafana-specific) | Open specification (JSON/YAML) |
| Authentication | admin/admin | None (open access) |
| Resource footprint | Larger | Lighter |
| Traces UI | Grafana Explore → Tempo | Tempo HTTP API / port-forward (Perses is metrics-focused here) |

## Overview

| Component | Purpose |
|---|---|
| cert-manager + OpenTelemetry Operator | Autoinstrumentation inject |
| `OpenTelemetryCollector` + `Instrumentation` CRs | Traces in; auth metrics via spanmetrics |
| Tempo | Trace backend |
| Prometheus | Auth counters |
| Perses | Metrics dashboards |

## Step 1: Install Operator Prerequisites

```bash
kubectl apply -f monitoring/cert-manager.yml
kubectl -n cert-manager wait --for=condition=Available deploy --all --timeout=180s

kubectl apply -f monitoring/opentelemetry-operator.yml
kubectl -n opentelemetry-operator-system rollout status deploy/opentelemetry-operator-controller-manager --timeout=180s
```

## Step 2: Deploy Tempo, Prometheus, and Perses

```bash
kubectl apply -f monitoring/k8s-manifests-perses.yaml
kubectl -n monitoring rollout status deployment/tempo --timeout=120s
kubectl -n monitoring rollout status deployment/prometheus --timeout=120s
kubectl -n monitoring rollout status deployment/perses --timeout=120s
```

## Step 3: Deploy the Collector and Instrumentation CRs

```bash
kubectl apply -f monitoring/otel-collector.yaml
kubectl apply -f monitoring/instrumentation.yaml
kubectl -n monitoring rollout status deployment/otel-collector --timeout=120s
kubectl -n mcp-server delete pod --all --wait=false
kubectl -n target-api delete pod --all --wait=false
```

The Operator injects instrumentation only when a pod is created, so the pods
started by the main demo are recreated here.

## Step 4: Ensure Apps Are Injected

```bash
kubectl apply -f target-api/manifests.yaml
kubectl apply -f mcp-server/manifests.yaml
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
kubectl -n mcp-server rollout status deployment/mcp-server-secured --timeout=60s
```

## Step 5: Open Perses and Tempo

```bash
kubectl -n monitoring port-forward svc/perses 8180:8080 &
# Dashboard: http://localhost:8180/projects/monitoring/dashboards/agent-security

kubectl -n monitoring port-forward svc/tempo 3200:3200 &
# Tempo query API on :3200
```

Generate auth traffic with the agent scenarios (same commands as the
[Grafana guide](guide-monitoring.md#step-5-open-grafana-metrics--traces)),
then confirm:

```bash
kubectl -n monitoring port-forward svc/otel-collector 8889:8889
curl -s localhost:8889/metrics | grep agent_auth_requests
```

## Cleanup

```bash
kubectl delete -f monitoring/k8s-manifests-perses.yaml
kubectl delete -f monitoring/otel-collector.yaml
kubectl delete -f monitoring/instrumentation.yaml
```

## Further Reading

- [Perses](https://perses.dev/) (CNCF Sandbox)
- [guide-monitoring.md](guide-monitoring.md) — Grafana option (same Operator + Tempo pipeline)
