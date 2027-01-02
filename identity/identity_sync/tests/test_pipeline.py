"""End-to-end event processing tests. Network calls go to fake servers.

Expected endpoint names and fields come from sections 2, 5 and 6 of `docs/sozlesmeler.md`.
"""

from __future__ import annotations

import unittest

from identity_sync.events import Event

from . import fakes
from .fakes import ORG_ID, SUBJECT, Stack, keycloak_user
from .pipeline_case import PipelineCase, event
from .pipeline_deletion import AccountDeletionTest
from .pipeline_failures import FailureTest, IdempotencyTest, UnknownOutcomeTest
from .pipeline_recovery import (
    ApprovedPlanTest,
    CrossProcessTest,
    DisableDoesNotNeedMembershipTest,
    InterruptedWorkTest,
    OrganizationPassTest,
    PreviewTest,
)

# The cases in the split modules load from here, so discovery and test names stay the same.
__all__ = [
    "AccountDeletionTest",
    "AmbiguousReadTest",
    "ApprovedPlanTest",
    "CrossProcessTest",
    "DisableDoesNotNeedMembershipTest",
    "FailureTest",
    "FanOutTest",
    "IdempotencyTest",
    "InterruptedWorkTest",
    "OrganizationPassTest",
    "PreviewTest",
    "ProvisionTest",
    "TargetContractTest",
    "UnknownOutcomeTest",
]


