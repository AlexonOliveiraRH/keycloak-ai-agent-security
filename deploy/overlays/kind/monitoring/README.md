# kind monitoring UIs

Prometheus and Tempo Deployments are shared in `deploy/base/agent-demo/`.

This overlay adds:

- **Grafana** (`grafana` Service :3000) — datasources → agent-demo Prometheus/Tempo
- **Perses** (`perses` Service :8080) — provisioned dashboard against Prometheus

OpenShift does not use these Deployments; it uses COO (`UIPlugin`) and
`deploy/overlays/openshift/observability/perses*` CRs instead.

```bash
kubectl -n agent-demo port-forward svc/grafana 3000:3000
kubectl -n agent-demo port-forward svc/perses 8080:8080
```
