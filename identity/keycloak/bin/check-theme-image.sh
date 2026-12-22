#!/usr/bin/env bash
# AJA-4522: builds the "prod" image and proves that the theme archive is inside it and that no
# build tool is. It also runs "npm audit" for the theme on every run; that step needs the network.
# Colima or Docker Engine must run. Usage: bin/check-theme-image.sh [image-tag]
# Without a tag the "prod" image gets a tag of this run and the check removes it at exit. With a
# tag the image stays under that tag and the caller removes it; the tag should name one run.
# Docker context: DOCKER_CONTEXT if set; "default" under CI; else the Colima profile from
# FS_COLIMA_PROFILE (factory -> colima-factory, default -> colima), like dev/bin/compose.
set -euo pipefail
if [ -n "${DOCKER_CONTEXT:-}" ]; then
  CONTEXT="$DOCKER_CONTEXT"
elif [ "${CI:-}" = "true" ]; then
  CONTEXT=default
else
  case "${FS_COLIMA_PROFILE:-factory}" in
    factory) CONTEXT=colima-factory ;;
    default) CONTEXT=colima ;;
    *) echo "FS_COLIMA_PROFILE must be factory or default." >&2; exit 2 ;;
  esac
fi
docker() { command docker --context "$CONTEXT" "$@"; }
cd "$(dirname "$0")/.."
JAR=keycloak-theme-atonota.jar

WORK="$(mktemp -d)"
CONTAINER=""
THEME_TAG=""
# A fixed default tag would be shared by every run, and whoever removed it would take the image of
# a parallel check. So the default tag carries the name of this run and this run removes it.
OWN_TAG=""
if [ -n "${1:-}" ]; then
  TAG="$1"
else
  TAG="atonota-keycloak-theme-check:$(basename "$WORK")"
  OWN_TAG="$TAG"
fi
# The theme-build image holds Node, Maven and a JDK, so the check does not leave it on the disk.
# It removes only the tags of this run and never by force: Docker deletes an image when the last
# tag goes, so a parallel check of the same sources keeps the image until its own exit.
cleanup() {
  [ -z "$CONTAINER" ] || docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  [ -z "$OWN_TAG" ] || docker rmi "$OWN_TAG" >/dev/null 2>&1 || true
  [ -z "$THEME_TAG" ] || docker rmi "$THEME_TAG" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
# An interrupted check must clean up too: these turn the signal into an exit, which runs cleanup.
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
# The dependency audit runs in a container, not in a build step: a cached layer would skip it and
# an advisory published after the last build would go unseen. Any non-zero exit stops the script.
THEME_TAG="atonota-keycloak-theme-build-check:$(basename "$WORK")"
docker build --target theme-build -t "$THEME_TAG" --iidfile "$WORK/theme-image-id" .
THEME_IMAGE="$(cat "$WORK/theme-image-id")"
docker run --rm --entrypoint npm "$THEME_IMAGE" run audit
# Every later step uses the image ID of this build. A shared tag could move under a parallel run.
docker build --target prod -t "$TAG" --iidfile "$WORK/image-id" .
IMAGE="$(cat "$WORK/image-id")"
docker run --rm --entrypoint test "$IMAGE" -f "/opt/keycloak/providers/$JAR"
# The archive must hold no Java class (G-152). The check copies it out and lists it on the host.
CONTAINER="$(docker create "$IMAGE")"
docker cp "$CONTAINER:/opt/keycloak/providers/$JAR" "$WORK/$JAR"
# Read the listing first: a failed unzip must stop the script (set -e), not look like "no class".
LISTING="$(unzip -Z1 "$WORK/$JAR")"
# A here-string, not a pipe: grep -q closes a pipe at the first match and pipefail would hide it.
if grep -q '\.class$' <<<"$LISTING"; then
  echo "The theme archive holds a .class file." >&2
  exit 1
fi
# Exit 0 = tool found (fail), 1 = tool missing (good). Any other code means the check itself broke.
for tool in mvn javac node npm npx; do
  code=0
  docker run --rm --entrypoint sh "$IMAGE" -c "command -v $tool" >/dev/null 2>&1 || code=$?
  case "$code" in
    0) echo "The final image carries a build tool: $tool" >&2; exit 1 ;;
    1) ;;
    *) echo "Could not check for $tool in the final image (exit code $code)." >&2; exit 1 ;;
  esac
done
echo "ok: audit clean, archive present, no build tool in the final image"
