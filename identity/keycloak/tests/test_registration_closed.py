# SPDX-License-Identifier: MIT
"""G-79: Keycloak has no direct sign-up and rejects disposable email addresses. Keycloak is not needed.

Self sign-up opens only through the Press trial flow (`press_tr.api.trial.start`). The realm
must therefore close the Keycloak registration page. Press and Keycloak reject the same
disposable domains. The single list is in the press_tr app; this test keeps the realm in step.
"""

import json
import re
import unittest

from helpers import DIRECTORY, read_realm

DOMAIN_FILE = DIRECTORY.parents[1] / "apps/press_tr/press_tr/press_identity/disposable_email_domains.txt"
PROFILE_PROVIDER = "org.keycloak.userprofile.UserProfileProvider"
ERROR_KEY = "atDisposableEmail"


def listed_domains():
    lines = DOMAIN_FILE.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def sample_address(local_part, domain):
    """Join a sample address. The tested rule names real public domains (dev/tests/test_release_residue.py)."""
    return f"{local_part}@{domain}"


def email_attribute(realm):
    providers = realm.get("components", {}).get(PROFILE_PROVIDER, [])
    if len(providers) != 1:
        raise AssertionError(f"expected one user profile provider, found {len(providers)}")
    config = json.loads(providers[0]["config"]["kc.user.profile.config"][0])
    return {attribute["name"]: attribute for attribute in config["attributes"]}, config


REGISTRATION_SETTING = "ATONOTA_REGISTRATION_ALLOWED"
ENVIRONMENTS = DIRECTORY.parents[1] / "deploy" / "environments"


def environment_setting(name):
    text = (ENVIRONMENTS / f"{name}.env").read_text(encoding="utf-8")
    return re.search(rf"(?m)^{REGISTRATION_SETTING}=(.*)$", text).group(1).strip()


def imported_registration(realm, environment):
    """Resolve `${NAME:default}` the way Keycloak's realm import does."""
    setting_text = realm["registrationAllowed"]
    match = re.fullmatch(r"\$\{([A-Z_]+):(true|false)\}", setting_text)
    if match is None:
        raise AssertionError(f"registrationAllowed must read {REGISTRATION_SETTING}: {setting_text!r}")
    return environment.get(match.group(1), match.group(2)) == "true"


class RegistrationClosedTest(unittest.TestCase):
    # AJA-6699 Rule 7 (newer than G-79) keeps the switch in the deploy settings: alpha closes
    # registration, the other environments keep it open. G-79 checks the switch really closes it.
    def test_realm_reads_the_registration_setting(self):
        self.assertEqual(read_realm()["registrationAllowed"], f"${{{REGISTRATION_SETTING}:true}}")

    def test_direct_registration_is_closed_where_the_setting_is_false(self):
        realm = read_realm()
        self.assertIs(imported_registration(realm, {REGISTRATION_SETTING: "false"}), False)
        self.assertIs(imported_registration(realm, {REGISTRATION_SETTING: environment_setting("alpha")}), False)

    def test_direct_registration_stays_open_only_when_the_setting_says_so(self):
        realm = read_realm()
        self.assertIs(imported_registration(realm, {REGISTRATION_SETTING: "true"}), True)

    def test_browser_flow_offers_no_registration_flow_override(self):
        # A client may not bring back the registration page through its own flow binding.
        for client in read_realm().get("clients", []):
            with self.subTest(client=client["clientId"]):
                self.assertNotIn("registration", client.get("authenticationFlowBindingOverrides", {}))


class DisposableEmailTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        realm = read_realm()
        cls.provider = realm["components"][PROFILE_PROVIDER][0]
        cls.attributes, cls.config = email_attribute(realm)
        cls.validator = cls.attributes["email"]["validations"]["pattern"]
        # Keycloak uses Java regex with `matches()`; this pattern uses only syntax Python reads the same way.
        cls.pattern = re.compile(cls.validator["pattern"])

    def accepted(self, address):
        return self.pattern.fullmatch(address) is not None

    def test_profile_keeps_the_default_attributes_and_checks(self):
        self.assertEqual(self.provider["providerId"], "declarative-user-profile")
        self.assertEqual(set(self.attributes), {"username", "email", "firstName", "lastName"})
        email = self.attributes["email"]
        self.assertIn("email", email["validations"])
        self.assertEqual(email["validations"]["length"], {"max": 255})
        self.assertEqual(email["required"], {"roles": ["user"]})
        self.assertNotIn("unmanagedAttributePolicy", self.config)

    def test_pattern_rejects_every_listed_domain_and_its_subdomains(self):
        domains = listed_domains()
        self.assertTrue(domains)
        for domain in domains:
            with self.subTest(domain=domain):
                self.assertFalse(self.accepted(f"person@{domain}"))
                self.assertFalse(self.accepted(f"Person@{domain.upper()}"))
                self.assertFalse(self.accepted(f"person@inbox.{domain}"))

    def test_pattern_names_exactly_the_listed_domains(self):
        names = re.search(r"\(\?:([a-z0-9|\\.-]+)\)\$", self.validator["pattern"]).group(1).split("|")
        self.assertEqual([name.replace("\\.", ".") for name in names], listed_domains())

    def test_pattern_accepts_permanent_and_lookalike_addresses(self):
        for address in (
            "person@example.test",
            sample_address("person", "gmail.com"),
            sample_address("person", "notmailinator.com"),
            sample_address("person", "mailinator.com.tr"),
            "mailinator.com@example.test",
        ):
            with self.subTest(address=address):
                self.assertTrue(self.accepted(address))

    def test_error_message_is_translated_in_the_login_theme(self):
        self.assertEqual(self.validator["error-message"], ERROR_KEY)
        for locale in ("tr", "en"):
            messages = DIRECTORY / "themes" / "identity" / "login" / "messages" / f"messages_{locale}.properties"
            with self.subTest(locale=locale):
                self.assertRegex(messages.read_text(encoding="utf-8"), rf"(?m)^{ERROR_KEY}=\S")

    def test_pattern_has_no_import_placeholder(self):
        # Keycloak's realm import replaces ${NAME}. The pattern must not contain that form.
        self.assertNotIn("${", self.validator["pattern"])


if __name__ == "__main__":
    unittest.main()


class SocialSignupGateTest(unittest.TestCase):
    """G-79 (design AJA-3547): `registrationAllowed` does not stop a social sign-in from creating users.

    The `idp-create-user-if-unique` step of the first broker login flow creates a new user. The rule:
    while a sign-in platform is enabled, that step is `DISABLED` in the flow the platform uses.
    """

    def test_no_enabled_platform_can_create_a_user(self):
        from helpers import social_signup_violations

        self.assertEqual(social_signup_violations(read_realm()), [])

    def test_the_check_finds_an_enabled_platform_with_user_creation(self):
        import copy

        from helpers import social_signup_violations

        realm = copy.deepcopy(read_realm())
        google = next(provider for provider in realm["identityProviders"] if provider["alias"] == "google")
        google["enabled"] = True
        self.assertEqual(social_signup_violations(realm), ["google"])

        for flow in realm["authenticationFlows"]:
            for step in flow["authenticationExecutions"]:
                if step.get("authenticator") == "idp-create-user-if-unique":
                    step["requirement"] = "DISABLED"
        self.assertEqual(social_signup_violations(realm), [])

    def test_the_check_follows_the_flow_a_platform_names(self):
        import copy

        from helpers import social_signup_violations

        realm = copy.deepcopy(read_realm())
        provider = realm["identityProviders"][0]
        provider["enabled"] = True
        provider["firstBrokerLoginFlowAlias"] = "missing-flow"
        # An unknown flow cannot be checked, so it counts as a violation.
        self.assertEqual(social_signup_violations(realm), [provider["alias"]])


class TrialReturnAddressTest(unittest.TestCase):
    def test_press_client_accepts_the_trial_return_page(self):
        # G-79: after the email link Keycloak sends the person to the Press `/trial/devam/` page.
        press = next(client for client in read_realm()["clients"] if client["clientId"] == "press")
        self.assertIn("${ATONOTA_PRESS_URL}/trial/devam/", press["redirectUris"])
        self.assertIn("${ATONOTA_PRESS_URL}/api/method/press_tr.api.auth.keycloak_callback", press["redirectUris"])
