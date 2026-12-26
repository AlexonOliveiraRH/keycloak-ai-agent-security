#!/bin/bash
# Remove lab workloads (does not uninstall Operators).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="app.kubernetes.io/created-by=agent-security-demo"
CTX="${KUBE_CONTEXT:-}"
KUBECTL=(kubectl)
[[ -n "$CTX" ]] && KUBECTL=(kubectl --context "$CTX")
command -v oc >/dev/null 2>&1 && [[ -z "$CTX" ]] && KUBECTL=(oc)

echo "This deletes namespaces agent-demo, mcp-server, llm-serving, keycloak"
echo "and any remaining objects labeled ${LABEL}."
echo "Operators are left installed. Press Ctrl+C to cancel, or Enter to continue..."
read -r

for ns in agent-demo mcp-server llm-serving keycloak; do
  "${KUBECTL[@]}" delete namespace "$ns" --ignore-not-found --wait=false
done

# Best-effort: cluster-scoped lab objects (UIPlugin, etc.)
"${KUBECTL[@]}" delete uiplugin monitoring --ignore-not-found 2>/dev/null || true

echo "Cleanup requested. Watch: ${KUBECTL[*]} get ns"
echo "Inventory reference: $ROOT/deploy/lab-objects.yml"
