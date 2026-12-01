#!/usr/bin/env python3
"""Add the press-invite-preview client to an existing platform realm (AJA-3613).

Keycloak's --import-realm skips a realm that already exists. An installation made before
AJA-3546 therefore lacks the press-invite-preview client, and Press cannot get a preview token.
This command adds the client from the realm file with a human operator's Keycloak token.

- It only adds. It never deletes a client, a scope or a binding, and it never changes a secret.
- It stops before any write when an existing client or scope conflicts with the realm file.
- It can run again. When everything is in place it writes nothing.
- It prints names only, never a token or a secret.
"""

import argparse
import copy
import getpass
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings
from pathlib import Path

REALM_FILE = Path(__file__).resolve().parents[1] / "realm" / "platform-realm.json"
CLIENT_ID = "press-invite-preview"
SCOPE = "aud-identity-sync"
ADMIN_PATH = "/admin/realms/platform"
ENVIRONMENT_NAME = "ATONOTA_PRESS_INVITE_PREVIEW_SECRET"
ORIGIN = re.compile(r"(https?)://([a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?)(?::([0-9]{1,5}))?/?")
LOCAL_HOST = re.compile(r"localhost|127\.0\.0\.1|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.localhost")
# The client settings that must equal the realm file. Anything else is Keycloak's own default.
CONFIGURATION = (
    "protocol",
    "publicClient",
    "clientAuthenticatorType",
    "standardFlowEnabled",
    "implicitFlowEnabled",
    "directAccessGrantsEnabled",
    "serviceAccountsEnabled",
    "fullScopeAllowed",
    "consentRequired",
    "enabled",
    "redirectUris",
    "webOrigins",
)


class UpgradeError(Exception):
    """The upgrade cannot safely continue. The message never holds a secret."""


class SecretFormatError(Exception):
    """The operator entered a secret that is too short or holds invisible characters."""


def keycloak_origin(origin):
    match = ORIGIN.fullmatch(origin)
    if not match:
        raise argparse.ArgumentTypeError("Enter a Keycloak origin without a path, credentials, or wildcard.")
    scheme, host, port = match.groups()
    if scheme == "http" and not LOCAL_HOST.fullmatch(host):
        raise argparse.ArgumentTypeError("Use HTTPS. Plain HTTP is accepted only for a local Keycloak.")
    if port is not None and not 1 <= int(port) <= 65535:
        raise argparse.ArgumentTypeError("Enter a port between 1 and 65535.")
    return origin.rstrip("/")


