# SPDX-License-Identifier: MIT
"""CC-P183: `atonota-login compare-memberships` compares the two membership sources.

Keycloak organisation membership and the Frappe `PLT Organization Membership` record are kept
apart (AJA-368, AJA-391). No source is the master yet (AJA-392). The command reads both and prints
the differences in both directions. It never writes Keycloak or Frappe.

Expected behaviour comes from task CC-P183:

- CC-P183-A: the user left the Keycloak organisation. The Frappe record stays active. The command
  reports this difference.
- CC-P183-B: a Frappe member is not in the Keycloak organisation. The command reports the
  difference and changes no role.

Each test has its own fake Keycloak admin client and its own membership file. The command runs
through `bin/atonota-login`, the way the DevOps owner starts it. No real Keycloak is reached.
"""

import contextlib
import copy
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atonota_login import keycloak_apply
from atonota_login.keycloak_apply import ApplyError

# Exit codes of compare-memberships: 0 match, 3 differences, 1 error.
DIFFERENT = 3
ERROR = 1

ROLE = "enterprise-sso-required"
ORG_A = "1a2b3c4d-0000-4000-8000-0000000183aa"
ORG_B = "1a2b3c4d-0000-4000-8000-0000000183bb"
STAYS = "6f1c2a9e-0d4b-4c8e-9a51-0000000183a1"
LEFT = "6f1c2a9e-0d4b-4c8e-9a51-0000000183a2"
NEVER_JOINED = "6f1c2a9e-0d4b-4c8e-9a51-0000000183b1"
ONLY_KEYCLOAK = "6f1c2a9e-0d4b-4c8e-9a51-0000000183b2"
# The fake Keycloak never checks the admin sign-in.
UNUSED_BOOTSTRAP_VALUE = "not-used"


class FakeAdmin:
    """Organisations, members and role holders of a fake platform realm. It records every call."""

    def __init__(self, members, holders=()):
        self.members = {organization: set(ids) for organization, ids in members.items()}
        self.holders = {ROLE: set(holders)}
        self.calls = []

    def __call__(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if method != "GET":
            # A write would change the realm. The comparison must never send one.
            if path.endswith("/role-mappings/realm"):
                subject = path.split("/")[2]
                (self.holders[ROLE].add if method == "POST" else self.holders[ROLE].discard)(subject)
            return 204, None
        route, _, query = path.partition("?")
        parts = route.strip("/").split("/")
        if parts[0] != "organizations" or parts[1] not in self.members:
            return 404, None
        if len(parts) == 2:
            return 200, {"id": parts[1], "alias": parts[1]}
        if parts[2:] == ["members"]:
            options = dict(pair.split("=") for pair in query.split("&"))
            start, size = int(options["first"]), int(options["max"])
            ids = sorted(self.members[parts[1]])[start : start + size]
            return 200, [{"id": subject, "email": f"{subject}@example.test"} for subject in ids]
        return 404, None

    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


def membership_file(members, organizations=(ORG_A,)):
    """The file of `bench export-organization-memberships`, the same as the endpoint answer."""
    return {"organizations": list(organizations), "members": list(members)}


def member(subject, membership, organization=ORG_A):
    return {"organization": organization, "subject": subject, "membership": membership}


class CompareCommandTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "bin" / "atonota-login"
        loader = importlib.machinery.SourceFileLoader("atonota_login_command_cc_p183", str(path))
        spec = importlib.util.spec_from_loader("atonota_login_command_cc_p183", loader)
        cls.command = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.command)

    def file_path(self, document):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "memberships.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return str(path)

    def run_command(self, keycloak, document, *arguments, allowed=None):
        allowed = document.get("message", document).get("organizations", []) if allowed is None else allowed
        arguments = [*arguments, *(word for organization in allowed for word in ("--organization", organization))]
        local = {"KC_PUBLIC_URL": "http://identity.localhost:5280", "KC_BOOTSTRAP_ADMIN_USERNAME": "admin",
                 "KC_BOOTSTRAP_ADMIN_PASSWORD": UNUSED_BOOTSTRAP_VALUE}
        loopback = [(2, 1, 6, "", ("127.0.0.1", 0))]
        output, errors = io.StringIO(), io.StringIO()
        caller = mock.Mock(return_value=keycloak)
        with mock.patch.dict("os.environ", local), mock.patch("socket.getaddrinfo", return_value=loopback), \
                mock.patch.object(keycloak_apply, "admin_caller", caller), \
                mock.patch.object(keycloak_apply, "apply_registry") as registry, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = self.command.main(
                ["compare-memberships", "--from-env", "--memberships", self.file_path(document), *arguments])
        registry.assert_not_called()
        self.caller = caller
        return code, output.getvalue(), errors.getvalue()


