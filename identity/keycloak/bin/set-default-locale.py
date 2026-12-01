#!/usr/bin/env python3
"""Set the default locale of an existing platform realm to the realm file's value (AJA-5038).

Keycloak's --import-realm skips a realm that already exists. An installation made before
AJA-1777 therefore keeps the default locale tr, while a new installation opens in English.
This command sets the default locale from the realm file with a human operator's Keycloak token.

- It writes one realm setting, defaultLocale. It sends no other setting to Keycloak.
- It stops before any write when the realm does not offer the wanted locale. It also stops
  when the default locale is already in place but the realm does not offer it.
- It reads the realm again after the write and reports any other setting that changed.
- It says so when a write was sent and no trustworthy reply came back. The realm may have changed.
- It can run again. When the default locale is in place it writes nothing.
- It prints names only, never a token.
"""

import argparse
import getpass
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
import warnings
from pathlib import Path

REALM_FILE = Path(__file__).resolve().parents[1] / "realm" / "platform-realm.json"
SETTING = "defaultLocale"
ADMIN_PATH = "/admin/realms/platform"
ORIGIN = re.compile(r"(https?)://([a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?)(?::([0-9]{1,5}))?/?")
LOCAL_HOST = re.compile(r"localhost|127\.0\.0\.1|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.localhost")


class UpgradeError(Exception):
    """The upgrade cannot safely continue. The message never holds a secret."""


class Refused(UpgradeError):
    """Keycloak answered with a client error. It did not act on the request."""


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


def wanted_locale():
    """The default locale of a new installation, from the realm file."""
    return json.loads(REALM_FILE.read_text(encoding="utf-8"))[SETTING]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_realm_request(keycloak_url, token):
    opener = urllib.request.build_opener(NoRedirect())

    def request(method, *, payload=None, expected=200):
        call = urllib.request.Request(
            f"{keycloak_url}{ADMIN_PATH}",
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=method,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        try:
            with opener.open(call, timeout=15) as response:
                status = response.status
                if status == 200 and expected == 200:
                    limit = 1 << 20
                    body = response.read(limit + 1)
                    if len(body) > limit:
                        raise UpgradeError("Keycloak returned more than 1 MiB.")
                    try:
                        realm = json.loads(body)
                    except ValueError:
                        # A proxy login page or an error page is HTML, not the Admin API.
                        raise UpgradeError(
                            f"Keycloak returned a reply that is not JSON for {method} {ADMIN_PATH}. "
                            "Check the Keycloak address."
                        ) from None
                    if not isinstance(realm, dict):
                        raise UpgradeError(f"Keycloak returned no realm for {method} {ADMIN_PATH}.")
                    return realm
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        if status != expected:
            # A 4xx is Keycloak's own refusal. A 5xx may come from a proxy after Keycloak acted.
            kind = Refused if 400 <= status < 500 else UpgradeError
            raise kind(f"{method} {ADMIN_PATH} failed. HTTP {status}.")
        return None

    return request


def comparable(key, realm):
    """A realm setting in a form where only a real change makes a difference."""
    setting = realm.get(key)
    # Keycloak keeps the supported locales as a set, so their order carries no meaning.
    if key == "supportedLocales" and isinstance(setting, list) and all(isinstance(locale, str) for locale in setting):
        return sorted(setting)
    return setting


def upgrade(request, wanted, changes, unverified):
    """Set the default locale.

    A write that was sent stays in unverified until Keycloak refuses it or the last read
    shows the wanted value. Only then does it go into changes.
    """
    before = request("GET")
    current = before.get(SETTING)
    # A default locale that the realm does not offer is not ready, even when it is the wanted one.
    if before.get("internationalizationEnabled") is not True or wanted not in (before.get("supportedLocales") or []):
        raise UpgradeError(f"The realm does not offer the locale {wanted}. This realm needs a full review, not this step.")
    if current == wanted:
        return changes

    change = f"{SETTING} {current or '(none)'} -> {wanted}"
    unverified.append(change)
    try:
        # Keycloak keeps every realm setting that the request leaves out.
        request("PUT", payload={SETTING: wanted}, expected=204)
    except Refused:
        unverified.clear()
        raise

    # A 204 alone does not prove the stored value. A failed read leaves the write unverified.
    after = request("GET")
    if after.get(SETTING) != wanted:
        # Keycloak said 204, so the realm may have changed and changed again. Promise nothing.
        raise UpgradeError(
            f"Keycloak accepted the write, but the last read shows {SETTING} {after.get(SETTING) or '(none)'}."
        )
    unverified.clear()
    changes.append(change)
    changed = sorted(
        key for key in before.keys() | after.keys() if key != SETTING and comparable(key, before) != comparable(key, after)
    )
    if changed:
        raise UpgradeError(f"Other realm settings changed during the upgrade: {', '.join(changed)}. Review the realm.")
    return changes


def ask_hidden(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def report_partial(changes, unverified, code):
    """After a failure, say whether Keycloak was already changed."""
    if not changes and not unverified:
        print("Nothing was changed.", file=sys.stderr)
    for change in unverified:
        print(
            f"The write was sent, but its result could not be verified: {change}. "
            "Keycloak may have stored it. Check the realm, then run this command again.",
            file=sys.stderr,
        )
    for change in changes:
        print(f"Already changed before the error: {change}", file=sys.stderr)
    return code


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "keycloak_url", type=keycloak_origin, help="Keycloak origin, for example https://id.example.com"
    )
    parser.add_argument("--preview", action="store_true", help="Show the planned setting without contacting Keycloak")
    args = parser.parse_args()

    wanted = wanted_locale()
    print(f"Keycloak target: {args.keycloak_url}{ADMIN_PATH}")
    print(json.dumps({SETTING: wanted}, indent=2))
    if args.preview:
        return 0
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("The upgrade requires an interactive terminal.", file=sys.stderr)
        return 2

    confirmation = f"SET {SETTING} {wanted}"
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
    unverified = []
    try:
        upgrade(make_realm_request(args.keycloak_url, token), wanted, changes, unverified)
    except UpgradeError as error:
        print(error, file=sys.stderr)
        return report_partial(changes, unverified, 1)
    except (EOFError, KeyboardInterrupt):
        print("Upgrade cancelled.", file=sys.stderr)
        return report_partial(changes, unverified, 2)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        # BadStatusLine and IncompleteRead are HTTPException, not OSError.
        print("Keycloak request failed. Check the realm before retrying.", file=sys.stderr)
        return report_partial(changes, unverified, 1)
    for change in changes:
        print(f"Upgrade: {change}")
    print(f"Upgrade: {len(changes)} change(s).")
    print(f"Ready: {SETTING} {wanted}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
