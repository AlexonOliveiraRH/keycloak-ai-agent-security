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

Realm setup uses `kubectl port-forward` to Keycloak (`127.0.0.1:18080` by default), so it does not depend on the NodePort mapping. The Admin Console and every token use the issuer `http://localhost:8080` (`KC_HOSTNAME`), so opening the console needs host port 8080 (NodePort 30080); if that mapping is unreachable on your machine, the console redirects to an address that does not answer, while the agents keep working.

Workloads: [`deploy/overlays/kind`](../deploy/overlays/kind). Override kube context with `KUBE_CONTEXT` (default `kind-kubecon-demo`).

The first start of `llm-server` downloads the model (about 2.2 GB) and verifies its checksum, so it can take several minutes after `apply.sh` returns:

```bash
kubectl -n llm-serving rollout status deploy/llm-server --timeout=900s
```

## Open the Demo UI

Host port 8080 is already mapped to Keycloak by `kind-config.yaml`, so forward the Demo UI to another port:

```bash
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080
```

Open <http://127.0.0.1:18088> and log in with `demo` / `demo`. Then follow the [demo guide](../docs/guide-demo.md) or [EXERCISE.md](../EXERCISE.md). Dashboards and traces are covered in the [monitoring guide](../docs/guide-monitoring.md); problems in the [troubleshooting guide](../docs/guide-troubleshooting.md).

## Cleanup

```bash
KIND_EXPERIMENTAL_PROVIDER=podman kind delete cluster --name kubecon-demo
```

This removes the cluster and everything in it, including the downloaded model. Images built by `load-images.sh` stay in your local Podman storage.