class TestCCP183LeftKeycloakOrganisation(CompareCommandTest):
    """CC-P183-A: Keycloak lost the member, Frappe kept the record active. The command reports it."""

    def setUp(self):
        # LEFT was removed from the Keycloak organisation. Frappe still holds an active record.
        self.keycloak = FakeAdmin({ORG_A: {STAYS}}, holders=[STAYS, LEFT])
        self.document = membership_file([member(STAYS, "MEM-A-0001"), member(LEFT, "MEM-A-0002")])

    def test_member_who_left_keycloak_is_reported(self):
        code, output, errors = self.run_command(self.keycloak, self.document)
        self.assertEqual(code, DIFFERENT, errors)
        self.assertIn(f"organization {ORG_A}: not in Keycloak: {LEFT} (membership MEM-A-0002)", output)
        self.assertNotIn(STAYS, output)
        self.assertIn("1 difference", output)
        self.assertEqual(self.keycloak.writes(), [])
        # The comparison does not take the extra role away.
        self.assertEqual(self.keycloak.holders[ROLE], {STAYS, LEFT})

    def test_json_report_names_both_directions(self):
        self.keycloak.members[ORG_A].add(ONLY_KEYCLOAK)
        code, output, _ = self.run_command(self.keycloak, self.document, "--json")
        self.assertEqual(code, DIFFERENT)
        report = json.loads(output)
        self.assertEqual(report["not_in_keycloak"],
                         [{"organization": ORG_A, "subject": LEFT, "membership": "MEM-A-0002"}])
        self.assertEqual(report["not_in_frappe"], [{"organization": ORG_A, "subject": ONLY_KEYCLOAK}])
        self.assertNotIn("@example.test", output)

    def test_equal_sources_report_no_difference(self):
        self.keycloak.members[ORG_A].add(LEFT)
        code, output, _ = self.run_command(self.keycloak, self.document)
        self.assertEqual(code, 0)
        self.assertIn("The two membership sources match.", output)


