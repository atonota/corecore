"""The Press invitation preview client (AJA-3546, AJA-3548). Keycloak is not needed.

Press previews a team invitation at identity-sync. It cannot use `press-service` for that:
`press-service` is in the deletion list, and identity-sync refuses one client in two lists.
So Press gets a second service client with one right only: invitation previews.
"""

from __future__ import annotations

import unittest

from helpers import DIRECTORY, EXAMPLE_ENV, read_realm

CLIENT = "press-invite-preview"
SECRET = "ATONOTA_PRESS_INVITE_PREVIEW_SECRET"
PRODUCTION_ENV = DIRECTORY / "production.env.example"
COMPOSE = DIRECTORY.parents[1] / "dev" / "compose.keycloak.yaml"


def _names(path) -> set[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {line.split("=", 1)[0] for line in lines if "=" in line and not line.startswith("#")}


class PressInvitePreviewClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clients = {client["clientId"]: client for client in read_realm()["clients"]}

    def test_client_is_a_service_account_only(self):
        client = self.clients[CLIENT]
        self.assertTrue(client["enabled"])
        self.assertTrue(client["serviceAccountsEnabled"])
        self.assertFalse(client["publicClient"])
        self.assertEqual(client["clientAuthenticatorType"], "client-secret")
        self.assertEqual(client["secret"], "${%s}" % SECRET)

    def test_browser_login_is_closed(self):
        client = self.clients[CLIENT]
        self.assertFalse(client["standardFlowEnabled"])
        self.assertFalse(client["implicitFlowEnabled"])
        self.assertFalse(client["directAccessGrantsEnabled"])
        self.assertFalse(client["fullScopeAllowed"])
        self.assertEqual(client["redirectUris"], [])
        self.assertEqual(client["webOrigins"], [])
        self.assertEqual(client["attributes"]["use.refresh.tokens"], "false")

    def test_client_reaches_identity_sync_only(self):
        # Least privilege: no tenant, Press or Admin API audience.
        client = self.clients[CLIENT]
        self.assertEqual(client["optionalClientScopes"], ["aud-identity-sync"])
        self.assertEqual(set(client["defaultClientScopes"]), {"roles", "service_account", "basic"})

    def test_audience_scope_description_names_the_client(self):
        scopes = {scope["name"]: scope for scope in read_realm()["clientScopes"]}
        self.assertIn(CLIENT, scopes["aud-identity-sync"]["description"])

    def test_client_is_not_a_tenant_client(self):
        # identity-sync refuses a `site-` client in the preview list.
        self.assertFalse(CLIENT.startswith("site-"))

    def test_secret_comes_from_the_environment(self):
        self.assertIn(SECRET, _names(EXAMPLE_ENV))
        self.assertIn(SECRET, _names(PRODUCTION_ENV))
        self.assertIn(f"{SECRET}: ${{{SECRET}:?}}", COMPOSE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
