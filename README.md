![Securing AI Agents on OpenShift with RHBK](pictures/agent-security-concept.jpg)

# AI Agent Security Lab

Merged kind + OpenShift lab. Application source lives once under `apps/`; platform differences are kustomize overlays. Original upstream repos are not modified by this tree.

**Exercise (browser / apps):** [EXERCISE.md](EXERCISE.md) — UI flows and screenshots.

## After deploy: browser-only exercises

Once the lab is up and the realm is configured, you do **not** need further CLI for the demo. Continue entirely in the browser with the Demo UI.

1. Open the **Demo UI** (see access below) and sign in when the browser prompts  
   (HTTP Basic — default lab user `demo` / password `demo`).
2. Pick a transport (**MCP**, **REST**, or **LLM REST**) and a scenario (**1** / **2** / **3** / **All**).
3. Click **Run demo** — live agent output, Trace ID, and verdict appear in the page.
4. Optionally paste the Trace ID into Perses / Tempo; open the metrics dashboard.

The UI is gated with an htpasswd Secret (`demo-ui-htpasswd`) so agent client secrets in the pod are not reachable anonymously. Rotate via that Secret (bcrypt: `htpasswd -nbB demo 'new-password'`).

Full UI walkthrough (flows, screenshots, expected verdicts): **[EXERCISE.md](EXERCISE.md)**.

### Open the Demo UI

**OpenShift** — use the Route (ignore TLS warnings in the UI checkbox if the router uses the cluster CA):

```bash
oc -n agent-demo get route demo-ui -o jsonpath='https://{.spec.host}{"\n"}'
```

**kind** — port-forward, then browse `http://127.0.0.1:8080`:

```bash
kubectl --context kind-kubecon-demo -n agent-demo port-forward svc/demo-ui 8080:8080
```

Optional UIs on kind (same namespace): Grafana `:3000`, Perses `:8080` via their Services. On OpenShift, use **Observe → Dashboards (Perses)** and the Trace views documented in [EXERCISE.md](EXERCISE.md).

---

## Layout

```text
apps/                  Single source: agent, target-api, mcp-server, demo-ui, keycloak/setup-realm.sh
deploy/base/           Shared CRs, one file per object (namespace/family/variant/)
deploy/overlays/kind   localhost images, Keycloak Deployment, Grafana+Perses UIs, no Routes
deploy/overlays/openshift  quay.io images (overridable), Routes, RHBK Keycloak CR, COO Perses CRs
operators/             kind: remote cert-manager + OpenTelemetry Operator
openshift-operators/   OLM Subscriptions (RHBK, OTel, Tempo, COO)
kind-setup/            kind cluster config, image load, apply
scripts/               OpenShift apply helper
docs/ tests/ pictures/ Lab docs and UI screenshots (no Ansible)
EXERCISE.md            Browser / application exercises (post-deploy)
```

## Images

Base Deployments use `localhost/{target-api,mcp-server,demo-ui}:latest` (kind loads these with `kind load`).

**OpenShift** must pull from a registry the cluster can reach. Build, push, then remap the overlay (defaults in [`deploy/overlays/openshift/kustomization.yaml`](deploy/overlays/openshift/kustomization.yaml) point at `quay.io/rhn_support_milang/…` — change them to your org).

## kind

```bash
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --name kubecon-demo --config kind-setup/kind-config.yaml
bash kind-setup/load-images.sh   # builds localhost/* and loads into kind
bash kind-setup/apply.sh
```

Then open the Demo UI (port-forward above) and follow [EXERCISE.md](EXERCISE.md).

See [kind-setup/README.md](kind-setup/README.md).

## OpenShift

### 1. Build and push images

```bash
export TARGET_API_IMAGE=quay.io/YOUR_ORG/target-api:latest
export MCP_SERVER_IMAGE=quay.io/YOUR_ORG/mcp-server:latest
export DEMO_UI_IMAGE=quay.io/YOUR_ORG/demo-ui:latest

podman login quay.io
podman build -t "$TARGET_API_IMAGE" -f apps/target-api/Containerfile apps/target-api
podman build -t "$MCP_SERVER_IMAGE" -f apps/mcp-server/Containerfile apps/mcp-server
podman build -t "$DEMO_UI_IMAGE" -f apps/demo-ui/Containerfile .    # repo-root context
podman push "$TARGET_API_IMAGE"
podman push "$MCP_SERVER_IMAGE"
podman push "$DEMO_UI_IMAGE"
```

Ensure the cluster can pull these (public repos or an image pull secret in the workload namespaces).

### 2. Remap the OpenShift overlay to your images

Either edit the `images:` block in `deploy/overlays/openshift/kustomization.yaml`, or:

```bash
cd deploy/overlays/openshift
kustomize edit set image "localhost/target-api=${TARGET_API_IMAGE}"
kustomize edit set image "localhost/mcp-server=${MCP_SERVER_IMAGE}"
kustomize edit set image "localhost/demo-ui=${DEMO_UI_IMAGE}"
cd -
```

Confirm no `localhost/` workload images remain:

```bash
oc kustomize deploy/overlays/openshift | grep -E 'image: .*(target-api|mcp-server|demo-ui)'
```

### 3. Apply operators and workloads

```bash
# Operators first (or let apply-openshift.sh do it):
oc apply -k openshift-operators

# Workloads + realm (substitutes apps.example.com → cluster domain).
# If TARGET_API_IMAGE / MCP_SERVER_IMAGE / DEMO_UI_IMAGE are still set, the
# script runs kustomize edit for you before apply.
bash scripts/apply-openshift.sh
```

`apply-openshift.sh` refuses to apply while Deployments still reference `localhost/…`. Realm setup uses `apps/keycloak/setup-realm.sh` (Admin API). Do not use `KeycloakRealmImport`.

### 4. Browser exercises

```bash
oc -n agent-demo get route demo-ui -o jsonpath='https://{.spec.host}{"\n"}'
```

Open that URL and follow [EXERCISE.md](EXERCISE.md).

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
