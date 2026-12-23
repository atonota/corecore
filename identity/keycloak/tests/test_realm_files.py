"""Check the repository rules for the realm files. Keycloak is not needed.

The expected values come from section 2 of docs/sozlesmeler.md and from the task document.
"""

import hashlib
import json
from pathlib import Path
import re
import unittest

from helpers import DIRECTORY, USER_FILE, EXAMPLE_ENV, PASSWORD_LIST, REALM_FILE, read_users, read_realm

PLACEHOLDER = re.compile(r"^\$\{[A-Z0-9_]+\}$")
CLIENTS = {"site-tenant1", "press", "identity-sync", "press-service", "site-ops", "agent-service"}
AUDIENCE_SCOPES = {"aud-site-tenant1": "site-tenant1", "aud-press": "press"}


class RealmFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.realm = read_realm()
        cls.clients = {i["clientId"]: i for i in cls.realm.get("clients", [])}
        cls.scopes = {k["name"]: k for k in cls.realm.get("clientScopes", [])}

    def test_filename_matches_realm_name(self):
        # Keycloak directory import needs the name <realm>-realm.json (DirImportProvider.java:138).
        self.assertEqual(self.realm["realm"], "platform")
        self.assertEqual(REALM_FILE.name, "platform-realm.json")

    def test_display_name_and_languages(self):
        # D-4, O-51: the brand name comes from a variable. The value is PRODUCT_NAME in brand.env (test_realm_backlog).
        self.assertEqual(self.realm["displayName"], "${IDENTITY_BRAND_NAME}")
        self.assertTrue(self.realm["internationalizationEnabled"])
        self.assertEqual(self.realm["defaultLocale"], "en")
        self.assertEqual(set(self.realm["supportedLocales"]), {"tr", "en"})

    def test_login_and_email_use_project_theme(self):
        # Contract section 2: the login theme is named identity. The theme comes from the kimlik-tema work.
        self.assertEqual(self.realm["loginTheme"], "identity")
        # AJA-4511 (D-17, P7): the email theme ships in the Keycloakify archive under the theme name "atonota".
        self.assertEqual(self.realm["emailTheme"], "atonota")
        theme_test = Path(__file__).resolve().parents[1] / "themes/identity/test"
        test_realm = json.loads((theme_test / "realm/theme-test-realm.json").read_text())
        self.assertEqual(test_realm["emailTheme"], self.realm["emailTheme"])
        self.assertNotIn("--from=email ", (theme_test / "Dockerfile").read_text())

    def test_clients_exist(self):
        self.assertTrue(CLIENTS <= set(self.clients), set(self.clients))

    def test_mobile_app_can_request_tenant_audience_and_mobile_scope(self):
        mobile = self.clients["mobile-app"]
        self.assertEqual(set(mobile["optionalClientScopes"]), {"aud-site-tenant1", "mobile"})
        self.assertNotIn("aud-site-tenant1", mobile["defaultClientScopes"])
        scope = self.scopes["mobile"]
        self.assertEqual(scope["protocol"], "openid-connect")
        self.assertEqual(scope["attributes"]["include.in.token.scope"], "true")
        self.assertFalse(scope.get("protocolMappers"))
        for name, client in self.clients.items():
            if name != "mobile-app":
                self.assertNotIn("mobile", client.get("defaultClientScopes", []))
                self.assertNotIn("mobile", client.get("optionalClientScopes", []))

    def test_mobile_app_sessions_end_through_back_channel_logout(self):
        # G-163 sentence 12: "sign out all devices" must close the phone session at once.
        # Keycloak notifies only clients that have a back-channel logout address. Without it the
        # phone keeps its access token for up to 300 seconds. The notice goes to the tenant site,
        # the audience of the phone token. It carries the session id (sid) of the phone.
        attributes = self.clients["mobile-app"]["attributes"]
        self.assertEqual(
            attributes.get("backchannel.logout.url"),
            "${ATONOTA_SITE_TENANT1_URL}/api/method/platform_core.api.keycloak_backchannel_logout",
        )
        self.assertEqual(attributes.get("backchannel.logout.session.required"), "true")
        self.assertEqual(attributes.get("backchannel.logout.revoke.offline.tokens"), "false")
        self.assertFalse(self.clients["mobile-app"]["frontchannelLogout"])

    def test_browser_headers_deny_framing_and_restrict_document_actions(self):
        headers = self.realm["browserSecurityHeaders"]
        self.assertEqual(headers["xFrameOptions"], "DENY")
        directives = {part.strip() for part in headers["contentSecurityPolicy"].split(";")}
        self.assertTrue({
            "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'",
        } <= directives)

    def test_audience_scopes_add_one_audience(self):
        for name, audience in AUDIENCE_SCOPES.items():
            scope = self.scopes[name]
            mappers = [m for m in scope["protocolMappers"] if m["protocolMapper"] == "oidc-audience-mapper"]
            self.assertEqual(len(mappers), 1, name)
            self.assertEqual(mappers[0]["config"]["included.client.audience"], audience)
            self.assertEqual(mappers[0]["config"]["access.token.claim"], "true")

    def test_audience_scopes_are_optional(self):
        for client in self.clients.values():
            for name in AUDIENCE_SCOPES:
                self.assertNotIn(name, client.get("defaultClientScopes", []), client["clientId"])

    def test_service_client_scopes_match_contract(self):
        self.assertIn("aud-site-tenant1", self.clients["identity-sync"]["optionalClientScopes"])
        self.assertIn("aud-press", self.clients["identity-sync"]["optionalClientScopes"])
        self.assertIn("aud-site-tenant1", self.clients["press-service"]["optionalClientScopes"])
        self.assertNotIn("aud-press", self.clients["press-service"]["optionalClientScopes"])

    def test_service_clients_do_not_use_full_scope(self):
        # If full scope were on, the account roles would enter the token and aud would get a second value.
        for name in ("identity-sync", "press-service", "agent-service"):
            self.assertTrue(self.clients[name]["serviceAccountsEnabled"], name)
            self.assertFalse(self.clients[name]["standardFlowEnabled"], name)
            self.assertFalse(self.clients[name]["fullScopeAllowed"], name)

    def test_browser_clients_use_code_flow_and_exact_redirect(self):
        for name in ("site-tenant1", "press", "site-ops"):
            client = self.clients[name]
            self.assertTrue(client["standardFlowEnabled"], name)
            self.assertFalse(client["implicitFlowEnabled"], name)
            self.assertFalse(client["directAccessGrantsEnabled"], name)
            self.assertFalse(client["publicClient"], name)
            for address in client["redirectUris"]:
                self.assertNotIn("*", address, name)
            self.assertEqual(client["attributes"]["backchannel.logout.session.required"], "true", name)
            self.assertIn("backchannel.logout.url", client["attributes"], name)

    def test_tenant_client_callback_and_pkce(self):
        # Contract section 2 (66d9ad8): the tenant client returns to its sign-in return endpoint
        # and requires PKCE with S256.
        client = self.clients["site-tenant1"]
        # AJA-5417: the neutral name first. The old name stays until every client has the new one.
        self.assertEqual(
            client["redirectUris"],
            [
                "${ATONOTA_SITE_TENANT1_URL}/api/method/sign_in.complete",
                "${ATONOTA_SITE_TENANT1_URL}/api/method/platform_core.api.auth.keycloak_callback",
            ],
        )
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")

    def test_site_ops_client_is_confidential_with_exact_callback_and_pkce(self):
        # G-77: the operations site has its own confidential client. G-144: exact redirect, PKCE S256.
        client = self.clients["site-ops"]
        self.assertEqual(client["clientAuthenticatorType"], "client-secret")
        self.assertEqual(client["secret"], "${ATONOTA_SITE_OPS_SECRET}")
        self.assertFalse(client["serviceAccountsEnabled"])
        self.assertFalse(client["fullScopeAllowed"])
        self.assertFalse(client["frontchannelLogout"])
        self.assertEqual(
            client["redirectUris"],
            [
                "${ATONOTA_SITE_OPS_URL}/api/method/sign_in.complete",
                "${ATONOTA_SITE_OPS_URL}/api/method/platform_core.api.auth.keycloak_callback",
            ],
        )
        self.assertEqual(client["webOrigins"], [])
        attributes = client["attributes"]
        self.assertEqual(attributes["pkce.code.challenge.method"], "S256")
        self.assertEqual(
            attributes["backchannel.logout.url"],
            "${ATONOTA_SITE_OPS_URL}/api/method/platform_core.api.keycloak_backchannel_logout",
        )
        self.assertEqual(client["optionalClientScopes"], [])

    def test_agent_service_client_is_a_service_account_without_browser_flow(self):
        # G-77: agent-service is the audience of the agent token (ai_agent_audience, G-148).
        client = self.clients["agent-service"]
        self.assertFalse(client["publicClient"])
        self.assertEqual(client["clientAuthenticatorType"], "client-secret")
        self.assertEqual(client["secret"], "${ATONOTA_AGENT_SERVICE_SECRET}")
        self.assertEqual(client["redirectUris"], [])
        self.assertEqual(client["webOrigins"], [])
        self.assertEqual(client["attributes"]["use.refresh.tokens"], "false")
        # Least privilege: the agent token never reaches the tenant, Press or the Admin API through Keycloak.
        self.assertEqual(client["optionalClientScopes"], [])

    def test_every_client_follows_g144_grant_and_redirect_rules(self):
        # G-144: no wildcard redirect, implicit and password grant off, PKCE S256 for public browser clients.
        for name, client in self.clients.items():
            with self.subTest(client=name):
                self.assertFalse(client["implicitFlowEnabled"])
                self.assertFalse(client["directAccessGrantsEnabled"])
                self.assertEqual(client["attributes"].get("oauth2.device.authorization.grant.enabled"), "false")
                self.assertEqual(client["attributes"].get("oidc.ciba.grant.enabled"), "false")
                for address in client.get("redirectUris", []):
                    self.assertNotIn("*", address)
                    self.assertNotEqual(address.rstrip("/"), "")
                if client["standardFlowEnabled"]:
                    self.assertEqual(client["attributes"].get("pkce.code.challenge.method"), "S256")
                else:
                    self.assertEqual(client.get("redirectUris", []), [])

    def test_client_secrets_are_placeholders(self):
        for client in self.clients.values():
            if client["publicClient"]:
                continue
            self.assertRegex(client["secret"], PLACEHOLDER, client["clientId"])

    def test_google_provider_is_disabled_and_uses_placeholders(self):
        google = [s for s in self.realm["identityProviders"] if s["alias"] == "google"]
        self.assertEqual(len(google), 1)
        self.assertFalse(google[0]["enabled"])
        self.assertRegex(google[0]["config"]["clientId"], PLACEHOLDER)
        self.assertRegex(google[0]["config"]["clientSecret"], PLACEHOLDER)

    def test_g78_policies(self):
        r = self.realm
        self.assertTrue(r["loginWithEmailAllowed"])
        self.assertTrue(r["verifyEmail"])
        self.assertTrue(r["bruteForceProtected"])
        self.assertEqual(r["failureFactor"], 5)
        self.assertEqual(r["maxDeltaTimeSeconds"], 300)
        self.assertIn("length(12)", r["passwordPolicy"])
        self.assertIn("passwordHistory(", r["passwordPolicy"])
        self.assertIn("passwordBlacklist(common-passwords.txt)", r["passwordPolicy"])
        # O-25 replaced the G-78 web lifetimes: the realm carries the customer values (7 days, 30 days).
        # Employee clients have 1 hour and 24 hours (test_session_lifetimes).
        self.assertEqual(r["ssoSessionIdleTimeout"], 7 * 24 * 60 * 60)
        self.assertEqual(r["ssoSessionMaxLifespan"], 30 * 24 * 60 * 60)
        self.assertEqual(r["accessTokenLifespan"], 5 * 60)
        self.assertTrue(r["revokeRefreshToken"])
        self.assertEqual(r["refreshTokenMaxReuse"], 0)
        self.assertFalse(r["rememberMe"])

    def test_signature_algorithm_is_rs256(self):
        # Contract section 3: the library accepts only RS256. The realm also signs with RS256.
        self.assertEqual(self.realm["defaultSignatureAlgorithm"], "RS256")

    def test_totp_and_passkey(self):
        self.assertEqual(self.realm["otpPolicyType"], "totp")
        self.assertTrue(self.realm["webAuthnPolicyPasswordlessPasskeysEnabled"])
        # The passkey dialog shows the same product name as the login page (O-51).
        self.assertEqual(self.realm["webAuthnPolicyPasswordlessRpEntityName"], "${IDENTITY_BRAND_NAME}")

    def test_realm_file_has_no_users(self):
        for user in self.realm.get("users", []):
            self.assertIn("serviceAccountClientId", user, user.get("username"))
            self.assertNotIn("email", user)
            self.assertNotIn("credentials", user)

    def test_identity_sync_has_least_privilege(self):
        # Contract 26a274c: identity-sync writes users (invites) and organizations (membership).
        # Minimum set verified in Keycloak 26.8.2 (docs/kararlar/0003-keycloak-eklentileri.md).
        expected_roles = {"view-users", "query-users", "manage-users", "view-organizations", "manage-organizations", "view-identity-providers"}
        mappers = self.realm["clientScopeMappings"]["realm-management"]
        self.assertEqual(set(mappers[0]["roles"]), expected_roles)
        account = [u for u in self.realm["users"] if u.get("serviceAccountClientId") == "identity-sync"][0]
        self.assertEqual(set(account["clientRoles"]["realm-management"]), expected_roles)
        for forbidden_role in ("manage-realm", "manage-clients", "realm-admin", "impersonation", "manage-identity-providers"):
            self.assertNotIn(forbidden_role, mappers[0]["roles"])

    def test_admin_roles_require_separate_scope(self):
        mappers = self.realm["clientScopeMappings"]["realm-management"]
        scopes = {e["clientScope"] for e in mappers}
        self.assertEqual(scopes, {"admin-api"})
        self.assertNotIn("admin-api", self.clients["identity-sync"]["defaultClientScopes"])
        self.assertIn("admin-api", self.clients["identity-sync"]["optionalClientScopes"])
        self.assertIn("kc-admin-api", self.clients["identity-sync"]["optionalClientScopes"])
        for name in ("press-service", "site-tenant1", "press", "site-ops", "agent-service"):
            self.assertNotIn("admin-api", self.clients[name].get("optionalClientScopes", []), name)
            self.assertNotIn("kc-admin-api", self.clients[name].get("optionalClientScopes", []), name)
            self.assertNotIn("kc-admin-api", self.clients[name].get("defaultClientScopes", []), name)

    def test_password_list_exists_with_unix_line_endings(self):
        request_body = PASSWORD_LIST.read_bytes()
        self.assertNotIn(b"\r", request_body)
        self.assertTrue(request_body.endswith(b"\n"))
        self.assertGreater(request_body.count(b"\n"), 100)

    def test_password_list_has_no_email_shaped_entries(self):
        # The repository is public. An "@" followed by a domain may be a real address.
        email_shaped = re.compile(r"@[^@\s]+\.[A-Za-z]{2,}")
        lines = PASSWORD_LIST.read_text(encoding="utf-8").splitlines()
        found = [number for number, line in enumerate(lines, 1) if email_shaped.search(line)]
        self.assertEqual(found, [], "email-shaped entries at these line numbers")

    def test_password_list_matches_digest_in_source_note(self):
        # SOURCE.md pins the reviewed list. Any edit to the list must update the note.
        note = (PASSWORD_LIST.parent / "SOURCE.md").read_text(encoding="utf-8")
        pinned = re.search(r"SHA-256 özeti `([0-9a-f]{64})`", note)
        self.assertIsNotNone(pinned, "SOURCE.md must pin the list digest")
        self.assertEqual(hashlib.sha256(PASSWORD_LIST.read_bytes()).hexdigest(), pinned.group(1))