class TestCCP183MemberNotInKeycloak(CompareCommandTest):
    """CC-P183-B: a Frappe member is not in the Keycloak organisation. No role changes."""

    def setUp(self):
        self.keycloak = FakeAdmin({ORG_B: {ONLY_KEYCLOAK}}, holders=[ONLY_KEYCLOAK])
        self.document = membership_file(
            [member(NEVER_JOINED, "MEM-B-0001", ORG_B), member(None, "MEM-B-0002", ORG_B)], [ORG_B])

    def test_difference_is_reported_and_no_role_changes(self):
        before = copy.deepcopy(self.keycloak.holders)
        code, output, errors = self.run_command(self.keycloak, self.document)
        self.assertEqual(code, DIFFERENT, errors)
        self.assertIn(f"organization {ORG_B}: not in Keycloak: {NEVER_JOINED} (membership MEM-B-0001)", output)
        self.assertIn(f"organization {ORG_B}: not in Frappe: {ONLY_KEYCLOAK}", output)
        self.assertIn(f"organization {ORG_B}: no Keycloak account: membership MEM-B-0002", output)
        self.assertEqual(self.keycloak.writes(), [])
        self.assertEqual(self.keycloak.holders, before)
        # Only reads reach Keycloak. No role, user or organisation path is written.
        self.assertTrue(all(method == "GET" for method, _, _ in self.keycloak.calls))

    def test_missing_keycloak_organisation_is_a_difference(self):
        document = membership_file([member(NEVER_JOINED, "MEM-B-0001", ORG_A)], [ORG_A])
        code, output, _ = self.run_command(self.keycloak, document, "--json")
        self.assertEqual(code, DIFFERENT)
        report = json.loads(output)
        self.assertEqual(report["missing_organizations"], [ORG_A])
        self.assertEqual(report["not_in_keycloak"], [])
        self.assertEqual(self.keycloak.writes(), [])

    def test_comparison_refuses_to_send_a_write(self):
        guarded = keycloak_apply.read_only_caller(self.keycloak)
        with self.assertRaises(ApplyError) as raised:
            guarded("DELETE", f"/users/{ONLY_KEYCLOAK}/role-mappings/realm", [{"name": ROLE}])
        self.assertEqual(raised.exception.rule, "read_only")
        self.assertEqual(self.keycloak.calls, [])

    def test_malformed_file_stops_before_keycloak(self):
        for document in ({"organizations": [ORG_B]}, {"organizations": [], "members": []},
                         membership_file([member(NEVER_JOINED, "MEM-B-0001", ORG_A)], [ORG_B]),
                         membership_file([{**member(NEVER_JOINED, "MEM-B-0001", ORG_B), "email": "x@y"}], [ORG_B])):
            with self.subTest(document=document):
                self.keycloak.calls.clear()
                code, _, errors = self.run_command(self.keycloak, document, allowed=[ORG_A, ORG_B])
                self.assertEqual(code, ERROR)
                self.assertIn("invalid_memberships_file", errors)
                self.assertEqual(self.keycloak.calls, [])

    def test_file_naming_another_tenant_organisation_is_refused(self):
        code, output, errors = self.run_command(self.keycloak, self.document, allowed=[ORG_A])
        self.assertEqual(code, ERROR)
        self.assertIn("organization_not_allowed", errors)
        self.assertNotIn(ONLY_KEYCLOAK, output)
        self.caller.assert_not_called()
        self.assertEqual(self.keycloak.calls, [])
        with self.assertRaises(ApplyError) as raised:
            keycloak_apply.compare_memberships(self.keycloak, self.document, [ORG_A])
        self.assertEqual(raised.exception.rule, "organization_not_allowed")
        self.assertEqual(self.keycloak.calls, [])

    def test_user_named_twice_in_one_organisation_is_refused(self):
        document = membership_file(
            [member(NEVER_JOINED, "MEM-B-0001", ORG_B), member(NEVER_JOINED, "MEM-B-0003", ORG_B)], [ORG_B])
        code, _, errors = self.run_command(self.keycloak, document)
        self.assertEqual(code, ERROR)
        self.assertIn("duplicate_user", errors)
        self.assertEqual(self.keycloak.calls, [])

    def test_members_are_read_page_by_page(self):
        many = [f"6f1c2a9e-0d4b-4c8e-9a51-{number:012d}" for number in range(230)]
        self.keycloak.members[ORG_B] = set(many) | {ONLY_KEYCLOAK}
        document = membership_file(
            [member(subject, f"MEM-B-{number:04d}", ORG_B) for number, subject in enumerate(many)], [ORG_B])
        code, output, _ = self.run_command(self.keycloak, document, "--json")
        self.assertEqual(code, DIFFERENT)
        self.assertEqual(json.loads(output)["not_in_frappe"], [{"organization": ORG_B, "subject": ONLY_KEYCLOAK}])
        self.assertEqual(json.loads(output)["not_in_keycloak"], [])

    def test_endpoint_answer_is_accepted_as_the_file(self):
        code, output, _ = self.run_command(self.keycloak, {"message": self.document})
        self.assertEqual(code, DIFFERENT)
        self.assertIn(NEVER_JOINED, output)


if __name__ == "__main__":
    unittest.main()
