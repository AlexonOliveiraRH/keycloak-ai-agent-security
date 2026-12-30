#!/bin/bash
# Configure the agents realm via the Admin REST API (not KeycloakRealmImport).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/../apps/keycloak/setup-realm.sh" "$@"
