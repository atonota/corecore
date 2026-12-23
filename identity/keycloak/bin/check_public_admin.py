# SPDX-License-Identifier: MIT
"""Check that the public Keycloak proxy denies both administrative routes."""

import argparse
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_http_status(url):
    opener = build_opener(NoRedirect())
    try:
        with opener.open(url, timeout=10) as response:
            return response.status
    except HTTPError as response:
        with response:
            return response.code


def check_public_admin(origin, get_status):
    failures = []
    for path in ("/admin", "/admin/realms/platform"):
        status = get_status(origin.rstrip("/") + path)
        if status != 403:
            failures.append(f"{path}: HTTP {status}")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Public HTTPS origin of the Keycloak RC environment")
    args = parser.parse_args()
    origin = urlsplit(args.origin)
    if (origin.scheme != "https" or not origin.hostname or origin.username is not None
            or origin.path not in ("", "/") or origin.query or origin.fragment):
        parser.error("Provide a public HTTPS origin without credentials or extra URL parts.")
    try:
        failures = check_public_admin(args.origin, get_http_status)
    except (URLError, OSError) as error:
        parser.exit(1, f"Public Keycloak check failed: {error}\n")
    if failures:
        parser.exit(1, "Expected HTTP 403 for both routes. Got " + ", ".join(failures) + "\n")
    print("Both public Keycloak admin routes returned HTTP 403.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
