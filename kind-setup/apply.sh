#!/bin/bash
# Install kind operators, apply the kind overlay, configure the agents realm.
set -euo pipefail
export KIND_EXPERIMENTAL_PROVIDER=podman
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTX="${KUBE_CONTEXT:-kind-kubecon-demo}"
KUBECTL=(kubectl --context "$CTX")

log() { printf '%s\n' "$*"; }

log "Applying kind operators (cert-manager + OpenTelemetry Operator)..."
"${KUBECTL[@]}" apply -k "$ROOT/operators"

log "Waiting for OpenTelemetryCollector CRD..."
for i in $(seq 1 60); do
  if "${KUBECTL[@]}" get crd opentelemetrycollectors.opentelemetry.io >/dev/null 2>&1; then
    break
  fi
  sleep 5
done
"${KUBECTL[@]}" get crd opentelemetrycollectors.opentelemetry.io >/dev/null

log "Applying deploy/overlays/kind..."
"${KUBECTL[@]}" apply -k "$ROOT/deploy/overlays/kind"

log "Waiting for Keycloak..."
"${KUBECTL[@]}" -n keycloak rollout status deploy/keycloak --timeout=180s || true

log "Configuring realm via Admin API..."
export KEYCLOAK_URL="${KEYCLOAK_URL:-http://localhost:30080}"
export ADMIN_USER="${ADMIN_USER:-admin}"
export ADMIN_PASS="${ADMIN_PASS:-admin}"
bash "$ROOT/apps/apps/keycloak/setup-realm.sh"

log "Done. Overlay: deploy/overlays/kind"
log "Port-forward demo-ui: kubectl --context $CTX -n agent-demo port-forward svc/demo-ui 8080:8080"