class ProvisionTest(PipelineCase):
    def test_verified_member_is_sent_to_press_and_tenant(self) -> None:
        self.add_member()

        result = self.stack.app.processor.handle(event())

        self.assertEqual(result.status, "processed")
        self.assertEqual(result.actions, ("press.ensure_team", "tenant.change_email", "tenant.provision"))
        (team,) = self.stack.press.calls("POST", fakes.PRESS_ENSURE_TEAM)
        self.assertEqual(
            team.json(),
            {
                "issuer": self.stack.issuer,
                "subject": SUBJECT,
                "email": "ayse@example.test",
                "email_verified": True,
                "organization_id": ORG_ID,
                "organization_name": "tenant1",
            },
        )
        (provision,) = self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)
        # Fields come from the `provision` table in contract section 5.
        self.assertEqual(
            provision.json(),
            {
                "issuer": self.stack.issuer,
                "subject": SUBJECT,
                "email": "ayse@example.test",
                "email_verified": True,
                "first_name": "Ayşe",
                "last_name": "Örnek",
                "enabled": True,
            },
        )

    def test_each_target_gets_a_token_with_only_its_own_audience(self) -> None:
        # The service token carries only one `aud` value (contract, section 2).
        self.add_member()

        self.stack.app.processor.handle(event())

        (team,) = self.stack.press.calls("POST", fakes.PRESS_ENSURE_TEAM)
        (provision,) = self.stack.tenant.calls("POST", fakes.TENANT_PROVISION)
        self.assertEqual(team.headers["authorization"], "Bearer token-for:aud-press")
        self.assertEqual(provision.headers["authorization"], "Bearer token-for:aud-site-tenant1")
        admin_reads = self.stack.keycloak.calls("GET", f"{self.stack.keycloak.admin}/users/{SUBJECT}")
        self.assertEqual(admin_reads[0].headers["authorization"], f"Bearer token-for:{fakes.ADMIN_SCOPE}")

    def test_token_request_uses_client_credentials(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event())

        token_calls = self.stack.keycloak.calls("POST", "/realms/platform/protocol/openid-connect/token")
        scopes = sorted(call.form()["scope"][0] for call in token_calls)
        self.assertEqual(scopes, [fakes.ADMIN_SCOPE, "aud-press", "aud-site-tenant1"])
        form = token_calls[0].form()
        self.assertEqual(form["grant_type"], ["client_credentials"])
        self.assertEqual(form["client_id"], ["identity-sync"])
        self.assertEqual(form["client_secret"], ["test-client-secret"])

    def test_token_is_reused_until_it_expires(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event(id_="e-1"))
        self.stack.app.processor.handle(event(id_="e-2"))

        token_calls = self.stack.keycloak.calls("POST", "/realms/platform/protocol/openid-connect/token")
        self.assertEqual(len(token_calls), 3)

    def test_registration_creates_organization_then_team(self) -> None:
        keycloak = self.stack.keycloak
        keycloak.add_user(keycloak_user(), [])
        alias = f"t-{SUBJECT}"

        def create_org(req: fakes.Recorded) -> fakes.Reply:
            self.assertEqual(req.json(), {"name": alias, "alias": alias, "enabled": True})
            return 201, None, {"Location": f"{keycloak.url}{keycloak.admin}/organizations/{ORG_ID}"}

        def add_member(req: fakes.Recorded) -> fakes.Reply:
            self.assertEqual(req.json(), SUBJECT)
            keycloak.memberships[SUBJECT] = [{"id": ORG_ID, "name": alias, "alias": alias}]
            return 201, None

        keycloak.on("GET", f"{keycloak.admin}/organizations", (200, []))
        keycloak.on("POST", f"{keycloak.admin}/organizations", create_org)
        keycloak.on("POST", f"{keycloak.admin}/organizations/{ORG_ID}/members", add_member)

        result = self.stack.app.processor.handle(event())

        self.assertEqual(result.status, "processed")
        self.assertEqual(result.actions, ("keycloak.ensure_organization", "press.ensure_team"))
        (team,) = self.stack.press.calls("POST", fakes.PRESS_ENSURE_TEAM)
        self.assertEqual(team.json()["organization_id"], ORG_ID)

    def test_deleted_user_is_disabled_and_removed(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)

        result = self.stack.app.processor.handle(event("DELETE_ACCOUNT"))

        self.assertEqual(result.status, "processed")
        (removed,) = self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)
        # Source: docs/sozlesmeler.md, section 6. A deleted user's organizations can no longer be
        # read from Keycloak, so the request carries all_organizations instead of organization_id.
        # Press answers 400 to an empty organization_id, so the key must be absent, not null.
        self.assertEqual(
            removed.json(), {"issuer": self.stack.issuer, "subject": SUBJECT, "all_organizations": True}
        )
        (disabled,) = self.stack.tenant.calls("POST", fakes.TENANT_SET_ENABLED)
        self.assertEqual(disabled.json(), {"issuer": self.stack.issuer, "subject": SUBJECT, "enabled": False})

    def test_email_change_renames_the_tenant_user_before_provision(self) -> None:
        # The tenant already knows the user under the old e-mail. Keycloak now has a new one.
        self.stack.tenant.seed_user(self.stack.issuer, SUBJECT, "eski@example.test")
        self.add_member(email="yeni@example.test")

        result = self.stack.app.processor.handle(event("UPDATE_EMAIL"))

        self.assertEqual(result.status, "processed")
        (changed,) = self.stack.tenant.calls("POST", fakes.TENANT_CHANGE_EMAIL)
        self.assertEqual(
            changed.json(), {"issuer": self.stack.issuer, "subject": SUBJECT, "new_email": "yeni@example.test"}
        )
        # Rename first: the tenant rejects provision with 409 EmailMismatch while the old e-mail is linked.
        self.assertEqual([r.path for r in self.stack.tenant.writes()], [fakes.TENANT_CHANGE_EMAIL, fakes.TENANT_PROVISION])
        self.assertEqual(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["email"], "yeni@example.test")

    def test_new_user_without_link_is_provisioned(self) -> None:
        # No link yet: change_email answers 404 IdentityNotFound. That is not a failure. Provision creates the link.
        self.add_member()

        result = self.stack.app.processor.handle(event())

        self.assertEqual(result.status, "processed")
        user = self.stack.tenant.user_of(self.stack.issuer, SUBJECT)
        self.assertEqual((user["email"], user["enabled"]), ("ayse@example.test", True))

    def test_404_without_identity_not_found_is_a_failure(self) -> None:
        # A wrong address also answers 404. Only the tenant's own IdentityNotFound means "no link".
        self.add_member()
        self.stack.tenant.on("POST", fakes.TENANT_CHANGE_EMAIL, (404, {"exc_type": "DoesNotExistError"}))

        result = self.stack.app.processor.handle(event())

        self.assertEqual(result.status, "dead_lettered")
        self.assertIn("tenant.change_email tenant1: HTTP 404", self.stack.app.store.dead_letters()[0].error)

    def test_membership_delete_resolves_organization(self) -> None:
        self.stack.keycloak.add_user(keycloak_user(), [])
        self.stack.keycloak.add_organization(ORG_ID, "tenant1")

        result = self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        self.assertEqual(
            result.actions, ("press.remove_team_member", "tenant.set_enabled", "tenant.revoke_user_installations")
        )
        (removed,) = self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)
        self.assertEqual(removed.json()["organization_id"], ORG_ID)

    def test_disabled_member_is_removed_with_all_organizations(self) -> None:
        # Source: docs/sozlesmeler.md, section 6. Press disables the user and revokes the API keys
        # when it gets all_organizations. A disabled user gets one request, like a deleted user.
        self.add_member(enabled=False)

        self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        (removed,) = self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)
        self.assertEqual(
            removed.json(), {"issuer": self.stack.issuer, "subject": SUBJECT, "all_organizations": True}
        )

    def test_removed_membership_names_one_organization(self) -> None:
        # The user is still enabled and only left one organization. This request never
        # carries all_organizations, so Press does not disable the user.
        self.stack.keycloak.add_user(keycloak_user(), [])
        self.stack.keycloak.add_organization(ORG_ID, "tenant1")

        self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        (removed,) = self.stack.press.calls("POST", fakes.PRESS_REMOVE_MEMBER)
        self.assertEqual(removed.json(), {"issuer": self.stack.issuer, "subject": SUBJECT, "organization_id": ORG_ID})

    def test_empty_organization_id_is_never_sent(self) -> None:
        # Press answers 400 to an empty organization_id; it does not mean "all teams".
        from identity_sync.mapping import PressRemoveTeamMember

        action = PressRemoveTeamMember(issuer=self.stack.issuer, subject=SUBJECT, organization_id="")

        with self.assertRaises(ValueError):
            self.stack.app.press.remove_team_member(action)
        self.assertEqual(self.stack.press.requests, [])

    def test_team_reply_without_team_name_is_unknown(self) -> None:
        # The `ensure_team` reply contains `team` and `created` (contract, section 6).
        self.add_member()
        for reply in ((200, {"message": {"status": "done"}}), (200, {"message": {"team": "", "created": True}})):
            with self.subTest(reply=reply):
                self.stack.press.on("POST", fakes.PRESS_ENSURE_TEAM, reply)
                result = self.stack.app.processor.handle(event(id_=f"t-{reply[1]}"[:40].replace(" ", "")))
                self.assertEqual(result.status, "unknown")

    def test_other_realm_is_ignored(self) -> None:
        self.add_member()
        other = Event(id="e-9", kind="user", type="VERIFY_EMAIL", realm="baska", time=1, user_id=SUBJECT)

        result = self.stack.app.processor.handle(other)

        self.assertEqual(result.status, "ignored")
        self.assertEqual(self.stack.press.writes(), [])

    def test_unhandled_type_is_ignored_without_any_call(self) -> None:
        result = self.stack.app.processor.handle(event("LOGIN"))

        self.assertEqual(result.status, "ignored")
        self.assertEqual(self.stack.keycloak.requests, [])


