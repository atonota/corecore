#!/usr/bin/env bash
# AJA-4522: builds the "prod" image and proves that the theme archive is inside it and that no
# build tool is. Colima or Docker Engine must run. Usage: bin/check-theme-image.sh [image-tag]
set -euo pipefail
cd "$(dirname "$0")/.."
TAG="${1:-atonota-keycloak-theme-check}"
JAR=keycloak-theme-atonota.jar

docker build --target prod -t "$TAG" .
docker run --rm --entrypoint test "$TAG" -f "/opt/keycloak/providers/$JAR"
# The archive must hold no Java class (G-152). The check copies it out and lists it on the host.
WORK="$(mktemp -d)"
CONTAINER="$(docker create "$TAG")"
trap 'docker rm -f "$CONTAINER" >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT
docker cp "$CONTAINER:/opt/keycloak/providers/$JAR" "$WORK/$JAR"
if unzip -Z1 "$WORK/$JAR" | grep -q '\.class$'; then
  echo "The theme archive holds a .class file." >&2
  exit 1
fi
for tool in mvn javac node npm npx; do
  if docker run --rm --entrypoint sh "$TAG" -c "command -v $tool" >/dev/null 2>&1; then
    echo "The final image carries a build tool: $tool" >&2
    exit 1
  fi
done
echo "ok: archive present, no build tool in the final image"
