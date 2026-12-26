#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Manually started CLI and HTTP server for daily sign-in event integrity digests (CC-P333, G-117).

No scheduled job runs this tool (project record D-6).

Examples:

  bin/login-audit.py digest --date 2026-12-26 --ledger /var/lib/atonota/login-digests.json
  bin/login-audit.py verify --date 2026-12-26 --ledger /var/lib/atonota/login-digests.json
  bin/login-audit.py serve --host 127.0.0.1 --port 8096 --ledger /var/lib/atonota/login-digests.json

Authentication and secrets are read from environment variables, never from command-line flags:

- `LOGIN_AUDIT_ACCESS_TOKEN`: bearer access credential carrying `login-audit-reader` or `view-events`.
- `LOGIN_AUDIT_DIGEST_KEY`: optional key (at least 32 UTF-8 bytes) selecting HMAC-SHA256 instead of SHA-256.
- `KC_PUBLIC_URL`: fallback Keycloak base URL when `--keycloak-url` is not passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

KEYCLOAK_DIR = Path(__file__).resolve().parents[1]
if str(KEYCLOAK_DIR) not in sys.path:
    sys.path.insert(0, str(KEYCLOAK_DIR))

import login_audit  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_MISMATCH = 3


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="login-audit.py",
        description="Produce or verify daily sign-in event integrity digests (CC-P333).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    digest_cmd = commands.add_parser("digest", help="Compute the daily integrity digest for one UTC date.")
    digest_cmd.add_argument("--date", required=True, help="UTC calendar date (YYYY-MM-DD).")
    digest_cmd.add_argument("--ledger", type=Path, help="Optional mode-0600 JSON ledger to record the digest.")
    digest_cmd.add_argument("--events-file", type=Path, help="Read sign-in events from a local JSON file.")
    digest_cmd.add_argument("--keycloak-url", help="Keycloak base URL (defaults to KC_PUBLIC_URL).")
    digest_cmd.add_argument(
        "--allow-local-http",
        action="store_true",
        help="Development only: accept plain HTTP to localhost / *.localhost.",
    )

    verify_cmd = commands.add_parser("verify", help="Verify a UTC day's sign-in events against a reference digest.")
    verify_cmd.add_argument("--date", required=True, help="UTC calendar date (YYYY-MM-DD).")
    reference = verify_cmd.add_mutually_exclusive_group(required=True)
    reference.add_argument("--expected-digest", help="Expected 64-character lowercase hex digest.")
    reference.add_argument("--ledger", type=Path, help="JSON ledger holding the recorded digest for that date.")
    verify_cmd.add_argument("--events-file", type=Path, help="Read sign-in events from a local JSON file.")
    verify_cmd.add_argument("--keycloak-url", help="Keycloak base URL (defaults to KC_PUBLIC_URL).")
    verify_cmd.add_argument(
        "--allow-local-http",
        action="store_true",
        help="Development only: accept plain HTTP to localhost / *.localhost.",
    )

    serve_cmd = commands.add_parser("serve", help="Start the HTTP endpoint server.")
    serve_cmd.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    serve_cmd.add_argument("--port", type=int, default=8096, help="Bind port (default: 8096).")
    serve_cmd.add_argument("--ledger", type=Path, help="Optional mode-0600 JSON ledger.")
    serve_cmd.add_argument("--keycloak-url", help="Keycloak base URL (defaults to KC_PUBLIC_URL).")
    serve_cmd.add_argument(
        "--allow-local-http",
        action="store_true",
        help="Development only: accept plain HTTP to localhost / *.localhost.",
    )
    return parser


def _select_hasher(environment: Mapping[str, str]) -> login_audit.DigestHasher:
    raw_material = environment.get("LOGIN_AUDIT_DIGEST_KEY", "")
    if not raw_material:
        return login_audit.Sha256DigestHasher()
    return login_audit.HmacSha256DigestHasher(raw_material.encode("utf-8"))


def _select_event_source(
    arguments: argparse.Namespace, environment: Mapping[str, str]
) -> login_audit.LoginEventSource:
    events_file = getattr(arguments, "events_file", None)
    if events_file is not None:
        return login_audit.JsonFileEventSource(events_file)
    keycloak_url = (arguments.keycloak_url or environment.get("KC_PUBLIC_URL") or "").strip()
    if not keycloak_url:
        raise ValueError("Set --keycloak-url or KC_PUBLIC_URL, or pass --events-file")
    return login_audit.KeycloakAdminEventSource(
        keycloak_url=keycloak_url,
        realm="platform",
        default_credential_supplier=lambda: environment.get("LOGIN_AUDIT_ACCESS_TOKEN", "").strip(),
        allow_local_http=bool(arguments.allow_local_http),
    )


def _write_json(document: Mapping[str, object]) -> None:
    json.dump(document, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    environment = os.environ if env is None else env
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    try:
        hasher = _select_hasher(environment)
        ledger = (
            login_audit.JsonFileDigestLedger(arguments.ledger)
            if getattr(arguments, "ledger", None) is not None
            else None
        )
        source = _select_event_source(arguments, environment)
        service = login_audit.LoginAuditService(
            event_source=source,
            hasher=hasher,
            sanitizer=login_audit.EventSanitizer(),
            ledger=ledger,
        )
        if arguments.command == "serve":
            keycloak_url = (arguments.keycloak_url or environment.get("KC_PUBLIC_URL") or "").strip().rstrip("/")
            if not keycloak_url:
                print("Set --keycloak-url or KC_PUBLIC_URL to verify tokens.", file=sys.stderr)
                return EXIT_USAGE
            issuer = f"{keycloak_url}/realms/platform"
            verifier = login_audit.JwksRsaTokenVerifier(
                jwks_url=f"{issuer}/protocol/openid-connect/certs",
                issuer=issuer,
                allow_local_http=bool(arguments.allow_local_http),
            )
            authorizer = login_audit.RoleAuthorizer(expected_issuer=issuer, verifier=verifier)
            httpd = login_audit.make_http_server(
                service=service,
                authorizer=authorizer,
                host=arguments.host,
                port=arguments.port,
            )
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                httpd.server_close()
            return EXIT_OK

        day = login_audit.parse_utc_date(arguments.date)
        if arguments.command == "digest":
            produced = service.produce_daily_digest(day, record_in_ledger=ledger is not None)
            _write_json(produced.to_dict())
            return EXIT_OK

        verification = service.verify_daily_digest(day, expected_digest=arguments.expected_digest)
        _write_json(verification.to_http_dict())
        if not verification.matches:
            print(
                f"Integrity digest mismatch for {verification.date_text}: "
                f"expected {verification.expected_digest}, got {verification.actual_digest}.",
                file=sys.stderr,
            )
            return EXIT_MISMATCH
        return EXIT_OK
    except (ValueError, login_audit.LoginAuditError) as err:
        print(f"login-audit error: {err}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
