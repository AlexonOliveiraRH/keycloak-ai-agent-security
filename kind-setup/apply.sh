#!/bin/bash
# Install kind operators (ordered), apply the kind overlay, configure the agents realm.
set -euo pipefail
export KIND_EXPERIMENTAL_PROVIDER=podman
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CTX="${KUBE_CONTEXT:-kind-kubecon-demo}"
KUBECTL=(kubectl --context "$CTX")
PF_PID=""

log() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

cleanup() {
  if [[ -n "${PF_PID}" ]] && kill -0 "$PF_PID" 2>/dev/null; then
    kill "$PF_PID" 2>/dev/null || true
    wait "$PF_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

wait_crd() {
  local crd="$1"
  local attempts="${2:-60}"
  log "Waiting for CRD ${crd}..."
  for _ in $(seq 1 "$attempts"); do
    if "${KUBECTL[@]}" get crd "$crd" >/dev/null 2>&1; then
      "${KUBECTL[@]}" wait --for=condition=Established "crd/${crd}" --timeout=120s
      return 0
    fi
    sleep 2
  done
  die "CRD ${crd} did not appear"
}

wait_deploy() {
  local ns="$1" name="$2" timeout="${3:-180s}"
  log "Waiting for deploy/${name} in ${ns}..."
  "${KUBECTL[@]}" -n "$ns" rollout status "deploy/${name}" --timeout="$timeout"
}

wait_http() {
  local url="$1" attempts="${2:-60}"
  log "Waiting for HTTP 200 from ${url}..."
  for _ in $(seq 1 "$attempts"); do
    code="$(curl -sS -o /dev/null -w '%{http_code}' --connect-timeout 2 "$url" 2>/dev/null || true)"
    if [[ "$code" == "200" ]]; then
      return 0
    fi
    sleep 2
  done
  die "Timed out waiting for ${url}"
}

# --- 1. cert-manager ---
log "Applying cert-manager..."
"${KUBECTL[@]}" apply -k "$ROOT/operators/cert-manager"

wait_crd certificates.cert-manager.io
wait_crd issuers.cert-manager.io
wait_crd clusterissuers.cert-manager.io

wait_deploy cert-manager cert-manager
wait_deploy cert-manager cert-manager-webhook
wait_deploy cert-manager cert-manager-cainjector
sleep 5

# --- 2. OpenTelemetry Operator ---
log "Applying OpenTelemetry Operator..."
"${KUBECTL[@]}" apply -k "$ROOT/operators/opentelemetry"

wait_crd opentelemetrycollectors.opentelemetry.io
wait_crd instrumentations.opentelemetry.io

if "${KUBECTL[@]}" -n opentelemetry-operator-system get deploy opentelemetry-operator-controller-manager >/dev/null 2>&1; then
  wait_deploy opentelemetry-operator-system opentelemetry-operator-controller-manager
fi

# The controller Deployment can report Available before its admission webhook
# accepts connections. Create the namespaces, then retry a server-side dry run
# of an Instrumentation until the webhook answers, and create the
# Instrumentation CRs before any workload so the first pods get injected.
"${KUBECTL[@]}" apply -k "$ROOT/deploy/base/namespaces"
log "Waiting for the OpenTelemetry Operator webhook..."
webhook_ready=""
for _ in $(seq 1 60); do
  if "${KUBECTL[@]}" apply --dry-run=server -f "$ROOT/deploy/base/agent-demo/target-api/instrumentation.yml" >/dev/null 2>&1; then
    webhook_ready=1; break
  fi
  sleep 2
done
[[ -n "$webhook_ready" ]] || die "OpenTelemetry Operator webhook did not become ready"
"${KUBECTL[@]}" apply -f "$ROOT/deploy/base/agent-demo/target-api/instrumentation.yml" \
  -f "$ROOT/deploy/base/mcp-server/mcp-server/instrumentation.yml"

# --- 3. Workloads ---
log "Applying deploy/overlays/kind..."
"${KUBECTL[@]}" apply -k "$ROOT/deploy/overlays/kind"

# PersesDatasource / PersesDashboard CRs (same as OpenShift) when Perses operator CRDs exist.
# kind's Perses Deployment also loads Tempo + agent-traces via ConfigMap provisioning.
if "${KUBECTL[@]}" get crd persesdatasources.perses.dev >/dev/null 2>&1; then
  log "Applying shared Perses CRs (tempo datasource + agent-traces dashboard)..."
  "${KUBECTL[@]}" apply -k "$ROOT/deploy/base/agent-demo/perses-crs"
else
  log "Perses operator CRDs absent — Tempo/traces available via Perses ConfigMap provisioning"
fi

log "Waiting for Keycloak Deployment..."
wait_deploy keycloak keycloak 180s

# NodePort is often unreachable from the host with kind+podman; use port-forward.
KC_LOCAL_PORT="${KEYCLOAK_LOCAL_PORT:-18080}"
log "Port-forwarding keycloak-service → 127.0.0.1:${KC_LOCAL_PORT}..."
"${KUBECTL[@]}" -n keycloak port-forward svc/keycloak-service "${KC_LOCAL_PORT}:8080" >/tmp/keycloak-pf.log 2>&1 &
PF_PID=$!
sleep 1
kill -0 "$PF_PID" 2>/dev/null || die "port-forward failed; see /tmp/keycloak-pf.log"

wait_http "http://127.0.0.1:${KC_LOCAL_PORT}/realms/master"

log "Configuring realm via Admin API..."
export KEYCLOAK_URL="http://127.0.0.1:${KC_LOCAL_PORT}"
export ADMIN_USER="${ADMIN_USER:-admin}"
export ADMIN_PASS="${ADMIN_PASS:-admin}"
bash "$ROOT/apps/keycloak/setup-realm.sh"

log "Done. Overlay: deploy/overlays/kind"
log "Port-forward demo-ui: kubectl --context $CTX -n agent-demo port-forward svc/demo-ui 8080:8080"
