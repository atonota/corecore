#!/usr/bin/env bash
# Manages the theme test environment. Owned by the kimlik-tema work stream.
# Usage: theme-dev.sh up | build | sync | tunnel | tunnel-close | down | env
#   up    Starts the containers with the existing image. Waits until Keycloak is ready.
#   build Builds the image. The disk is short of space, so run it only when the image is missing.
#   sync  Copies the theme files into the running container. No rebuild is needed.
#         "sync login", "sync email", "sync account" or "sync common" copies only that part.
#   tunnel Brings the Keycloak and Mailpit ports to this computer over an ssh tunnel.
#   tunnel-close Closes the tunnel.
#   down  Closes the tunnel and the containers. Does not delete volumes.
#   env   Creates the .env file and prints its path.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
theme="$(cd "$here/.." && pwd)"
env_file="$here/.env"
# The shared "factory" disk is nearly full (AGENTS.md, "Disk dar").
# FS_COLIMA_PROFILE=default starts the environment in the "colima" profile instead.
if [[ "${FS_COLIMA_PROFILE:-factory}" == "default" ]]; then
  export DOCKER_CONTEXT="${DOCKER_CONTEXT:-colima}"
  lima_name="${COLIMA_LIMA_NAME:-colima}"
else
  export DOCKER_CONTEXT="${DOCKER_CONTEXT:-colima-factory}"
  lima_name="${COLIMA_LIMA_NAME:-colima-factory}"
fi

# Prints the value of one variable from the .env file.
env_value() {
  sed -n "s/^$1=//p" "$env_file" | head -n 1
}

# Creates one random value. Stops the script when the generator fails or prints nothing usable.
# The value goes into the named variable. It is never printed.
random_value() {
  local __target="$1" __value
  if ! __value="$(openssl rand -hex 16)" || [[ ! "$__value" =~ ^[0-9a-f]{32}$ ]]; then
    echo "Could not create a random test value. The settings file was not changed." >&2
    exit 1
  fi
  printf -v "$__target" '%s' "$__value"
}

# Replaces the .env file in one step. The new content is complete before the old file is touched.
replace_env() {
  local tmp
  umask 077
  tmp="$(mktemp "$here/.env.XXXXXX")"
  if ! printf '%s\n' "$1" > "$tmp" || ! mv -f "$tmp" "$env_file"; then
    rm -f "$tmp"
    echo "Could not write the settings file." >&2
    exit 1
  fi
}

# Login theme of the test realm. Only the two known theme names are accepted.
login_theme() {
  local value="${IDENTITY_LOGIN_THEME:-identity}"
  case "$value" in
    identity | atonota) printf '%s' "$value" ;;
    *)
      echo "IDENTITY_LOGIN_THEME must be identity or atonota." >&2
      exit 2
      ;;
  esac
}

# Writes the .env file. Every start of the environment gets new secrets for the made-up test users.
# All random values are created and checked first. The file changes only when every value exists.
write_env() {
  local test_password test_totp_secret admin_password content theme
  theme="$(login_theme)"
  random_value test_password
  random_value test_totp_secret
  if [[ -f "$env_file" ]]; then
    content="$(grep -v -E '^(IDENTITY_TEST_(PASSWORD|TOTP_SECRET)|IDENTITY_LOGIN_THEME)=' "$env_file" || true)"
    if ! grep -q '^IDENTITY_BRAND_NAME=' <<< "$content"; then
      content+=$'\n'"IDENTITY_BRAND_NAME=Sample Brand"
    fi
    if ! grep -q '^IDENTITY_ACCOUNT_DELETION_URL=' <<< "$content"; then
      content+=$'\n'"IDENTITY_ACCOUNT_DELETION_URL=http://press.localhost:$(( $(env_value KC_PORT) + 3 ))/account/delete"
    fi
  else
    local base="${PANE_PORT:-3950}"
    random_value admin_password
    content="KC_PORT=$base
KC_PUBLIC_URL=http://localhost:$base
MAILPIT_UI_PORT=$((base + 1))
KC_BOOTSTRAP_ADMIN_USERNAME=theme-admin
KC_BOOTSTRAP_ADMIN_PASSWORD=$admin_password
IDENTITY_BRAND_NAME=Sample Brand
IDENTITY_ACCOUNT_DELETION_URL=http://press.localhost:$((base + 3))/account/delete"
  fi
  content+=$'\n'"IDENTITY_LOGIN_THEME=$theme"
  content+=$'\n'"IDENTITY_TEST_PASSWORD=$test_password"
  content+=$'\n'"IDENTITY_TEST_TOTP_SECRET=$test_totp_secret"
  replace_env "$content"
}

# Makes sure the .env file exists without changing the secrets of a running environment.
ensure_env_file() {
  if [[ ! -f "$env_file" ]]; then
    write_env
  fi
}

compose() { docker compose --env-file "$env_file" -f "$here/compose.yaml" "$@"; }

