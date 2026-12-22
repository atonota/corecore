# SPDX-License-Identifier: MIT
"""POST /v1/trial-signups (G-79, design in AJA-3547, decision in AJA-3554).

A person without a session asks Press for a trial. Press calls this endpoint from a background
job. The service opens a Keycloak account without a password and with an unverified email,
or sends the link again to an unverified account. A verified account gets nothing.

The endpoint does not pass the approval layer. The approval is the email owner opening the link.
The architect set these conditions, and each one has a test here:

1. Only a client in `trial_azp` calls the endpoint. The default is `press-service`.
2. `trial_azp` does not overlap the execute, preview, session and operator lists.
3. The body has only `email` and `request_id`. Anything else is 400.
4. A repeated `request_id` does no work again and returns the first result.
5. The endpoint gives no role, group, Organization membership or password.
6. The endpoint changes no existing account. It only sends the link again to an unverified one.
7. The endpoint is not an AI tool.
8. Every call is logged. The log has a keyed digest, never the email.
9. The `execute-actions-email` request always gives `lifespan`.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from identity_sync.config import ConfigError, load_settings

from . import fakes
from .fakes import keycloak_user
from .test_config_cli import environment
from .test_server import EXECUTE_TOKEN, OPERATOR_TOKEN, PREVIEW_TOKEN, PRESS_TOKEN, SESSION_TOKEN, ServerCase

PATH = "/v1/trial-signups"
NEW_EMAIL = "Yeni.Kisi@Example.test"
NEW_ID = "77777777-7777-4777-8777-777777777777"
UNVERIFIED_ID = "88888888-8888-4888-8888-888888888888"
REQUEST_ID = "TRIAL-0001"
REPOSITORY = Path(__file__).resolve().parents[3]


class TrialSignupTest(ServerCase):
    stack_settings = {"trial_redirect_uri": "https://press.example.test/trial/devam/"}

    def setUp(self) -> None:
        super().setUp()
        kc = self.stack.keycloak
        kc.add_user(keycloak_user(subject=UNVERIFIED_ID, email="bekleyen@example.test", verified=False))

        def find(req: fakes.Recorded) -> fakes.Reply:
            wanted = (req.query.get("email") or [""])[0].lower()
            return 200, [user for user in kc.users.values() if str(user["email"]).lower() == wanted]

        def create(req: fakes.Recorded) -> fakes.Reply:
            body = req.json()
            assert isinstance(body, dict)
            kc.add_user({**body, "id": NEW_ID})
            return 201, None, {"Location": f"{kc.url}{kc.admin}/users/{NEW_ID}"}

        kc.on("GET", f"{kc.admin}/users", find)
        kc.on("POST", f"{kc.admin}/users", create)
        for subject in (NEW_ID, UNVERIFIED_ID, fakes.SUBJECT):
            kc.on("PUT", f"{kc.admin}/users/{subject}/execute-actions-email", (204, None))

    def request(self, token: str = PRESS_TOKEN, **body: object) -> tuple[int, object]:
        payload = {"email": NEW_EMAIL, "request_id": REQUEST_ID, **body}
        return self.post_json(PATH, payload, token)

    def emails(self) -> list[fakes.Recorded]:
        return [r for r in self.keycloak_writes() if r.path.endswith("/execute-actions-email")]

    def test_new_address_gets_a_passwordless_unverified_account_and_one_link(self) -> None:
        with self.assertLogs("identity_sync", level="INFO") as logs:
            status, body = self.request()

        self.assertEqual((status, body), (200, {"status": "created", "request_id": REQUEST_ID}))
        kc = self.stack.keycloak
        created = kc.calls("POST", f"{kc.admin}/users")
        self.assertEqual(len(created), 1)
        account = created[0].json()
        self.assertEqual(account["email"], NEW_EMAIL.lower())
        self.assertIs(account["emailVerified"], False)
        self.assertIs(account["enabled"], True)
        # Condition 5: no password, role, group or membership.
        for field in ("credentials", "realmRoles", "clientRoles", "groups", "requiredActions", "attributes"):
            self.assertNotIn(field, account)
        self.assertEqual([r for r in self.keycloak_writes() if "/organizations" in r.path], [])
        self.assertEqual([r for r in self.keycloak_writes() if "role-mappings" in r.path or "/groups" in r.path], [])

        (email,) = self.emails()
        self.assertEqual(email.method, "PUT")
        self.assertEqual(email.json(), ["VERIFY_EMAIL", "UPDATE_PASSWORD"])
        query = email.query
        # Condition 9 and the PO decision: the link lives one hour.
        self.assertEqual(query["lifespan"], ["3600"])
        self.assertEqual(query["client_id"], [self.stack.settings.trial_client_id])
        self.assertEqual(query["redirect_uri"], ["https://press.example.test/trial/devam/"])

        # Condition 8: the log names the call with a keyed digest, never the email.
        audit = "\n".join(logs.output)
        self.assertIn(f"execute operation=trial_signup azp=press-service request_id={REQUEST_ID}", audit)
        self.assertIn("outcome=created", audit)
        self.assertIn("email_digest=", audit)
        self.assertNotIn("example.test", audit.lower())
        self.assertNotIn("yeni.kisi", audit.lower())
        self.assertNotIn(NEW_ID, audit)

    def test_unverified_account_gets_the_link_again_and_is_not_changed(self) -> None:
        status, body = self.request(email="Bekleyen@Example.test")

        self.assertEqual((status, body), (200, {"status": "resent", "request_id": REQUEST_ID}))
        kc = self.stack.keycloak
        self.assertEqual(kc.calls("POST", f"{kc.admin}/users"), [])
        # Condition 6: the only write is the email.
        self.assertEqual([(r.method, r.path) for r in self.keycloak_writes()], [
            ("PUT", f"{kc.admin}/users/{UNVERIFIED_ID}/execute-actions-email")
        ])
        query = self.emails()[0].query
        self.assertEqual(query["lifespan"], ["3600"])

    def test_invited_or_set_up_account_gets_no_trial_link(self) -> None:
        # Review finding 3: an invited user is unverified too. A trial link would skip the
        # CONFIGURE_TOTP step of the invitation. A member of an Organization or an account with a
        # credential gets nothing.
        kc = self.stack.keycloak
        invited = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        kc.add_user(keycloak_user(subject=invited, email="davetli@example.test", verified=False),
                    [kc.add_organization("33333333-3333-4333-8333-333333333333", "tenant1")])
        self.assertEqual(self.request(email="davetli@example.test"), (200, {"status": "skipped", "request_id": REQUEST_ID}))
        kc.add_credential(UNVERIFIED_ID, "password")
        status, body = self.post_json(PATH, {"email": "bekleyen@example.test", "request_id": "r-9"}, PRESS_TOKEN)
        self.assertEqual((status, body), (200, {"status": "skipped", "request_id": "r-9"}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_verified_account_gets_nothing(self) -> None:
        status, body = self.request(email="ayse@example.test")

        self.assertEqual((status, body), (200, {"status": "skipped", "request_id": REQUEST_ID}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_disabled_account_is_not_changed(self) -> None:
        kc = self.stack.keycloak
        kc.add_user(keycloak_user(subject="99999999-9999-4999-8999-999999999999", email="kapali@example.test",
                                  verified=False, enabled=False))

        self.assertEqual(self.request(email="kapali@example.test"), (200, {"status": "skipped", "request_id": REQUEST_ID}))
        self.assertEqual(self.keycloak_writes(), [])

    def test_repeated_request_id_returns_the_first_result_and_does_no_work(self) -> None:
        # Condition 4.
        self.assertEqual(self.request()[1], {"status": "created", "request_id": REQUEST_ID})
        writes = len(self.keycloak_writes())

        self.assertEqual(self.request(), (200, {"status": "created", "request_id": REQUEST_ID}))
        # The same id with another address is still the first request.
        self.assertEqual(self.request(email="ayse@example.test"), (200, {"status": "created", "request_id": REQUEST_ID}))
        self.assertEqual(len(self.keycloak_writes()), writes)

    def test_failed_request_is_not_remembered(self) -> None:
        kc = self.stack.keycloak
        kc.on("PUT", f"{kc.admin}/users/{NEW_ID}/execute-actions-email", (500, None))
        self.assertEqual(self.request(), (502, {"error": "upstream_failed"}))

        kc.on("PUT", f"{kc.admin}/users/{NEW_ID}/execute-actions-email", (204, None))
        # The account exists now and is unverified, so the retry sends the link again.
        self.assertEqual(self.request(), (200, {"status": "resent", "request_id": REQUEST_ID}))
        self.assertEqual(len(kc.calls("POST", f"{kc.admin}/users")), 1)

    def test_only_the_trial_client_may_call(self) -> None:
        # Condition 1.
        for token in (PREVIEW_TOKEN, EXECUTE_TOKEN, SESSION_TOKEN, OPERATOR_TOKEN, "stranger-token"):
            with self.subTest(token=token):
                self.assertIn(self.request(token=token)[0], (401, 403))
        self.assertEqual(self.request(token=EXECUTE_TOKEN), (403, {"error": "forbidden"}))
        self.assertEqual(self.call("POST", PATH, b"{}")[0], 401)
        self.assertEqual(self.keycloak_writes(), [])

    def test_bad_requests(self) -> None:
        # Condition 3.
        for payload in (
            {},
            {"email": NEW_EMAIL},
            {"request_id": REQUEST_ID},
            {"email": NEW_EMAIL, "request_id": REQUEST_ID, "first_name": "Ayşe"},
            {"email": NEW_EMAIL, "request_id": REQUEST_ID, "dry_run": False},
            {"email": NEW_EMAIL, "request_id": REQUEST_ID, "password": "gizli"},
            {"email": "adres-yok", "request_id": REQUEST_ID},
            {"email": 5, "request_id": REQUEST_ID},
            {"email": NEW_EMAIL, "request_id": "../x"},
            {"email": NEW_EMAIL, "request_id": ""},
            ["liste"],
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json(PATH, payload, PRESS_TOKEN), (400, {"error": "bad_request"}))
        self.assertEqual(self.keycloak_writes(), [])


class TrialClientSettingTest(TrialSignupTest):
    stack_settings = {**TrialSignupTest.stack_settings, "trial_client_id": "press-tr"}

    def test_the_link_names_the_configured_press_client(self) -> None:
        self.request()
        self.assertEqual(self.emails()[0].query["client_id"], ["press-tr"])


class TrialLinkWithoutRedirectTest(ServerCase):
    def test_link_lifespan_is_given_even_without_a_redirect(self) -> None:
        kc = self.stack.keycloak
        kc.add_user(keycloak_user(subject=UNVERIFIED_ID, email="bekleyen@example.test", verified=False))
        kc.on("GET", f"{kc.admin}/users", (200, [kc.users[UNVERIFIED_ID]]))
        kc.on("PUT", f"{kc.admin}/users/{UNVERIFIED_ID}/execute-actions-email", (204, None))

        status, _body = self.post_json(PATH, {"email": "bekleyen@example.test", "request_id": "r-2"}, PRESS_TOKEN)

        self.assertEqual(status, 200)
        (email,) = kc.calls("PUT", f"{kc.admin}/users/{UNVERIFIED_ID}/execute-actions-email")
        query = email.query
        self.assertEqual(query["lifespan"], ["3600"])
        self.assertNotIn("redirect_uri", query)


class TrialConfigTest(unittest.TestCase):
    ENV = environment("http://identity.localhost:6110/", "http://press.localhost:6113", "http://tenant1.localhost:6111", "/tmp/x.sqlite3")

    def test_press_service_is_the_default_trial_client(self) -> None:
        settings = load_settings(self.ENV)

        self.assertEqual(settings.trial_azp, frozenset({"press-service"}))
        self.assertEqual(settings.trial_link_lifespan, 3600)
        self.assertEqual(settings.trial_client_id, "press")
        self.assertEqual(load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_CLIENT_ID": "press-tr"}).trial_client_id, "press-tr")
        # The trial client may also stay in the deletion list (decision AJA-3554, item 2).
        self.assertEqual(settings.deletion_azp, frozenset({"press-service"}))

    def test_trial_list_must_not_overlap_the_other_lists(self) -> None:
        # Condition 2: the service refuses to start.
        for name, client in (
            ("EXECUTE_AZP", "site-tenant1-service"),
            ("PREVIEW_AZP", "ai-agent"),
            ("SESSION_AZP", "site-tenant1-service"),
            ("OPERATOR_AZP", "identity-sync-operator"),
        ):
            with self.subTest(name=name):
                env = {**self.ENV, "IDENTITY_SYNC_OPERATOR_AZP": "identity-sync-operator", "IDENTITY_SYNC_TRIAL_AZP": client}
                with self.assertRaises(ConfigError):
                    load_settings(env)

    def test_trial_list_refuses_site_clients(self) -> None:
        with self.assertRaises(ConfigError):
            load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_AZP": "site-tenant9-service"})

    def test_link_lifespan_is_bounded(self) -> None:
        self.assertEqual(load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_LINK_LIFESPAN": "900"}).trial_link_lifespan, 900)
        for lifespan in ("0", "-5", "43201", "bir saat"):
            with self.subTest(lifespan=lifespan), self.assertRaises(ConfigError):
                load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_LINK_LIFESPAN": lifespan})

    def test_redirect_must_be_a_url(self) -> None:
        settings = load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_REDIRECT_URI": "https://press.example.test/trial/devam/"})
        self.assertEqual(settings.trial_redirect_uri, "https://press.example.test/trial/devam/")
        with self.assertRaises(ConfigError):
            load_settings({**self.ENV, "IDENTITY_SYNC_TRIAL_REDIRECT_URI": "javascript:alert(1)"})


class TrialNotAnAiToolTest(unittest.TestCase):
    def test_the_endpoint_is_not_declared_as_an_ai_tool(self) -> None:
        # Condition 7: only the Press background job calls the endpoint.
        contract = (REPOSITORY / "contracts/identity_sync.openapi.yaml").read_text(encoding="utf-8")
        start = contract.index("  /v1/trial-signups:")
        block = contract[start : contract.index("\n  /", start + 1)]
        self.assertIn("x-ai-tool: false", block)
        for root in ("packages", "apps/platform_core/platform_core/ai", "contracts/ai"):
            folder = REPOSITORY / root
            if not folder.exists():
                continue
            for file in folder.rglob("*"):
                if file.is_file() and file.suffix in {".py", ".json", ".yaml", ".yml", ".md"}:
                    with self.subTest(file=str(file.relative_to(REPOSITORY))):
                        self.assertNotIn("trial-signups", file.read_text(encoding="utf-8", errors="ignore"))


if __name__ == "__main__":
    unittest.main()
