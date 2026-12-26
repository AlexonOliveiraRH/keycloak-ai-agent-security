#!/bin/bash
# Apply OpenShift lab workloads via kustomize overlays.
# Realm/clients: apps/apps/keycloak/setup-realm.sh (Admin API), not KeycloakRealmImport.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
log() { printf '%s\n' "$*"; }

command -v oc >/dev/null || die "oc is required"
oc whoami >/dev/null || die "oc is not authenticated"

if [[ -z "${CLUSTER_DOMAIN:-}" ]]; then
  CLUSTER_DOMAIN="$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}' 2>/dev/null || true)"
fi
[[ -n "${CLUSTER_DOMAIN:-}" ]] || die "Could not detect cluster domain; export CLUSTER_DOMAIN"

OVERLAY="$ROOT/deploy/overlays/openshift"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

# Materialize overlay with cluster domain substituted for apps.example.com
cp -a "$OVERLAY/." "$WORKDIR/"
find "$WORKDIR" -type f \( -name '*.yml' -o -name '*.yaml' \) -print0 \
  | xargs -0 sed -i "s/apps\\.example\\.com/${CLUSTER_DOMAIN}/g"

log "Cluster domain: ${CLUSTER_DOMAIN}"
log "Applying openshift-operators (if not already installed)..."
oc apply -k "$ROOT/openshift-operators" || true

require_crd() {
  local crd="$1" label="$2"
  oc get crd "$crd" >/dev/null 2>&1 || die "Missing CRD ${crd}; install ${label} first (oc apply -k openshift-operators)"
}
require_crd keycloaks.k8s.keycloak.org "Red Hat build of Keycloak"
require_crd opentelemetrycollectors.opentelemetry.io "Red Hat build of OpenTelemetry"

log "Applying OpenShift overlay (images remapped in kustomization.yaml)..."
log "  Override images: cd deploy/overlays/openshift && kustomize edit set image localhost/target-api=quay.io/YOU/target-api:tag"
oc apply -k "$WORKDIR"

log "Configuring realm..."
export CLUSTER_DOMAIN
export KEYCLOAK_URL="${KEYCLOAK_URL:-https://keycloak-keycloak.${CLUSTER_DOMAIN}}"
bash "$ROOT/apps/apps/keycloak/setup-realm.sh"

log "Done."
