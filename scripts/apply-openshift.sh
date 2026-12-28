#!/bin/bash
# Apply OpenShift lab workloads via kustomize overlays.
# Realm/clients: apps/keycloak/setup-realm.sh (Admin API), not KeycloakRealmImport.
#
# Prerequisites (see README → OpenShift):
#   1. Build and push images to a registry the cluster can pull
#   2. Remap images in deploy/overlays/openshift/kustomization.yaml
#      (kustomize edit set image … or edit the images: block by hand)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OVERLAY="$ROOT/deploy/overlays/openshift"
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }

command -v oc >/dev/null || die "oc is required"
oc whoami >/dev/null || die "oc is not authenticated"

if [[ -z "${CLUSTER_DOMAIN:-}" ]]; then
  CLUSTER_DOMAIN="$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}' 2>/dev/null || true)"
fi
[[ -n "${CLUSTER_DOMAIN:-}" ]] || die "Could not detect cluster domain; export CLUSTER_DOMAIN"

wait_crd() {
  local crd="$1"
  local attempts="${2:-90}"
  log "Waiting for CRD ${crd}..."
  for _ in $(seq 1 "$attempts"); do
    if oc get crd "$crd" >/dev/null 2>&1; then
      oc wait --for=condition=Established "crd/${crd}" --timeout=180s
      return 0
    fi
    sleep 5
  done
  die "CRD ${crd} did not appear — check Operator Subscriptions in openshift-operators/"
}

# Optional: set images from env before building (persists in the overlay kustomization)
if [[ -n "${TARGET_API_IMAGE:-}" || -n "${MCP_SERVER_IMAGE:-}" || -n "${DEMO_UI_IMAGE:-}" ]]; then
  command -v kustomize >/dev/null || die "kustomize is required when TARGET_API_IMAGE / MCP_SERVER_IMAGE / DEMO_UI_IMAGE are set"
  pushd "$OVERLAY" >/dev/null
  [[ -n "${TARGET_API_IMAGE:-}" ]] && kustomize edit set image "localhost/target-api=${TARGET_API_IMAGE}"
  [[ -n "${MCP_SERVER_IMAGE:-}" ]] && kustomize edit set image "localhost/mcp-server=${MCP_SERVER_IMAGE}"
  [[ -n "${DEMO_UI_IMAGE:-}" ]] && kustomize edit set image "localhost/demo-ui=${DEMO_UI_IMAGE}"
  popd >/dev/null
  log "Updated overlay images from environment"
fi

# Refuse to apply if workloads would still pull localhost/* (cluster cannot)
BUILT="$(oc kustomize "$OVERLAY" 2>/dev/null || kubectl kustomize "$OVERLAY")"
if printf '%s' "$BUILT" | grep -qE 'image: localhost/(target-api|mcp-server|demo-ui)'; then
  die "Overlay still references localhost/{target-api,mcp-server,demo-ui}.
Build and push images, then remap them, for example:

  export TARGET_API_IMAGE=quay.io/YOUR_ORG/target-api:latest
  export MCP_SERVER_IMAGE=quay.io/YOUR_ORG/mcp-server:latest
  export DEMO_UI_IMAGE=quay.io/YOUR_ORG/demo-ui:latest
  podman build -t \"\$TARGET_API_IMAGE\" -f apps/target-api/Containerfile apps/target-api
  podman build -t \"\$MCP_SERVER_IMAGE\" -f apps/mcp-server/Containerfile apps/mcp-server
  podman build -t \"\$DEMO_UI_IMAGE\" -f apps/demo-ui/Containerfile .
  podman push \"\$TARGET_API_IMAGE\" \"\$MCP_SERVER_IMAGE\" \"\$DEMO_UI_IMAGE\"
  cd deploy/overlays/openshift
  kustomize edit set image localhost/target-api=\$TARGET_API_IMAGE
  kustomize edit set image localhost/mcp-server=\$MCP_SERVER_IMAGE
  kustomize edit set image localhost/demo-ui=\$DEMO_UI_IMAGE
  cd -
  bash scripts/apply-openshift.sh

Or pass the same env vars into this script so it runs kustomize edit for you."
fi

log "Cluster domain: ${CLUSTER_DOMAIN}"

log "Applying OpenShift Operators..."
oc apply -k "$ROOT/openshift-operators/rhbk"
oc apply -k "$ROOT/openshift-operators/opentelemetry"
oc apply -k "$ROOT/openshift-operators/tempo"
oc apply -k "$ROOT/openshift-operators/coo"

wait_crd keycloaks.k8s.keycloak.org
wait_crd opentelemetrycollectors.opentelemetry.io
wait_crd instrumentations.opentelemetry.io
if oc get crd uiplugins.observability.openshift.io >/dev/null 2>&1; then
  oc wait --for=condition=Established crd/uiplugins.observability.openshift.io --timeout=60s || true
fi

# Instrumentation CRs must exist before the workload pods are admitted,
# otherwise the operator webhook has nothing to inject. Create the namespaces,
# wait until the webhook answers a server-side dry run, then create them.
oc apply -k "$ROOT/deploy/base/namespaces"
webhook_ready=""
for _ in $(seq 1 60); do
  if oc apply --dry-run=server -f "$ROOT/deploy/base/agent-demo/target-api/instrumentation.yml" >/dev/null 2>&1; then
    webhook_ready=1; break
  fi
  sleep 5
done
[[ -n "$webhook_ready" ]] || die "OpenTelemetry Operator webhook did not become ready"
oc apply -f "$ROOT/deploy/base/agent-demo/target-api/instrumentation.yml" \
  -f "$ROOT/deploy/base/mcp-server/mcp-server/instrumentation.yml"

log "Building overlay from ${OVERLAY} (domain → ${CLUSTER_DOMAIN})..."
# Build in-place so ../../base resolves; substitute Route hostnames on the stream.
printf '%s' "$BUILT" \
  | sed "s/apps\\.example\\.com/${CLUSTER_DOMAIN}/g" \
  | oc apply -f -

log "Waiting for Keycloak CR..."
oc -n keycloak wait --for=condition=Ready keycloak/keycloak --timeout=300s 2>/dev/null \
  || oc -n keycloak get keycloak keycloak || true

log "Configuring realm..."
export CLUSTER_DOMAIN
export KEYCLOAK_URL="${KEYCLOAK_URL:-https://keycloak-keycloak.${CLUSTER_DOMAIN}}"
bash "$ROOT/apps/keycloak/setup-realm.sh"

log "Done."
log "Demo UI: oc -n agent-demo get route demo-ui -o jsonpath='https://{.spec.host}{\"\\n\"}'"
log "Then continue in the browser: EXERCISE.md"
