#!/bin/bash
# Apply all OpenShift lab workloads (Keycloak CR, realm import, apps, monitoring).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/apply-workloads.sh" "$@"
