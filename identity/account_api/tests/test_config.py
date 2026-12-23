# SPDX-License-Identifier: MIT
"""Settings tests: the API reaches the identity server only on the inner network, with its own narrow client."""

from __future__ import annotations

import unittest

from account_api.config import ConfigError, Settings, is_internal_url

from .fakes import MADE_UP_KEY

ENV = {
    "ACCOUNT_API_ISSUER": "http://identity.localhost:5070/realms/idpass",
    "ACCOUNT_API_AUDIENCE": "account-api",
    "ACCOUNT_API_PANEL_CLIENTS": "panel-web, panel-mobile",
    "ACCOUNT_API_KEYCLOAK_URL": "http://keycloak:8080",
    "ACCOUNT_API_REALM": "idpass",
    "ACCOUNT_API_CLIENT_ID": "account-api-sessions",
    "ACCOUNT_API_CLIENT_SECRET": MADE_UP_KEY,
    "ACCOUNT_API_DEVICE_TYPES": "panel-web=web,panel-mobile=mobile",
}


class InternalUrlTests(unittest.TestCase):
    def test_inner_network_addresses_pass(self) -> None:
        for url in ("http://keycloak:8080", "http://127.0.0.1:8080", "http://10.0.0.5", "https://192.168.1.2",
                    "http://172.16.0.9:8080", "http://keycloak.internal:8080", "http://[fd00::1]:8080",
                    "http://localhost:8080"):
            with self.subTest(url=url):
                self.assertTrue(is_internal_url(url))

    def test_public_addresses_fail(self) -> None:
        # Documentation ranges stand in for public addresses. They are not inner networks either.
        for url in ("https://login.example.com", "http://203.0.113.9", "http://[2001:db8::1]", "http://8.8.8.8",
                    "http://[2001:4860:4860::8888]", "ftp://keycloak",
                    "http://", "http://user:pw@keycloak:8080", "https://keycloak.example.com.internal.evil.com"):
            with self.subTest(url=url):
                self.assertFalse(is_internal_url(url))


class SettingsTests(unittest.TestCase):
    def test_reads_the_environment(self) -> None:
        settings = Settings.from_env(ENV)
        self.assertEqual(settings.panel_azp, frozenset({"panel-web", "panel-mobile"}))
        self.assertEqual(settings.device_types, {"panel-web": "web", "panel-mobile": "mobile"})
        self.assertEqual(settings.jwks_url, "http://keycloak:8080/realms/idpass/protocol/openid-connect/certs")
        self.assertNotIn(MADE_UP_KEY, repr(settings))

    def test_public_identity_server_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            Settings.from_env({**ENV, "ACCOUNT_API_KEYCLOAK_URL": "https://login.example.com"})

    def test_client_must_be_its_own_narrow_identity(self) -> None:
        for client in ("panel-web", "identity-sync", "site-tenant1-service", "admin-cli", "realm-management"):
            with self.subTest(client=client):
                with self.assertRaises(ConfigError):
                    Settings.from_env({**ENV, "ACCOUNT_API_CLIENT_ID": client})

    def test_missing_values_are_refused(self) -> None:
        for name in ENV:
            if name == "ACCOUNT_API_DEVICE_TYPES":
                continue
            with self.subTest(name=name):
                with self.assertRaises(ConfigError):
                    Settings.from_env({k: v for k, v in ENV.items() if k != name})

    def test_unknown_device_type_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            Settings.from_env({**ENV, "ACCOUNT_API_DEVICE_TYPES": "panel-web=toaster"})


if __name__ == "__main__":
    unittest.main()
