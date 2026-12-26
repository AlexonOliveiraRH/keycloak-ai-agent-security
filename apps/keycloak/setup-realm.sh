#!/bin/bash
# Configures Keycloak realm, clients, and scopes for the AI agent demo via the
# Admin REST API (same approach as keycloak-ai-agent-security).
# Do not apply realm-import CRs for this lab — use this script instead.
#
# Admin username/password are read from Secret keycloak-initial-admin unless
# ADMIN_USER / ADMIN_PASS are already set. KEYCLOAK_URL defaults to the
# OpenShift Route for the Keycloak CR.
set -euo pipefail

CLUSTER_DOMAIN="${CLUSTER_DOMAIN:-}"
if [[ -z "$CLUSTER_DOMAIN" ]] && command -v oc >/dev/null 2>&1; then
  CLUSTER_DOMAIN="$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}' 2>/dev/null || true)"
fi

if [[ -z "${KEYCLOAK_URL:-}" ]]; then
  if [[ -n "$CLUSTER_DOMAIN" ]]; then
    KEYCLOAK_URL="https://keycloak-keycloak.${CLUSTER_DOMAIN}"
  else
    KEYCLOAK_URL="http://localhost:8080"
  fi
fi

# Lab Routes use edge TLS with cluster CA — curl -k is the lab default.
CURL_TLS=()
case "$KEYCLOAK_URL" in
  https://*) CURL_TLS=(-k) ;;
esac

# Pull bootstrap admin credentials from the Operator-managed Secret when unset.
if [[ -z "${ADMIN_USER:-}" || -z "${ADMIN_PASS:-}" ]]; then
  if ! command -v oc >/dev/null 2>&1; then
    echo "error: oc is required to read keycloak-initial-admin (or set ADMIN_USER and ADMIN_PASS)" >&2
    exit 1
  fi
  oc get secret keycloak-initial-admin -n keycloak >/dev/null 2>&1 \
    || { echo "error: Secret keycloak-initial-admin missing in namespace keycloak" >&2; exit 1; }
  if [[ -z "${ADMIN_USER:-}" ]]; then
    ADMIN_USER="$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.username}' | base64 -d)"
  fi
  if [[ -z "${ADMIN_PASS:-}" ]]; then
    ADMIN_PASS="$(oc get secret keycloak-initial-admin -n keycloak -o jsonpath='{.data.password}' | base64 -d)"
  fi
fi

echo "Configuring Keycloak at ${KEYCLOAK_URL}..."
echo "Admin user: ${ADMIN_USER}"

# Reads an HTTP status code from stdin and stops the script on failure.
# 409 is accepted so the script stays re-runnable against an existing realm.
check_code() {
  local code
  read -r code
  case "$code" in
    200|201|204) echo "  HTTP ${code}" ;;
    409)         echo "  HTTP ${code} (already exists)" ;;
    *)           echo "ERROR: request failed with HTTP ${code}" >&2; return 1 ;;
  esac
}

# Retry until Keycloak accepts password grants (rollout Ready ≠ token endpoint ready).
ADMIN_TOKEN=""
for attempt in $(seq 1 30); do
  TOKEN_BODY="$(curl -sS "${CURL_TLS[@]}" -X POST \
    "${KEYCLOAK_URL}/realms/master/protocol/openid-connect/token" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    --data-urlencode "username=${ADMIN_USER}" \
    --data-urlencode "password=${ADMIN_PASS}" \
    -d "grant_type=password" \
    -d "client_id=admin-cli" 2>/dev/null || true)"
  ADMIN_TOKEN="$(printf '%s' "$TOKEN_BODY" | python3 -c \
    "import sys,json
try:
  print(json.load(sys.stdin).get('access_token',''))
except Exception:
  print('')" 2>/dev/null || true)"
  if [[ -n "$ADMIN_TOKEN" ]]; then
    break
  fi
  echo "  waiting for admin token (attempt ${attempt}/30)..."
  sleep 2
done

if [[ -z "$ADMIN_TOKEN" ]]; then
  echo "ERROR: Failed to get admin token from ${KEYCLOAK_URL}." >&2
  echo "  Last response (truncated): ${TOKEN_BODY:0:200}" >&2
  echo "  Check reachability (kind+podman: use port-forward, not NodePort)." >&2
  exit 1
fi

echo "Admin token obtained."

echo "Creating 'agents' realm..."
curl -s "${CURL_TLS[@]}" -X POST "${KEYCLOAK_URL}/admin/realms" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "realm": "agents",
    "enabled": true,
    "displayName": "AI Agents Realm"
  }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1

