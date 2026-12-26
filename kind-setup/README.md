# kind setup

1. Create the cluster (optional custom config):

```bash
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --name kubecon-demo --config kind-setup/kind-config.yaml
```

2. Build and load images:

```bash
bash kind-setup/load-images.sh
```

3. Install operators + workloads + realm:

```bash
bash kind-setup/apply.sh
```

Scripts export `KIND_EXPERIMENTAL_PROVIDER=podman` for any `kind` invocations they run.

`apply.sh` installs **cert-manager** first, waits for `Certificate`/`Issuer` CRDs and webhook Deployments, then installs the **OpenTelemetry Operator**, then workloads. Prefer that over a single `kubectl apply -k operators` on a fresh cluster (that races cert-manager CRDs).

Realm setup uses `kubectl port-forward` to Keycloak (`127.0.0.1:18080` by default) because NodePort is often unreachable from the host with kind+podman.

Workloads: [`deploy/overlays/kind`](../deploy/overlays/kind). Override kube context with `KUBE_CONTEXT` (default `kind-kubecon-demo`).
