# OpenShift Operators

OLM Subscriptions for the lab. Apply once as cluster-admin:

```bash
oc apply -k .
```

| Folder | Operator |
|--------|----------|
| `rhbk/` | Red Hat build of Keycloak (namespace `keycloak`) |
| `opentelemetry/` | Red Hat build of OpenTelemetry |
| `tempo/` | Tempo Operator |
| `coo/` | Cluster Observability Operator |

Each folder has `namespace.yml`, `operatorgroup.yml`, and `subscription.yml` so you can apply one operator without the others:

```bash
oc apply -k rhbk
```
