#!/bin/bash
# Deprecated name — use apply-openshift.sh
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/apply-openshift.sh" "$@"
