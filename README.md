# AI Agent Security Lab

Merged kind + OpenShift lab. Application source lives once under `apps/`; platform differences are kustomize overlays. Original upstream repos are not modified by this tree.

## Layout

```text
apps/                  Single source: agent, target-api, mcp-server, demo-ui, apps/keycloak/setup-realm.sh
deploy/base/           Shared CRs, one file per object (namespace/family/variant/)
deploy/overlays/kind   localhost images, Keycloak Deployment, no Routes
deploy/overlays/openshift  quay.io images (overridable), Routes, RHBK Keycloak CR, Perses
operators/             kind: remote cert-manager + OpenTelemetry Operator
openshift-operators/   OLM Subscriptions (RHBK, OTel, Tempo, COO)
kind-setup/            kind cluster config, image load, apply
scripts/               OpenShift apply helper
docs/ tests/ pictures/ Copied from the OpenShift lab (no Ansible)
```

## Images

Base Deployments use `localhost/{target-api,mcp-server,demo-ui}:latest`.

OpenShift remaps in [`deploy/overlays/openshift/kustomization.yaml`](deploy/overlays/openshift/kustomization.yaml):

```bash
cd deploy/overlays/openshift
kustomize edit set image localhost/target-api=quay.io/YOU/target-api:latest
kustomize edit set image localhost/mcp-server=quay.io/YOU/mcp-server:latest
kustomize edit set image localhost/demo-ui=quay.io/YOU/demo-ui:latest
```

Build:

```bash
podman build -t localhost/target-api:latest -f apps/target-api/Containerfile apps/target-api
podman build -t localhost/mcp-server:latest -f apps/mcp-server/Containerfile apps/mcp-server
podman build -t localhost/demo-ui:latest -f apps/demo-ui/Containerfile .   # repo root context
# or: bash apps/demo-ui/build.sh localhost/demo-ui:latest
```

## kind

```bash
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --name kubecon-demo --config kind-setup/kind-config.yaml
bash kind-setup/load-images.sh
bash kind-setup/apply.sh
```

See [kind-setup/README.md](kind-setup/README.md).

## OpenShift

```bash
oc apply -k openshift-operators   # wait for CSVs / CRDs
# set quay images in deploy/overlays/openshift as above, then:
bash scripts/apply-openshift.sh   # substitutes apps.example.com → cluster domain
```

Realm/clients/scopes: `bash apps/apps/keycloak/setup-realm.sh` (Admin API). Do not use `KeycloakRealmImport`.

## Apply a single app family

```bash
kubectl apply -k deploy/base/agent-demo/target-api
kubectl apply -f deploy/base/agent-demo/demo-ui/deployment.yml
```

## Preview

```bash
kubectl kustomize deploy/overlays/kind >/tmp/kind.yaml
kubectl kustomize deploy/overlays/openshift >/tmp/ocp.yaml
```