class AmbiguousReadTest(PipelineCase):
    """An ambiguous Keycloak response must not disable the user."""

    def assert_nothing_disabled(self, result) -> None:
        self.assertEqual(result.status, "dead_lettered")
        self.assertEqual(self.stack.press.writes() + self.stack.tenant.writes(), [])

    def test_404_from_wrong_realm_or_proxy_does_not_disable(self) -> None:
        # The user endpoint returns 404. The realm itself also fails to respond. This does not prove deletion.
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users/{SUBJECT}", (404, None))
        kc.on("GET", f"{kc.admin}/users/count", (404, None))

        self.assert_nothing_disabled(self.stack.app.processor.handle(event()))

    def test_empty_200_does_not_disable(self) -> None:
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users/{SUBJECT}", (200, None))

        self.assert_nothing_disabled(self.stack.app.processor.handle(event()))

    def test_user_without_enabled_field_does_not_disable(self) -> None:
        user = keycloak_user()
        del user["enabled"]
        self.stack.keycloak.add_user(user, [self.org])

        self.assert_nothing_disabled(self.stack.app.processor.handle(event()))

    def test_other_users_representation_does_not_disable(self) -> None:
        kc = self.stack.keycloak
        kc.on("GET", f"{kc.admin}/users/{SUBJECT}", (200, {"id": "baska", "enabled": False}))

        self.assert_nothing_disabled(self.stack.app.processor.handle(event()))

    def test_failed_membership_read_does_not_deprovision(self) -> None:
        kc = self.stack.keycloak
        kc.add_user(keycloak_user(), [self.org])
        kc.add_organization(ORG_ID, "tenant1")
        kc.on("GET", f"{kc.admin}/organizations/members/{SUBJECT}/organizations", (404, None))

        result = self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        self.assert_nothing_disabled(result)

    def test_confirmed_missing_user_is_deprovisioned(self) -> None:
        # The user endpoint returns 404. The realm returns its user count. This proves deletion.
        # An administrator deleted the user. This event type reads the user's state.
        self.stack.keycloak.remove_user(SUBJECT)

        result = self.stack.app.processor.handle(event("USER_DELETE", "admin"))

        self.assertEqual(result.status, "processed")
        self.assertEqual(len(self.stack.keycloak.calls("GET", f"{self.stack.keycloak.admin}/users/count")), 1)


