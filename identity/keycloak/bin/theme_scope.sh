#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Compare data only. Never execute files from the base revision.
set -euo pipefail
cd "$GITHUB_WORKSPACE"
base=$(mktemp -d)
trap 'rm -rf -- "$base"' EXIT
if [[ "$1" =~ ^[0-9a-fA-F]{40}$ ]]; then
    for file in identity/keycloak/{Dockerfile,themes/identity/test/Dockerfile,keycloakify/package.json,keycloakify/package-lock.json}; do
        mkdir -p "$base/$(dirname "$file")"
        if ! git show "$1:$file" > "$base/$file"; then
            echo 'THEME_SCOPE=full' >> "$GITHUB_ENV"
            exit 0
        fi
    done
fi
scope=$(python3 -I identity/keycloak/bin/theme_version_change.py "$base")
echo "THEME_SCOPE=$scope" >> "$GITHUB_ENV"
