"""Tests for the magic link and Sign in with Apple extensions (checkpoint 3).

The file tests do not need Keycloak. The live tests run with bin/kc-dev.sh test.
The expected values come from the docs/kararlar/0003-keycloak-eklentileri.md note and the
extensions' own documentation. A magic link must be short-lived and single-use.
"""

import re
import unittest
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar, DefaultCookiePolicy

from helpers import DIRECTORY, EXAMPLE_ENV, admin, live_available, request, client_token, get_environment_value, read_realm, admin_token

DOCKERFILE = DIRECTORY / "Dockerfile"
PLACEHOLDER = re.compile(r"^\$\{[A-Z0-9_]+\}$")
MAGIC_LINK_AUTHENTICATOR = "skycloak-magic-link"
BROWSER_FLOW = "atonota-browser"
POST_BROKER = "atonota-post-broker"


class ExtensionFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.realm = read_realm()
        cls.dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    def test_extension_jars_are_pinned_by_version_and_checksum(self):
        # The sky-cloak extension is out (second review, E1 and E2). Apple jar and the cloudflight
        # magic link source archive are pinned by checksum; the Maven image is pinned by digest.
        self.assertNotIn("sky-cloak", self.dockerfile)
        self.assertIn("klausbetz/apple-identity-provider-keycloak/releases/download/1.17.0/", self.dockerfile)
        self.assertEqual(self.dockerfile.count("--checksum=sha256:"), 2)
        self.assertRegex(self.dockerfile, r"(?m)^ARG MAVEN_IMAGE=maven:[0-9.]+-eclipse-temurin-21@sha256:[0-9a-f]{64}$")
        self.assertIn("FROM ${MAVEN_IMAGE} AS magiclink-build", self.dockerfile)

    def test_browser_flow_has_no_magic_link(self):
        self.assertEqual(self.realm["browserFlow"], BROWSER_FLOW)
        executions = [y for a in self.realm["authenticationFlows"] for y in a["authenticationExecutions"]]
        self.assertEqual([y for y in executions if y.get("authenticator") == MAGIC_LINK_AUTHENTICATOR], [])
        password = [y for y in executions if y.get("authenticator") == "auth-username-password-form"]
        self.assertEqual(len(password), 1, "password path stays")
        otp = [y for y in executions if y.get("authenticator") == "auth-otp-form"]
        self.assertTrue(otp and all(o["requirement"] == "ALTERNATIVE" for o in otp))

    def test_social_providers_have_post_broker_second_factor(self):
        # O6: after a social login the second factor must be asked when the user has one.
        # O-51: the platform list is data. The rule covers every provider in the realm, not a fixed list.
        flows = {a["alias"]: a for a in self.realm["authenticationFlows"]}
        self.assertTrue(self.realm["identityProviders"])
        for idp in self.realm["identityProviders"]:
            self.assertEqual(idp.get("postBrokerLoginFlowAlias"), POST_BROKER, idp["alias"])
        self.assertIn(POST_BROKER, flows)
        subflow_aliases = [y.get("flowAlias") for y in flows[POST_BROKER]["authenticationExecutions"] if y.get("authenticatorFlow")]
        executions = [y for a in [flows[POST_BROKER]] + [flows[x] for x in subflow_aliases] for y in a["authenticationExecutions"]]
        self.assertIn("conditional-user-configured", [y.get("authenticator") for y in executions])
        self.assertIn("auth-otp-form", [y.get("authenticator") for y in executions])

    def test_current_platforms_stay_in_the_realm(self):
        # Review 1, minor finding 4: the rule above covers every provider, so a deleted provider would
        # go unnoticed. Today's realm has these two. A new platform comes as data and is not listed here.
        aliases = {idp["alias"] for idp in self.realm["identityProviders"]}
        self.assertLessEqual({"google", "apple"}, aliases)

    def test_apple_provider_disabled_without_keys(self):
        apple = [s for s in self.realm["identityProviders"] if s["alias"] == "apple"]
        self.assertEqual(len(apple), 1)
        self.assertEqual(apple[0]["providerId"], "apple")
        self.assertFalse(apple[0]["enabled"])
        for config_key in ("clientId", "clientSecret", "teamId", "keyId"):
            self.assertRegex(apple[0]["config"][config_key], PLACEHOLDER, config_key)
        env_keys = set(re.findall(r"^([A-Z0-9_]+)=", EXAMPLE_ENV.read_text(encoding="utf-8"), re.M))
        for config_key in ("clientId", "clientSecret", "teamId", "keyId"):
            self.assertIn(apple[0]["config"][config_key][2:-1], env_keys)


def _cookie_opener() -> urllib.request.OpenerDirector:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None  # do not follow the redirect; read the Location header

    # Keycloak sets its cookies with the Secure flag. Browsers treat *.localhost as secure and
    # also send the cookie over http. This setting gives the Python cookie jar the same behaviour.
    cookie_jar = CookieJar(DefaultCookiePolicy(secure_protocols=("https", "wss", "http")))
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar), NoRedirect())


