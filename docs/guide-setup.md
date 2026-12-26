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

## 2. Build and publish images

```bash
export TARGET_API_IMAGE=quay.io/YOUR_ORGANIZATION/target-api:latest
export MCP_SERVER_IMAGE=quay.io/YOUR_ORGANIZATION/mcp-server:latest
export DEMO_UI_IMAGE=quay.io/YOUR_ORGANIZATION/demo-ui:latest
podman login quay.io
podman build -t "$TARGET_API_IMAGE" -f apps/target-api/Containerfile apps/target-api
podman build -t "$MCP_SERVER_IMAGE" -f apps/mcp-server/Containerfile apps/mcp-server
podman build -f apps/demo-ui/Containerfile -t "$DEMO_UI_IMAGE" .
podman push "$TARGET_API_IMAGE" "$MCP_SERVER_IMAGE" "$DEMO_UI_IMAGE"
```

Point the OpenShift overlay at your images:

```bash
cd deploy/overlays/openshift
kustomize edit set image localhost/target-api="$TARGET_API_IMAGE"
kustomize edit set image localhost/mcp-server="$MCP_SERVER_IMAGE"
kustomize edit set image localhost/demo-ui="$DEMO_UI_IMAGE"
cd -
```

## 3. Apply workloads

```bash
bash scripts/apply-openshift.sh
```

This substitutes `apps.example.com` with the cluster domain, applies `deploy/overlays/openshift`, and runs `apps/apps/keycloak/setup-realm.sh`.

## 4. kind

See [kind-setup/README.md](../kind-setup/README.md).

## 5. Cleanup

Delete namespaces or individual kustomize roots as needed. Operators are left installed.