# Selects the login theme of the test realm (AJA-4507). The realm file keeps the current theme "identity".
# The admin tool in the container sets the theme of every realm except master after every start.
# A running container keeps its realms, so the theme is set in both directions, also back to "identity".
# The admin password stays in the container environment. It is not written to the command line of this computer.
select_login_theme() {
  local theme cid
  theme="$(env_value IDENTITY_LOGIN_THEME)"
  cid="$(compose ps -q keycloak)"
  # shellcheck disable=SC2016 # The variables expand in the container, not here.
  docker exec "$cid" bash -c '
    set -euo pipefail
    kcadm=/opt/keycloak/bin/kcadm.sh
    $kcadm config credentials --config /tmp/kcadm.config --server "http://127.0.0.1:$KC_HTTP_PORT" \
      --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null
    # The tests create more realms through the API. A running container keeps them, so they change too.
    for realm in $($kcadm get realms --config /tmp/kcadm.config --fields realm --format csv --noquotes); do
      if [[ "$realm" != "master" ]]; then
        $kcadm update "realms/$realm" --config /tmp/kcadm.config -s "loginTheme=$1"
      fi
    done
    rm -f /tmp/kcadm.config
  ' select-theme "$theme"
  echo "The test realms use the login theme $theme."
}

tunnel_pid="$here/.tunnel.pid"

tunnel_open() {
  # The port forwarding of the colima-factory profile is broken. New ports do not open on this computer.
  # This function opens a separate ssh connection to the virtual machine. It does not touch Colima's own connection.
  # The .env file is read value by value. It is not sourced, because a value may contain spaces.
  local KC_PORT MAILPIT_UI_PORT KC_PUBLIC_URL
  KC_PORT="$(env_value KC_PORT)"
  MAILPIT_UI_PORT="$(env_value MAILPIT_UI_PORT)"
  KC_PUBLIC_URL="$(env_value KC_PUBLIC_URL)"
  local ssh_conf="$HOME/.colima/_lima/$lima_name/ssh.config"
  if [[ ! -f "$ssh_conf" ]]; then
    echo "Colima ssh config is missing: $ssh_conf" >&2
    exit 1
  fi
  if [[ -f "$tunnel_pid" ]] && kill -0 "$(cat "$tunnel_pid")" 2>/dev/null; then
    echo "The tunnel is already open."
    return
  fi
  local port key
  port="$(awk '/^ *Port /{print $2; exit}' "$ssh_conf")"
  key="$(awk '/^ *IdentityFile /{gsub(/"/,"",$2); print $2; exit}' "$ssh_conf")"
  ssh -F /dev/null -o IdentityFile="$key" -o IdentitiesOnly=yes -o BatchMode=yes \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o NoHostAuthenticationForLocalhost=yes \
    -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -S none -N \
    -L "127.0.0.1:$KC_PORT:127.0.0.1:$KC_PORT" -L "127.0.0.1:$MAILPIT_UI_PORT:127.0.0.1:$MAILPIT_UI_PORT" \
    -p "$port" 127.0.0.1 </dev/null >/dev/null 2>&1 &
  echo $! > "$tunnel_pid"
  sleep 2
  if ! kill -0 "$(cat "$tunnel_pid")" 2>/dev/null; then
    rm -f "$tunnel_pid"
    echo "The tunnel could not be opened." >&2
    exit 1
  fi
  echo "The tunnel is open: $KC_PUBLIC_URL and http://127.0.0.1:$MAILPIT_UI_PORT"
}

tunnel_close() {
  if [[ -f "$tunnel_pid" ]]; then
    # The number may have passed to another process. Only an ssh process is stopped.
    local pid
    pid="$(cat "$tunnel_pid")"
    if ps -p "$pid" -o comm= 2>/dev/null | grep -q ssh; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$tunnel_pid"
  fi
}

case "${1:-}" in
  env)
    ensure_env_file
    echo "$env_file"
    ;;
  up)
    # A start writes new secrets for the made-up test users.
    write_env
    # The image is reused when it exists. Building needs disk space, so it is a separate, explicit command.
    compose up -d --no-build --wait
    select_login_theme
    ;;
  build)
    ensure_env_file
    compose build
    ;;
  sync)
    ensure_env_file
    cid="$(compose ps -q keycloak)"
    # The second value copies only one part: sync login or sync email.
    case "${2:-}" in
      "" | login | email | account | common) ;;
      *)
        echo "Only login, email, account or common can be copied." >&2
        exit 2
        ;;
    esac
    parts=(login email account common)
    if [[ -n "${2:-}" ]]; then parts=("$2"); fi
    for part in "${parts[@]}"; do
      docker exec -u 0 "$cid" rm -rf "/opt/keycloak/themes/identity/$part"
      source="$theme/$part"
      # AJA-4511: the email theme lives in the Keycloakify archive source.
      if [[ "$part" == email ]]; then source="$theme/../../keycloakify/src/email"; fi
      docker cp "$source" "$cid:/opt/keycloak/themes/identity/$part"
    done
    ;;
  tunnel)
    ensure_env_file
    tunnel_open
    ;;
  tunnel-close)
    tunnel_close
    ;;
  down)
    ensure_env_file
    tunnel_close
    compose down
    ;;
  *)
    echo "Usage: theme-dev.sh up | build | sync | tunnel | tunnel-close | down | env" >&2
    exit 2
    ;;
esac