for SCOPE in "deployments:read" "deployments:write" "secrets:read" "secrets:write" "audit:read"; do
  echo "Creating client scope: ${SCOPE}..."
  curl -s "${CURL_TLS[@]}" -X POST "${KEYCLOAK_URL}/admin/realms/agents/client-scopes" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -H "Content-Type: application/json" \
    -d "{
      \"name\": \"${SCOPE}\",
      \"description\": \"Allows ${SCOPE} operations\",
      \"protocol\": \"openid-connect\",
      \"attributes\": {
        \"include.in.token.scope\": \"true\",
        \"display.on.consent.screen\": \"true\"
      }
    }" -o /dev/null -w "%{http_code}\n" | check_code || exit 1
done

echo "Retrieving scope IDs..."
SCOPES_JSON=$(curl -s "${CURL_TLS[@]}" "${KEYCLOAK_URL}/admin/realms/agents/client-scopes" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}")

get_scope_id() {
  echo "$SCOPES_JSON" | python3 -c "import sys,json; scopes=json.load(sys.stdin); print(next((s['id'] for s in scopes if s['name']=='$1'), ''))"
}

DEPLOY_READ_ID=$(get_scope_id "deployments:read")
DEPLOY_WRITE_ID=$(get_scope_id "deployments:write")
SECRETS_READ_ID=$(get_scope_id "secrets:read")
SECRETS_WRITE_ID=$(get_scope_id "secrets:write")
AUDIT_READ_ID=$(get_scope_id "audit:read")

echo "Creating 'target-api' client (resource server)..."
curl -s "${CURL_TLS[@]}" -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "target-api",
    "name": "Target API Resource Server",
    "description": "Resource server that validates agent tokens via introspection",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "target-api-secret",
    "serviceAccountsEnabled": false,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect"
  }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1

echo "Creating 'deployment-agent' client (limited scope)..."
curl -s "${CURL_TLS[@]}" -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "deployment-agent",
    "name": "Deployment Agent",
    "description": "AI agent authorized for deployment operations only",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "deployment-agent-secret",
    "serviceAccountsEnabled": true,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect",
    "defaultClientScopes": [],
    "optionalClientScopes": []
  }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1

echo "Creating 'admin-agent' client (full scope)..."
curl -s "${CURL_TLS[@]}" -X POST "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "clientId": "admin-agent",
    "name": "Admin Agent",
    "description": "AI agent with full administrative access",
    "enabled": true,
    "clientAuthenticatorType": "client-secret",
    "secret": "admin-agent-secret",
    "serviceAccountsEnabled": true,
    "directAccessGrantsEnabled": false,
    "publicClient": false,
    "protocol": "openid-connect",
    "defaultClientScopes": [],
    "optionalClientScopes": []
  }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1

CLIENTS_JSON=$(curl -s "${CURL_TLS[@]}" "${KEYCLOAK_URL}/admin/realms/agents/clients" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}")

get_client_id() {
  echo "$CLIENTS_JSON" | python3 -c "import sys,json; clients=json.load(sys.stdin); print(next((c['id'] for c in clients if c['clientId']=='$1'), ''))"
}

DEPLOY_AGENT_ID=$(get_client_id "deployment-agent")
ADMIN_AGENT_ID=$(get_client_id "admin-agent")

# deployments + audit:read (MCP get_audit_log); no secrets
echo "Assigning scopes to deployment-agent..."
for SCOPE_ID in "$DEPLOY_READ_ID" "$DEPLOY_WRITE_ID" "$AUDIT_READ_ID"; do
  curl -s "${CURL_TLS[@]}" -X PUT \
    "${KEYCLOAK_URL}/admin/realms/agents/clients/${DEPLOY_AGENT_ID}/default-client-scopes/${SCOPE_ID}" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -o /dev/null -w "%{http_code}\n" | check_code || exit 1
done

echo "Assigning scopes to admin-agent..."
for SCOPE_ID in "$DEPLOY_READ_ID" "$DEPLOY_WRITE_ID" "$SECRETS_READ_ID" "$SECRETS_WRITE_ID" "$AUDIT_READ_ID"; do
  curl -s "${CURL_TLS[@]}" -X PUT \
    "${KEYCLOAK_URL}/admin/realms/agents/clients/${ADMIN_AGENT_ID}/default-client-scopes/${SCOPE_ID}" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -o /dev/null -w "%{http_code}\n" | check_code || exit 1
done

