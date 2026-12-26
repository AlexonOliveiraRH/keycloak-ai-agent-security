#!/bin/bash
# Build lab images and load them into the kind cluster (localhost/* tags).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLUSTER="${KIND_CLUSTER_NAME:-kubecon-demo}"

build_and_load() {
  local name="$1" context="$2" file="$3"
  local image="localhost/${name}:latest"
  echo "Building ${image}..."
  podman build -t "$image" -f "$file" "$context"
  echo "Loading ${image} into kind/${CLUSTER}..."
  # kind load expects docker; podman may need save|load
  if command -v kind >/dev/null; then
    if podman image exists "$image" 2>/dev/null; then
      podman save "$image" | kind load image-archive /dev/stdin --name "$CLUSTER"
    else
      kind load docker-image "$image" --name "$CLUSTER"
    fi
  else
    echo "kind CLI not found; image built only: $image" >&2
  fi
}

build_and_load target-api "$ROOT/apps/target-api" "$ROOT/apps/target-api/Containerfile"
build_and_load mcp-server "$ROOT/apps/mcp-server" "$ROOT/apps/mcp-server/Containerfile"
build_and_load demo-ui "$ROOT" "$ROOT/apps/demo-ui/Containerfile"

echo "Images loaded: localhost/{target-api,mcp-server,demo-ui}:latest"