def realm_parts():
    """The client and the audience scope description from the realm file."""
    realm = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    client = next(client for client in realm["clients"] if client["clientId"] == CLIENT_ID)
    client = copy.deepcopy(client)
    client.pop("secret")
    scope = next(scope for scope in realm["clientScopes"] if scope["name"] == SCOPE)
    return client, scope["description"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_admin_request(keycloak_url, token):
    opener = urllib.request.build_opener(NoRedirect())

    def request(method, path, *, payload=None, expected=(200,)):
        call = urllib.request.Request(
            f"{keycloak_url}{ADMIN_PATH}{path}",
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        try:
            with opener.open(call, timeout=15) as response:
                status = response.status
                if status == 200 and status in expected:
                    limit = 1 << 20
                    body = response.read(limit + 1)
                    if len(body) > limit:
                        raise UpgradeError("Keycloak returned more than 1 MiB.")
                    try:
                        return json.loads(body)
                    except ValueError:
                        # A proxy login page or an error page is HTML, not the Admin API.
                        raise UpgradeError(
                            f"Keycloak returned a reply that is not JSON for {method} "
                            f"{urllib.parse.urlsplit(path).path}. Check the Keycloak address."
                        ) from None
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        if status not in expected:
            # The path holds only names and internal IDs, never a secret.
            raise UpgradeError(f"{method} {urllib.parse.urlsplit(path).path} failed. HTTP {status}.")
        return None

    return request


def quoted(path_part):
    return urllib.parse.quote(path_part, safe="")


def find_client(request):
    query = urllib.parse.urlencode({"clientId": CLIENT_ID, "search": "false"})
    return next((client for client in request("GET", f"/clients?{query}") if client["clientId"] == CLIENT_ID), None)


def check_client(existing, client):
    """Stop when a stored client differs from the realm file in a security setting."""
    attributes = existing.get("attributes") or {}
    if any(existing.get(key) != client[key] for key in CONFIGURATION) or any(
        attributes.get(name) != wanted for name, wanted in client["attributes"].items()
    ):
        raise UpgradeError(f"Existing client {CLIENT_ID} does not match the realm file.")


def plan_bindings(request, client_path, client, scope_ids):
    """Return the missing scope bindings, or stop when a binding gives more than the realm file."""
    missing = []
    for kind, key in (("default", "defaultClientScopes"), ("optional", "optionalClientScopes")):
        bound = {scope["name"] for scope in request("GET", f"{client_path}/{kind}-client-scopes")}
        wanted = set(client[key])
        extra = bound - wanted
        if (kind == "optional" and extra) or any(name.startswith("aud-") or "admin" in name for name in extra):
            raise UpgradeError(f"Client {CLIENT_ID} has the unexpected {kind} scope {', '.join(sorted(extra))}.")
        for name in sorted(wanted - bound):
            if name not in scope_ids:
                raise UpgradeError(f"Client scope {name} is missing in Keycloak.")
            missing.append((kind, name))
    return missing


def upgrade(request, client, scope_description, ask_secret, changes):
    """Add the client and its audience binding.

    Each finished write goes into changes at once, without secrets. When a later step fails,
    the caller can still tell the operator what was already written.
    """
    scopes = {scope["name"]: scope for scope in request("GET", "/client-scopes")}
    if SCOPE not in scopes:
        raise UpgradeError(f"Client scope {SCOPE} is missing. This realm needs a full review, not this step.")
    scope_ids = {name: scope["id"] for name, scope in scopes.items()}

    existing = find_client(request)
    if existing is None:
        secret = ask_secret()
        request("POST", "/clients", payload={**client, "secret": secret}, expected=(201,))
        changes.append(f"client {CLIENT_ID}: created")
        existing = find_client(request)
        if existing is None:
            raise UpgradeError(f"Keycloak did not create the client {CLIENT_ID}.")
    check_client(existing, client)

    client_path = f"/clients/{quoted(existing['id'])}"
    for kind, name in plan_bindings(request, client_path, client, scope_ids):
        request("PUT", f"{client_path}/{kind}-client-scopes/{quoted(scope_ids[name])}", expected=(204,))
        changes.append(f"client {CLIENT_ID}: {kind} scope {name} added")

    scope = scopes[SCOPE]
    if scope.get("description") != scope_description:
        updated = {key: setting for key, setting in scope.items() if key != "protocolMappers"}
        updated["description"] = scope_description
        request("PUT", f"/client-scopes/{quoted(scope['id'])}", payload=updated, expected=(204,))
        changes.append(f"client scope {SCOPE}: description updated")
    return changes


def ask_hidden(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def ask_secret():
    secret = ask_hidden(f"{ENVIRONMENT_NAME} value for the new client: ")
    if len(secret) < 32 or not re.fullmatch(r"[\x21-\x7e]+", secret):
        raise SecretFormatError
    return secret


def report_partial(changes, code):
    """After a failure, say whether Keycloak was already changed."""
    if not changes:
        print("Nothing was changed.", file=sys.stderr)
    for change in changes:
        print(f"Already changed before the error: {change}", file=sys.stderr)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "keycloak_url", type=keycloak_origin, help="Keycloak origin, for example https://id.example.com"
    )
    parser.add_argument("--preview", action="store_true", help="Show the planned client without contacting Keycloak")
    args = parser.parse_args()

    client, scope_description = realm_parts()
    print(f"Keycloak target: {args.keycloak_url}{ADMIN_PATH}")
    print(json.dumps({"client": client, "scope": SCOPE, "scope_description": scope_description}, indent=2))
    if args.preview:
        return 0
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("The upgrade requires an interactive terminal.", file=sys.stderr)
        return 2

    confirmation = f"ADD {CLIENT_ID}"
    try:
        if input(f"Type {confirmation} to continue: ") != confirmation:
            return 2
        token = ask_hidden("Keycloak administrator access token: ")
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Upgrade cancelled.", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        print("Invalid access token format.", file=sys.stderr)
        return 2

    changes = []
    try:
        upgrade(make_admin_request(args.keycloak_url, token), client, scope_description, ask_secret, changes)
    except UpgradeError as error:
        print(error, file=sys.stderr)
        return report_partial(changes, 1)
    except SecretFormatError:
        print(f"Enter a {ENVIRONMENT_NAME} value of at least 32 visible characters.", file=sys.stderr)
        return report_partial(changes, 2)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Upgrade cancelled.", file=sys.stderr)
        return report_partial(changes, 2)
    except (OSError, ValueError, KeyError, TypeError):
        print("Keycloak request failed. Check the realm before retrying.", file=sys.stderr)
        return report_partial(changes, 1)
    for change in changes:
        print(f"Upgrade: {change}")
    print(f"Upgrade: {len(changes)} change(s).")
    print(f"Ready: {CLIENT_ID} with optional scope {SCOPE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
