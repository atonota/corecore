# SPDX-License-Identifier: MIT
"""CC-P197: allow required tenant outbound services with strict scheme and port checks.

Exercises `deploy/images/tenant-egress.py` through `configured_endpoints()`,
`resolve_endpoints()`, `install_policy()`, the constructor-injected
`TenantEgressPolicy` class, and the CLI entry point (`tenant-egress.py resolve`
and `tenant-egress.py start`).

CC-P197-A: `mobile_identity_sync_url` is set -> allowlist contains its host on port 443.
CC-P197-B: an HTTPS setting uses `http` -> firewall startup fails and container does not start.
CC-P197-C: all new settings are empty -> allowlist stays identical to the baseline list.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import runpy
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "images" / "tenant-egress.py"
SPEC = importlib.util.spec_from_file_location("tenant_egress_cc_p197", SOURCE)
EGRESS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EGRESS)

BASELINE_ENDPOINTS = [
    ("keycloak.cc-p197.example.test", 443),
    ("tenant-db", 3306),
    ("tenant-redis-cache", 6379),
    ("tenant-redis-queue", 6379),
]


def write_sites(root: Path, common_settings: dict, site_map: dict[str, dict]) -> None:
    (root / "common_site_config.json").write_text(
        json.dumps(common_settings),
        encoding="utf-8",
    )
    for site_name, site_settings in site_map.items():
        site_dir = root / site_name
        site_dir.mkdir(parents=True, exist_ok=True)
        (site_dir / "site_config.json").write_text(
            json.dumps(site_settings),
            encoding="utf-8",
        )


class FakeAddressLookup:
    """Deterministic DNS lookup service injected into `TenantEgressPolicy` without network calls."""

    def __init__(self, mapping: dict[tuple[str, int], list[str]]) -> None:
        self._mapping = dict(mapping)
        self.queries: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int, *, type: int = 0):
        del type
        self.queries.append((host, port))
        addresses = self._mapping.get((host, port))
        if addresses is None:
            raise socket.gaierror(socket.EAI_NONAME, f"no synthetic record for {host}:{port}")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))
            for address in addresses
        ]


class FakeNftRunner:
    """Capture nftables rule sets passed to `install_policy` without altering host networking."""

    def __init__(self) -> None:
        self.scripts: list[str] = []

    def __call__(self, command, *, input: str, text: bool, check: bool):
        if command != ["/usr/sbin/nft", "-f", "-"] or text is not True or check is not True:
            raise AssertionError("unexpected nft invocation")
        self.scripts.append(input)


class TenantEgressRequiredServicesTests(unittest.TestCase):
    def test_cc_p197_a_mobile_identity_sync_url_is_allowed_on_port_443(self):
        with tempfile.TemporaryDirectory(prefix="cc-p197-a-") as folder:
            sites_dir = Path(folder)
            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {
                    "alpha.cc-p197.test": {
                        "mobile_identity_sync_url": "https://sync.cc-p197.example.test",
                    }
                },
            )
            env = {
                "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
                "FRAPPE_SENTRY_DSN": "",
            }
            with patch.object(EGRESS, "SITES", sites_dir), patch.dict(os.environ, env, clear=True):
                endpoints = EGRESS.configured_endpoints()

        self.assertIn(("sync.cc-p197.example.test", 443), endpoints)
        self.assertEqual(
            endpoints,
            sorted([*BASELINE_ENDPOINTS, ("sync.cc-p197.example.test", 443)]),
        )

    def test_another_sign_in_provider_and_the_identity_console_open_only_their_hosts(self):
        settings = {
            "identity_oidc_issuer": "https://login.other.example.test/tenant",
            "identity_oidc_extra_hosts": ["keys.other.example.test"],
            "identity_console_url": "https://console.identity.example.test",
        }
        env = {"ATONOTA_TENANT_SITES": "alpha.cc-p197.test"}
        common = {"keycloak_public_url": "https://keycloak.cc-p197.example.test"}
        with tempfile.TemporaryDirectory(prefix="cc-p197-oidc-") as folder:
            sites_dir = Path(folder)
            with patch.object(EGRESS, "SITES", sites_dir), patch.dict(os.environ, env, clear=True):
                write_sites(sites_dir, common, {"alpha.cc-p197.test": settings})
                expected = [
                    ("login.other.example.test", 443),
                    ("keys.other.example.test", 443),
                    ("console.identity.example.test", 443),
                ]
                self.assertEqual(EGRESS.configured_endpoints(), sorted([*BASELINE_ENDPOINTS, *expected]))
        for broken in ("keys.other.example.test", ["https://keys.test"], ["*"], [1]):
            with self.subTest(broken), tempfile.TemporaryDirectory(prefix="cc-p197-oidc-") as folder:
                sites_dir = Path(folder)
                write_sites(sites_dir, common, {"alpha.cc-p197.test": {"identity_oidc_extra_hosts": broken}})
                with patch.object(EGRESS, "SITES", sites_dir), patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(ValueError):
                        EGRESS.configured_endpoints()

    def test_all_required_site_and_environment_services_open_only_their_own_ports(self):
        with tempfile.TemporaryDirectory(prefix="cc-p197-all-") as folder:
            sites_dir = Path(folder)
            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {
                    "alpha.cc-p197.test": {
                        "mobile_identity_sync_url": "https://sync.cc-p197.example.test:9443/",
                        "press_subscription_url": "https://press.cc-p197.example.test",
                        "support_press_url": "https://support-press.cc-p197.example.test:8443",
                        "audit_delivery_url": "https://audit.cc-p197.example.test/events",
                        "domain_verification_resolver": "https://cloudflare-dns.com/dns-query",
                        "ai_trace_redis_url": "redis://:trace-secret@trace-redis.cc-p197.test:6380/0",
                        "model_gateway_endpoints": {
                            "https://eu-model.cc-p197.example.test/v1": {
                                "kind": "external",
                                "region": "eu",
                            },
                            "https://gateway.cc-p197.example.test:7443": "external",
                            "http://local-model.cc-p197.test:11434/api": {
                                "kind": "local",
                                "addresses": ["10.20.30.40"],
                            },
                        },
                    },
                    "beta.cc-p197.test": {
                        "ai_trace_redis_url": "rediss://default:trace-secret@tls-trace.cc-p197.example.test/1",
                    },
                },
            )
            env = {
                "ATONOTA_TENANT_SITES": "alpha.cc-p197.test beta.cc-p197.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
                "FRAPPE_SENTRY_DSN": "https://publickey@glitchtip.cc-p197.example.test:9444/1",
            }
            with patch.object(EGRESS, "SITES", sites_dir), patch.dict(os.environ, env, clear=True):
                endpoints = EGRESS.configured_endpoints()

        expected = sorted(
            [
                *BASELINE_ENDPOINTS,
                ("sync.cc-p197.example.test", 9443),
                ("press.cc-p197.example.test", 443),
                ("support-press.cc-p197.example.test", 8443),
                ("audit.cc-p197.example.test", 443),
                ("cloudflare-dns.com", 443),
                ("trace-redis.cc-p197.test", 6380),
                ("tls-trace.cc-p197.example.test", 6379),
                ("eu-model.cc-p197.example.test", 443),
                ("gateway.cc-p197.example.test", 7443),
                ("local-model.cc-p197.test", 11434),
                ("glitchtip.cc-p197.example.test", 9444),
            ]
        )
        self.assertEqual(endpoints, expected)
        # Custom HTTPS ports open only their configured port, never 443 alongside it.
        self.assertNotIn(("sync.cc-p197.example.test", 443), endpoints)
        self.assertNotIn(("support-press.cc-p197.example.test", 443), endpoints)
        self.assertNotIn(("gateway.cc-p197.example.test", 443), endpoints)
        self.assertNotIn(("glitchtip.cc-p197.example.test", 443), endpoints)

    def test_cc_p197_b_http_scheme_on_https_settings_fails_firewall_startup(self):
        invalid_site_cases = [
            ("mobile_identity_sync_url", {"mobile_identity_sync_url": "http://sync.cc-p197.example.test"}),
            ("press_subscription_url", {"press_subscription_url": "http://press.cc-p197.example.test"}),
            ("support_press_url", {"support_press_url": "http://support.cc-p197.example.test"}),
            ("audit_delivery_url", {"audit_delivery_url": "http://audit.cc-p197.example.test/events"}),
            (
                "domain_verification_resolver",
                {"domain_verification_resolver": "http://cloudflare-dns.com/dns-query"},
            ),
            (
                "external_model_gateway",
                {"model_gateway_endpoints": {"http://eu-model.cc-p197.example.test/v1": "external"}},
            ),
            (
                "external_dict_model_gateway",
                {
                    "model_gateway_endpoints": {
                        "http://eu-model.cc-p197.example.test/v1": {"kind": "external", "region": "eu"}
                    }
                },
            ),
        ]
        for case_label, bad_settings in invalid_site_cases:
            with self.subTest(setting=case_label), tempfile.TemporaryDirectory(prefix="cc-p197-b-") as folder:
                sites_dir = Path(folder)
                write_sites(
                    sites_dir,
                    {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                    {"alpha.cc-p197.test": bad_settings},
                )
                env = {
                    "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                    "TENANT_EGRESS_SMTP_HOST": "",
                    "TENANT_EGRESS_SMTP_PORT": "",
                    "FRAPPE_SENTRY_DSN": "",
                }
                with (
                    patch.object(EGRESS, "SITES", sites_dir),
                    patch.dict(os.environ, env, clear=True),
                    self.assertRaises(ValueError),
                ):
                    EGRESS.configured_endpoints()

        with tempfile.TemporaryDirectory(prefix="cc-p197-b-sentry-") as folder:
            sites_dir = Path(folder)
            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {"alpha.cc-p197.test": {}},
            )
            bad_sentry_env = {
                "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
                "FRAPPE_SENTRY_DSN": "http://publickey@glitchtip.cc-p197.example.test/1",
            }
            with (
                patch.object(EGRESS, "SITES", sites_dir),
                patch.dict(os.environ, bad_sentry_env, clear=True),
                self.assertRaises(ValueError),
            ):
                EGRESS.configured_endpoints()

    def test_cc_p197_b_start_cli_aborts_before_policy_install_or_entrypoint_exec(self):
        with tempfile.TemporaryDirectory(prefix="cc-p197-cli-") as folder:
            sites_dir = Path(folder)
            base_env = {
                "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
                "FRAPPE_SENTRY_DSN": "",
            }
            real_open = Path.open

            def redirected_open(path_self: Path, *args, **kwargs):
                prefix = Path("/home/frappe/frappe-bench/sites")
                if path_self == prefix or prefix in path_self.parents:
                    mapped = sites_dir / path_self.relative_to(prefix)
                    return real_open(mapped, *args, **kwargs)
                return real_open(path_self, *args, **kwargs)

            def fake_getaddrinfo(host: str, port: int, *, type: int = 0):
                del host, type
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("198.51.100.25", port))]

            def run_resolve_substep(command):
                if command[-1] != "resolve":
                    raise AssertionError(f"unexpected command: {command}")
                captured = io.StringIO()
                with patch.object(sys, "argv", [str(SOURCE), "resolve"]), contextlib.redirect_stdout(captured):
                    runpy.run_path(str(SOURCE), run_name="__main__")
                return captured.getvalue().encode("utf-8")

            nft_runner = FakeNftRunner()
            exec_calls: list[tuple[str, list[str]]] = []

            def fake_execv(executable: str, arguments: list[str]) -> None:
                exec_calls.append((executable, list(arguments)))

            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {"alpha.cc-p197.test": {"press_subscription_url": "https://press.cc-p197.example.test"}},
            )
            with (
                patch.dict(os.environ, base_env, clear=True),
                patch.object(Path, "open", redirected_open),
                patch.object(socket, "getaddrinfo", side_effect=fake_getaddrinfo),
                patch.object(EGRESS.subprocess, "check_output", side_effect=run_resolve_substep),
                patch.object(EGRESS.subprocess, "run", side_effect=nft_runner),
                patch.object(os, "execv", side_effect=fake_execv),
                patch.object(sys, "argv", [str(SOURCE), "start", "gunicorn"]),
            ):
                runpy.run_path(str(SOURCE), run_name="__main__")

            self.assertEqual(len(nft_runner.scripts), 1)
            self.assertEqual(len(exec_calls), 1)

            nft_runner.scripts.clear()
            exec_calls.clear()
            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {"alpha.cc-p197.test": {"press_subscription_url": "http://press.cc-p197.example.test"}},
            )
            with (
                patch.dict(os.environ, base_env, clear=True),
                patch.object(Path, "open", redirected_open),
                patch.object(socket, "getaddrinfo", side_effect=fake_getaddrinfo),
                patch.object(EGRESS.subprocess, "check_output", side_effect=run_resolve_substep),
                patch.object(EGRESS.subprocess, "run", side_effect=nft_runner),
                patch.object(os, "execv", side_effect=fake_execv),
                patch.object(sys, "argv", [str(SOURCE), "start", "gunicorn"]),
                self.assertRaises(ValueError),
            ):
                runpy.run_path(str(SOURCE), run_name="__main__")

            self.assertEqual(nft_runner.scripts, [])
            self.assertEqual(exec_calls, [])

    def test_cc_p197_c_empty_new_settings_keep_allowlist_identical_to_baseline(self):
        with tempfile.TemporaryDirectory(prefix="cc-p197-c-") as folder:
            sites_dir = Path(folder)
            write_sites(
                sites_dir,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {
                    "alpha.cc-p197.test": {
                        "mobile_identity_sync_url": "",
                        "press_subscription_url": "   ",
                        "support_press_url": None,
                        "audit_delivery_url": "",
                        "domain_verification_resolver": "",
                        "ai_trace_redis_url": "",
                        "model_gateway_endpoints": {},
                        # Unrelated or user webhook keys are never added to the outbound allowlist.
                        "webhook_url": "https://customer-webhook.example.test/hook",
                        "shell_support_url": "https://customer-help.example.test",
                    }
                },
            )
            env = {
                "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
                "FRAPPE_SENTRY_DSN": "   ",
            }
            with patch.object(EGRESS, "SITES", sites_dir), patch.dict(os.environ, env, clear=True):
                endpoints = EGRESS.configured_endpoints()

        self.assertEqual(endpoints, BASELINE_ENDPOINTS)

    def test_invalid_ports_schemes_credentials_and_gateway_entries_are_rejected(self):
        bad_configs = [
            {"mobile_identity_sync_url": "https://user:secret@sync.cc-p197.example.test"},
            {"mobile_identity_sync_url": "https://sync.cc-p197.example.test:0"},
            {"mobile_identity_sync_url": "https://sync.cc-p197.example.test:70000"},
            {"press_subscription_url": "https://press.cc-p197.example.test#frag"},
            {"ai_trace_redis_url": "http://trace-redis.cc-p197.test:6379/0"},
            {"ai_trace_redis_url": "unix:///var/run/redis.sock"},
            {"ai_trace_redis_url": "redis://trace-redis.cc-p197.test:0/0"},
            {"model_gateway_endpoints": ["https://eu-model.cc-p197.example.test"]},
            {"model_gateway_endpoints": {"https://eu-model.cc-p197.example.test": {"kind": "local"}}},
            {
                "model_gateway_endpoints": {
                    "https://eu-model.cc-p197.example.test": {"kind": "local", "addresses": []}
                }
            },
            {
                "model_gateway_endpoints": {
                    "https://eu-model.cc-p197.example.test": {"kind": "local", "addresses": ["not-an-ip"]}
                }
            },
            {
                "model_gateway_endpoints": {
                    "ws://local-model.cc-p197.test:11434": {
                        "kind": "local",
                        "addresses": ["10.20.30.40"],
                    }
                }
            },
        ]
        for index, bad_config in enumerate(bad_configs):
            with self.subTest(case=index), tempfile.TemporaryDirectory(prefix="cc-p197-bad-") as folder:
                sites_dir = Path(folder)
                write_sites(
                    sites_dir,
                    {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                    {"alpha.cc-p197.test": bad_config},
                )
                env = {
                    "ATONOTA_TENANT_SITES": "alpha.cc-p197.test",
                    "TENANT_EGRESS_SMTP_HOST": "",
                    "TENANT_EGRESS_SMTP_PORT": "",
                }
                with (
                    patch.object(EGRESS, "SITES", sites_dir),
                    patch.dict(os.environ, env, clear=True),
                    self.assertRaises(ValueError),
                ):
                    EGRESS.configured_endpoints()

    def test_oop_policy_service_keeps_default_deny_and_isolates_trial_contexts(self):
        with (
            tempfile.TemporaryDirectory(prefix="cc-p197-oop-a-") as folder_a,
            tempfile.TemporaryDirectory(prefix="cc-p197-oop-c-") as folder_c,
        ):
            sites_a = Path(folder_a)
            sites_c = Path(folder_c)
            write_sites(
                sites_a,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {"site-a.test": {"mobile_identity_sync_url": "https://sync.cc-p197.example.test"}},
            )
            write_sites(
                sites_c,
                {"keycloak_public_url": "https://keycloak.cc-p197.example.test"},
                {"site-c.test": {}},
            )
            lookup = FakeAddressLookup(
                {
                    ("tenant-db", 3306): ["172.28.0.10"],
                    ("tenant-redis-cache", 6379): ["172.28.0.11"],
                    ("tenant-redis-queue", 6379): ["172.28.0.12"],
                    ("keycloak.cc-p197.example.test", 443): ["198.51.100.10"],
                    ("sync.cc-p197.example.test", 443): ["198.51.100.20"],
                }
            )
            nft_runner = FakeNftRunner()
            policy_a = EGRESS.TenantEgressPolicy(
                sites_path=sites_a,
                environ={"ATONOTA_TENANT_SITES": "site-a.test"},
                address_lookup=lookup,
            )
            policy_c = EGRESS.TenantEgressPolicy(
                sites_path=sites_c,
                environ={"ATONOTA_TENANT_SITES": "site-c.test"},
                address_lookup=lookup,
            )

            resolved_a = policy_a.resolved_endpoints()
            resolved_c = policy_c.resolved_endpoints()

            self.assertIn(("198.51.100.20", 443), resolved_a)
            self.assertNotIn(("198.51.100.20", 443), resolved_c)

            with patch.object(EGRESS.subprocess, "run", side_effect=nft_runner):
                EGRESS.install_policy(resolved_a)

            self.assertEqual(len(nft_runner.scripts), 1)
            nft_rules = nft_runner.scripts[0]
            self.assertIn("policy drop;", nft_rules)
            self.assertIn("ip daddr 198.51.100.20 tcp dport 443 accept", nft_rules)


if __name__ == "__main__":
    unittest.main()
