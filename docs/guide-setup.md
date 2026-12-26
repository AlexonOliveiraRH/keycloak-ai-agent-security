# Setup guide

Run commands from the `agent-security-lab` repository root. Use a nonproduction cluster: this lab creates an intentionally unprotected endpoint and uses public demonstration credentials.

Primary paths are in [README.md](../README.md). This guide adds detail for OpenShift.

## 1. Cluster context

```bash
oc config current-context
oc whoami
```

Install Operators once:

```bash
oc apply -k openshift-operators
```

- RHBK Operator (watching `keycloak`)
- Red Hat build of OpenTelemetry
- Tempo Operator (optional if using the lab Tempo Deployment)
- Cluster Observability Operator (Perses / Monitoring UIPlugin)

```bash
oc get crd keycloaks.k8s.keycloak.org
oc get crd opentelemetrycollectors.opentelemetry.io
oc get crd uiplugins.observability.openshift.io persesdashboards.perses.dev
```

## 2. Build, push, and remap images

See **OpenShift** in [README.md](../README.md): build and `podman push` to a registry the cluster can pull, then `kustomize edit set image` (or set `TARGET_API_IMAGE` / `MCP_SERVER_IMAGE` / `DEMO_UI_IMAGE` and let `apply-openshift.sh` edit the overlay).

## 3. Apply workloads

```bash
bash scripts/apply-openshift.sh
```

Builds the overlay from `deploy/overlays/openshift` in place (so `../../base` resolves), substitutes `apps.example.com` with the cluster domain, applies the stream, and runs `apps/keycloak/setup-realm.sh`. It exits early if images are still `localhost/…`.

## 4. kind

See [kind-setup/README.md](../kind-setup/README.md).

## 5. Cleanup

Delete namespaces or individual kustomize roots as needed. Operators are left installed.
