#!/bin/bash
# Build the demo-ui image with the repository root as context.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${1:-${DEMO_UI_IMAGE:-localhost/demo-ui:latest}}"
exec podman build -f "$ROOT/apps/demo-ui/Containerfile" -t "$IMAGE" "$ROOT"