class FanOutTest(unittest.TestCase):
    def setUp(self) -> None:
        # A user that Keycloak disabled. Closing it on each target is independent work,
        # unlike the ordered deletion flow.
        self.stack = Stack(two_tenants=True)
        self.addCleanup(self.stack.close)
        self.stack.keycloak.add_user(keycloak_user(enabled=False), [])

    def test_failing_press_does_not_stop_tenant_disable(self) -> None:
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, (503, None))

        result = self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        self.assertEqual(result.status, "dead_lettered")
        self.assertEqual(len(self.stack.tenant.calls("POST", fakes.TENANT_SET_ENABLED)), 1)
        self.assertEqual(len(self.stack.tenant2.calls("POST", fakes.TENANT_SET_ENABLED)), 1)

    def test_dead_letter_lists_every_failed_step(self) -> None:
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, (403, None))
        self.stack.tenant.on("POST", fakes.TENANT_SET_ENABLED, (404, None))

        self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        (letter,) = self.stack.app.store.dead_letters()
        self.assertIn("press.remove_team_member press: HTTP 403; tenant.set_enabled tenant1: HTTP 404", letter.error)
        self.assertEqual(len(self.stack.tenant2.calls("POST", fakes.TENANT_SET_ENABLED)), 1)


class TargetContractTest(PipelineCase):
    """The fake targets follow the real contracts. These tests check the effect on the targets.

    Sources: contracts/press_tr.openapi.yaml, contracts/platform_core-kimlik.openapi.yaml and
    docs/sozlesmeler.md, section 6.
    """

    def seed_everywhere(self) -> None:
        self.stack.press.seed_member(self.stack.issuer, SUBJECT, "ayse@example.test", ORG_ID, api_keys=2)
        self.stack.press.seed_member(self.stack.issuer, SUBJECT, "ayse@example.test", "o-other")
        self.stack.press.users["ayse@example.test"]["api_keys"] = ["key-0", "key-1"]
        self.stack.tenant.seed_user(self.stack.issuer, SUBJECT, "ayse@example.test")

    def assert_closed_everywhere(self) -> None:
        press_user = self.stack.press.user_of(self.stack.issuer, SUBJECT)
        self.assertEqual(self.stack.press.teams_of(self.stack.issuer, SUBJECT), [])
        self.assertFalse(press_user["enabled"])
        self.assertEqual(press_user["api_keys"], [])
        self.assertFalse(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["enabled"])

    def test_disabled_user_is_closed_on_press_and_keys_are_revoked(self) -> None:
        self.seed_everywhere()
        self.add_member(enabled=False)

        result = self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        self.assertEqual(result.status, "processed")
        self.assert_closed_everywhere()

    def test_deleted_user_is_closed_on_press_and_keys_are_revoked(self) -> None:
        self.seed_everywhere()
        self.stack.keycloak.remove_user(SUBJECT)

        result = self.stack.app.processor.handle(event("DELETE_ACCOUNT"))

        self.assertEqual(result.status, "processed")
        self.assert_closed_everywhere()

    def test_disabled_user_loses_the_phone_installations(self) -> None:
        # Gap list, item 4: a closed user's phone installations are revoked too.
        self.seed_everywhere()
        self.stack.tenant.installations[(self.stack.issuer, SUBJECT)] = ["phone-1", "phone-2"]
        self.add_member(enabled=False)

        result = self.stack.app.processor.handle(event("USER_UPDATE", "admin"))

        self.assertEqual(result.status, "processed")
        self.assertNotIn((self.stack.issuer, SUBJECT), self.stack.tenant.installations)
        (revoked,) = self.stack.tenant.calls("POST", fakes.TENANT_REVOKE_INSTALLATIONS)
        self.assertEqual(revoked.json(), {"issuer": self.stack.issuer, "subject": SUBJECT})

    def test_user_unknown_to_a_tenant_does_not_block_the_event(self) -> None:
        # The tenant answers 404 IdentityNotFound to set_enabled for a user it never had.
        self.stack.keycloak.remove_user(SUBJECT)

        result = self.stack.app.processor.handle(event("DELETE_ACCOUNT"))

        self.assertEqual(result.status, "processed")
        self.assertEqual(self.stack.app.store.dead_letters(), [])

    def test_leaving_one_organization_keeps_the_press_user_and_keys(self) -> None:
        self.seed_everywhere()
        self.stack.keycloak.add_user(keycloak_user(), [])
        self.stack.keycloak.add_organization(ORG_ID, "tenant1")

        result = self.stack.app.processor.handle(event("ORGANIZATION_MEMBERSHIP_DELETE", "admin", org=ORG_ID))

        self.assertEqual(result.status, "processed")
        press_user = self.stack.press.user_of(self.stack.issuer, SUBJECT)
        self.assertEqual(self.stack.press.teams_of(self.stack.issuer, SUBJECT), ["o-other"])
        self.assertTrue(press_user["enabled"])
        self.assertEqual(press_user["api_keys"], ["key-0", "key-1"])
        self.assertFalse(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["enabled"])

    def test_verified_member_ends_up_in_team_and_tenant(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event())

        self.assertEqual(self.stack.press.teams_of(self.stack.issuer, SUBJECT), [ORG_ID])
        self.assertTrue(self.stack.tenant.user_of(self.stack.issuer, SUBJECT)["enabled"])

    def test_same_event_content_twice_leaves_one_user_and_one_membership(self) -> None:
        self.add_member()

        self.stack.app.processor.handle(event(id_="e-1"))
        self.stack.app.processor.handle(event(id_="e-2"))

        self.assertEqual(len(self.stack.tenant.users), 1)
        self.assertEqual(len(self.stack.press.teams[ORG_ID]["members"]), 1)

    def test_success_body_of_another_shape_is_unknown(self) -> None:
        # Exact success bodies come from the target contracts. Anything else is not a success.
        self.add_member()
        wrong = {
            fakes.TENANT_PROVISION: {"message": {"user": "ayse@example.test", "enabled": False, "linked": True}},
            fakes.TENANT_CHANGE_EMAIL: {"message": {"user": "baska@example.test"}},
        }
        for index, (path, body) in enumerate(wrong.items()):
            with self.subTest(path=path):
                self.stack.tenant.on("POST", path, (200, body))
                result = self.stack.app.processor.handle(event(id_=f"w-{index}"))
                self.assertEqual(result.status, "unknown")
                self.stack.tenant.on("POST", path, fakes.DONE)

    def test_remove_reply_that_still_reports_membership_is_unknown(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)
        self.stack.press.on("POST", fakes.PRESS_REMOVE_MEMBER, (200, {"message": {"team": None, "member": True}}))

        self.assertEqual(self.stack.app.processor.handle(event("DELETE_ACCOUNT")).status, "unknown")

    def test_disable_reply_that_reports_enabled_is_unknown(self) -> None:
        self.stack.keycloak.remove_user(SUBJECT)
        reply = (200, {"message": {"user": "ayse@example.test", "enabled": True}})
        self.stack.tenant.on("POST", fakes.TENANT_SET_ENABLED, reply)

        self.assertEqual(self.stack.app.processor.handle(event("DELETE_ACCOUNT")).status, "unknown")


if __name__ == "__main__":
    unittest.main()