def _open(opener, address, request_body=None):
    """Return the response as (status, headers, body). Redirects are not followed."""
    try:
        with opener.open(urllib.request.Request(address, data=request_body), timeout=30) as response:
            return response.status, dict(response.headers), response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        with error:
            return error.code, dict(error.headers), error.read().decode("utf-8", "replace")


def _follow_keycloak_redirect(opener, address: str, kc: str):
    """Follow redirects inside Keycloak. Stop at the first address outside Keycloak."""
    status, headers, body = _open(opener, address)
    for _ in range(5):
        location = headers.get("Location", "")
        if status not in (301, 302, 303) or not location.startswith(kc):
            break
        status, headers, body = _open(opener, location)
    return status, headers, body


def _form_action(html: str) -> str:
    form_match = re.search(r'action="([^"]*login-actions/authenticate[^"]*)"', html)
    if not form_match:
        raise AssertionError("giriş formu bulunamadı")
    return form_match.group(1).replace("&amp;", "&")


@unittest.skipUnless(live_available(), "KC_PUBLIC_URL yok, canlı Keycloak testi atlandı")
class LiveExtensionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kc = get_environment_value("KC_PUBLIC_URL")
        cls.admin_token = admin_token()

    def test_extensions_loaded_on_server(self):
        server_info = request("GET", f"{self.kc}/admin/serverinfo", token=self.admin_token).json()
        provider_map = server_info["providers"]
        self.assertIn("apple", provider_map["social"]["providers"])
        # The passkey feature must be on in the server. Otherwise the realm's passkey setting has no effect.
        features = {o["name"]: o for o in server_info.get("features", [])}
        self.assertIn("PASSKEYS", features, sorted(features))
        self.assertTrue(features["PASSKEYS"]["enabled"])

    def test_browser_flow_has_passkey_condition_and_otp(self):
        executions = admin(f"/authentication/flows/{BROWSER_FLOW}/executions", self.admin_token).json()
        provider_map = {y.get("providerId"): y for y in executions}
        # The flow has several steps of the same kind. Each TOTP step is optional among the second factors.
        # A strong key step is REQUIRED only in the open enrollment branch (tests/test_admin_strong_key.py).
        self.assertTrue(all(y["requirement"] == "ALTERNATIVE" for y in executions if y.get("providerId") == "auth-otp-form"))
        self.assertTrue(all(y["requirement"] == "REQUIRED" for y in executions if y.get("providerId") == "conditional-credential"))
        self.assertIn("ALTERNATIVE", {y["requirement"] for y in executions if y.get("providerId") == "webauthn-authenticator"})
        self.assertNotIn(MAGIC_LINK_AUTHENTICATOR, provider_map)
        self.assertEqual(provider_map["auth-username-password-form"]["requirement"], "REQUIRED")

    def test_browser_flow_bound_and_apple_disabled(self):
        realm = admin("", self.admin_token).json()
        self.assertEqual(realm["browserFlow"], BROWSER_FLOW)
        apple = admin("/identity-provider/instances/apple", self.admin_token).json()
        self.assertFalse(apple["enabled"])
        self.assertTrue(apple["hideOnLogin"])
        # O-56: development keeps the platform secrets empty, and a closed platform stores none.
        for key in ("clientId", "teamId", "keyId"):
            self.assertEqual(apple["config"].get(key, ""), "", key)

    def test_magic_link_endpoints_are_gone(self):
        # Acceptance for removing the extension: its realm resource no longer exists.
        health = request("GET", f"{self.kc}/realms/platform/skycloak-magic-link/health")
        self.assertEqual(health.status, 404)
        response = client_token("identity-sync", get_environment_value("ATONOTA_IDENTITY_SYNC_SECRET"), "admin-api kc-admin-api")
        self.assertEqual(response.status, 200)
        production = request(
            "POST",
            f"{self.kc}/realms/platform/skycloak-magic-link",
            body={"email": "ayse.ornek@example.test", "clientId": "site-tenant1", "redirectUri": "https://x.example", "send": False},
            token=response.json()["access_token"],
        )
        self.assertEqual(production.status, 404)
        server_info = request("GET", f"{self.kc}/admin/serverinfo", token=self.admin_token).json()["providers"]
        self.assertNotIn(MAGIC_LINK_AUTHENTICATOR, server_info["authenticator"]["providers"])

    def test_post_broker_flow_is_bound_to_social_providers(self):
        # O-51: every provider on the server, whatever the list holds.
        providers = admin("/identity-provider/instances", self.admin_token).json()
        self.assertTrue(providers)
        for idp in providers:
            self.assertEqual(idp.get("postBrokerLoginFlowAlias"), POST_BROKER, idp["alias"])
        executions = admin(f"/authentication/flows/{POST_BROKER}/executions", self.admin_token).json()
        provider_map = {y.get("providerId"): y for y in executions}
        self.assertIn("conditional-user-configured", provider_map)
        self.assertEqual(provider_map["auth-otp-form"]["requirement"], "ALTERNATIVE")


if __name__ == "__main__":
    unittest.main()