class ComposeFileTest(unittest.TestCase):
    def test_image_tag_is_unique_per_pane(self):
        # Shared stacks use the worktree namespace. Standalone runs use the Pane port.
        compose = (DIRECTORY.parents[1] / "dev" / "compose.keycloak.yaml").read_text(encoding="utf-8")
        self.assertIn("    image: fs-keycloak-atonota:dev-${FS_STACK_IMAGE_TAG:-${KC_PORT:?}}", compose.splitlines())
        self.assertIn("    image: fs-kimlik-realm-event-sink:${FS_STACK_IMAGE_TAG:-dev}", compose.splitlines())


class DescriptionLengthTest(unittest.TestCase):
    def test_descriptions_fit_the_database_column(self):
        # Keycloak stores these descriptions in varchar(255) columns. A longer one stops the realm import
        # and the server (PostgreSQL "value too long for type character varying(255)").
        realm = read_realm()
        items = [("flow", f["alias"], f.get("description", "")) for f in realm["authenticationFlows"]]
        items += [("role", r["name"], r.get("description", "")) for r in realm["roles"]["realm"]]
        for kind, name, description in items:
            with self.subTest(kind=kind, name=name):
                self.assertLessEqual(len(description), 255)


class ExampleUserTest(unittest.TestCase):
    def test_imported_users_receive_the_same_default_role_as_new_users(self):
        default_role = read_realm()["defaultRole"]["name"]
        # G-163: the sample administrators also carry the administrator roles (tests/test_admin_strong_key.py).
        extra_roles = {"platform-admin", "strong-key-enrollment"}
        for user in read_users()["users"]:
            with self.subTest(username=user["username"]):
                roles = user.get("realmRoles")
                self.assertEqual(roles[0], default_role)
                self.assertLessEqual(set(roles[1:]), extra_roles)

    def test_example_users_are_in_separate_file_with_example_test_domain(self):
        request_body = read_users()
        self.assertEqual(request_body["realm"], "platform")
        self.assertEqual(USER_FILE.name, "platform-users-0.json")
        self.assertGreaterEqual(len(request_body["users"]), 1)
        for user in request_body["users"]:
            self.assertTrue(user["email"].endswith("@example.test"), user["email"])
            self.assertTrue(user["username"].endswith("@example.test"), user["username"])


class ExampleEnvTest(unittest.TestCase):
    def test_example_env_lists_realm_placeholders(self):
        realm_text = REALM_FILE.read_text(encoding="utf-8")
        keys = set(re.findall(r"\$\{([A-Z0-9_]+)\}", realm_text))
        self.assertTrue(keys)
        example = EXAMPLE_ENV.read_text(encoding="utf-8")
        env_keys = set(re.findall(r"^([A-Z0-9_]+)=", example, re.M))
        # The keys the script derives from PANE_PORT are listed on the derived-keys marker line of the example file (the prefix below).
        for line in example.splitlines():
            if line.startswith("# Türetilen:"):
                env_keys |= set(line.split(":", 1)[1].split())
        self.assertTrue(keys <= env_keys, keys - env_keys)


if __name__ == "__main__":
    unittest.main()