# Audience mappers: target-api (REST introspection) + target-api-mcp (MCP server).
add_audience_mappers() {
  local client_uuid="$1" label="$2"
  echo "Adding audience mappers to ${label}..."
  curl -s "${CURL_TLS[@]}" -X POST \
    "${KEYCLOAK_URL}/admin/realms/agents/clients/${client_uuid}/protocol-mappers/models" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
      "name": "target-api-audience",
      "protocol": "openid-connect",
      "protocolMapper": "oidc-audience-mapper",
      "config": {
        "included.client.audience": "target-api",
        "id.token.claim": "false",
        "access.token.claim": "true"
      }
    }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1
  curl -s "${CURL_TLS[@]}" -X POST \
    "${KEYCLOAK_URL}/admin/realms/agents/clients/${client_uuid}/protocol-mappers/models" \
    -H "Authorization: Bearer ${ADMIN_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
      "name": "mcp-audience",
      "protocol": "openid-connect",
      "protocolMapper": "oidc-audience-mapper",
      "config": {
        "included.custom.audience": "target-api-mcp",
        "id.token.claim": "false",
        "access.token.claim": "true"
      }
    }' -o /dev/null -w "%{http_code}\n" | check_code || exit 1
}

add_audience_mappers "$DEPLOY_AGENT_ID" "deployment-agent"
add_audience_mappers "$ADMIN_AGENT_ID" "admin-agent"

echo ""
echo "Verifying final state..."

# SSL context for urllib when talking to the OpenShift Route.
export KEYCLOAK_URL ADMIN_TOKEN
python3 - <<'PYEOF' || exit 1
import json, os, ssl, sys, urllib.request

base = os.environ["KEYCLOAK_URL"]
token = os.environ["ADMIN_TOKEN"]
ctx = ssl._create_unverified_context() if base.startswith("https://") else None


def get(path):
    req = urllib.request.Request(f"{base}{path}")
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
        return json.load(r)


problems = []
all_scopes = {"deployments:read", "deployments:write",
              "secrets:read", "secrets:write", "audit:read"}
secrets_scopes = {"secrets:read", "secrets:write"}

try:
    present = {s["name"] for s in get("/admin/realms/agents/client-scopes")}
    clients = {c["clientId"]: c
               for c in get("/admin/realms/agents/clients")}
except Exception as exc:
    print(f"Verification FAILED: cannot read realm 'agents' ({exc})")
    sys.exit(1)

for want in sorted(all_scopes):
    if want not in present:
        problems.append(f"client scope missing: {want}")

for want in ("target-api", "deployment-agent", "admin-agent"):
    if want not in clients:
        problems.append(f"client missing: {want}")

expected = {
    "deployment-agent": {"deployments:read", "deployments:write", "audit:read"},
    "admin-agent": set(all_scopes),
}
for client_id, want in expected.items():
    client = clients.get(client_id)
    if not client:
        continue
    cid = client["id"]
    assigned = {s["name"] for s in get(
        f"/admin/realms/agents/clients/{cid}/default-client-scopes")}
    missing = want - assigned
    over = (all_scopes & assigned) - want
    if missing:
        problems.append(f"{client_id} missing scopes: {sorted(missing)}")
    if over:
        problems.append(
            f"{client_id} granted scopes it must not have: {sorted(over)}")
    if client_id == "deployment-agent" and (secrets_scopes & assigned):
        problems.append(
            f"{client_id} must not have secrets scopes: "
            f"{sorted(secrets_scopes & assigned)}")
    mappers = {m.get("name") for m in get(
        f"/admin/realms/agents/clients/{cid}/protocol-mappers/models")}
    if "target-api-audience" not in mappers:
        problems.append(f"{client_id} missing the target-api audience mapper")
    if "mcp-audience" not in mappers:
        problems.append(f"{client_id} missing the mcp audience mapper")

if problems:
    print("Verification FAILED:")
    for item in problems:
        print(f"  - {item}")
    sys.exit(1)

print("  realm, scopes, clients and audience mappers are all present")
print("  deployment-agent has audit:read and no secrets scopes")
PYEOF

echo ""
echo "=========================================="
echo " Keycloak Setup Complete!"
echo "=========================================="
echo ""
echo "Realm: agents"
echo ""
echo "Clients:"
echo "  1. deployment-agent"
echo "     Secret: deployment-agent-secret"
echo "     Scopes: deployments:read, deployments:write, audit:read"
echo "     (CANNOT access secrets)"
echo ""
echo "  2. admin-agent"
echo "     Secret: admin-agent-secret"
echo "     Scopes: deployments:*, secrets:*, audit:read"
echo "     (full access)"
echo ""
echo "Keycloak Admin Console: ${KEYCLOAK_URL}/admin"
echo "=========================================="
