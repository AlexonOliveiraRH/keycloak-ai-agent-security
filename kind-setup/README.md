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

Operators are pulled remotely via [`operators/kustomization.yaml`](../operators/kustomization.yaml) (cert-manager + OpenTelemetry Operator). Workloads come from [`deploy/overlays/kind`](../deploy/overlays/kind) (`localhost/*` images, Deployment-based Keycloak, no Routes).

Override kube context with `KUBE_CONTEXT` (default `kind-kubecon-demo`).
