# kind monitoring UIs

Prometheus, Tempo and the OpenTelemetry Collector are shared in `deploy/base/agent-demo/`.

This overlay adds:

- **Grafana** (`grafana` Service :3000) - datasources for the agent-demo Prometheus and Tempo, and the authorization dashboard
- **Perses** (`perses` Service :8080) - provisioned dashboards (authorization metrics and a trace search) against the same Prometheus and Tempo

Host ports 8080, 9090 and 8000 are mapped to the node by `kind-setup/kind-config.yaml`, so forward Perses to another port:

```bash
kubectl -n agent-demo port-forward svc/grafana 3000:3000
kubectl -n agent-demo port-forward svc/perses 18081:8080
```

See [docs/guide-monitoring.md](../../../../docs/guide-monitoring.md) for what to open and look at.
