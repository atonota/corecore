# SPDX-License-Identifier: MIT
"""CC-P346: `atonota-login compare-memberships` produces an approval-required remediation proposal.

idpass (whose underlying service is Keycloak) is the single source of truth for organisation
membership. `identity-sync` is the sole writer of Frappe's `PLT Organization Membership` records.
When the two sources diverge, `compare-memberships` stays read-only on Keycloak and prints both
the differences and the remediation proposal requiring human approval.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from atonota_login import keycloak_apply

DIFFERENCES_EXIT_CODE = 3
ERROR_EXIT_CODE = 1
ORG_A = "1a2b3c4d-0000-4000-8000-0000000346aa"
ORG_MISSING = "1a2b3c4d-0000-4000-8000-0000000346ff"
STAYS = "6f1c2a9e-0d4b-4c8e-9a51-0000000346a1"
LEFT = "6f1c2a9e-0d4b-4c8e-9a51-0000000346a2"
ONLY_IDPASS = "6f1c2a9e-0d4b-4c8e-9a51-0000000346b1"
UNUSED_BOOTSTRAP_FIELD = "not-used"


class FakeIdpassAdmin:
    def __init__(self, members_by_org):
        self.members_by_org = {org: set(subs) for org, subs in members_by_org.items()}
        self.calls = []

    def __call__(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if method != "GET":
            return 204, None
        route, _, query = path.partition("?")
        parts = route.strip("/").split("/")
        if parts[0] != "organizations" or parts[1] not in self.members_by_org:
            return 404, None
        if len(parts) == 2:
            return 200, {"id": parts[1], "alias": parts[1]}
        if parts[2:] == ["members"]:
            options = dict(pair.split("=") for pair in query.split("&"))
            start, size = int(options["first"]), int(options["max"])
            ordered = sorted(self.members_by_org[parts[1]])[start : start + size]
            return 200, [{"id": sub, "email": f"{sub}@example.test"} for sub in ordered]
        return 404, None

    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]


class TestCCP346RemediationProposal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli_path = Path(__file__).resolve().parents[1] / "bin" / "atonota-login"
        loader = importlib.machinery.SourceFileLoader("atonota_login_cli_p346", str(cli_path))
        spec = importlib.util.spec_from_loader("atonota_login_cli_p346", loader)
        cls.cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.cli)

    def run_cli(self, keycloak, document, *extra_args, allowed=None):
        allowed = document["organizations"] if allowed is None else allowed
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        memberships_path = Path(temp_dir.name) / "memberships.json"
        memberships_path.write_text(json.dumps(document), encoding="utf-8")

        org_flags = [word for org in allowed for word in ("--organization", org)]
        env = {
            "KC_PUBLIC_URL": "http://identity.localhost:5280",
            "KC_BOOTSTRAP_ADMIN_USERNAME": "admin",
            "KC_BOOTSTRAP_ADMIN_PASSWORD": UNUSED_BOOTSTRAP_FIELD,
        }
        loopback = [(2, 1, 6, "", ("127.0.0.1", 0))]
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict("os.environ", env),
            mock.patch("socket.getaddrinfo", return_value=loopback),
            mock.patch.object(keycloak_apply, "admin_caller", return_value=keycloak),
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            code = self.cli.main(
                [
                    "compare-memberships",
                    "--from-env",
                    "--memberships",
                    str(memberships_path),
                    *org_flags,
                    *extra_args,
                ]
            )
        return code, stdout_buf.getvalue(), stderr_buf.getvalue()

    def test_diverged_sources_produce_pending_approval_proposal_for_every_kind(self):
        keycloak = FakeIdpassAdmin({ORG_A: {STAYS, ONLY_IDPASS}})
        document = {
            "organizations": [ORG_A, ORG_MISSING],
            "members": [
                {"organization": ORG_A, "subject": STAYS, "membership": "MEM-0001"},
                {"organization": ORG_A, "subject": LEFT, "membership": "MEM-0002"},
                {"organization": ORG_A, "subject": None, "membership": "MEM-0003"},
                {"organization": ORG_MISSING, "subject": LEFT, "membership": "MEM-0004"},
            ],
        }
        code, text_out, err_out = self.run_cli(keycloak, document)
        self.assertEqual(code, DIFFERENCES_EXIT_CODE, err_out)
        self.assertEqual(keycloak.writes(), [])
        self.assertIn(f"organization {ORG_A}: not in Keycloak: {LEFT} (membership MEM-0002)", text_out)
        self.assertIn(f"organization {ORG_A}: not in Frappe: {ONLY_IDPASS}", text_out)
        self.assertIn("proposal", text_out)
        self.assertIn("proposal digest:", text_out)
        self.assertNotIn(STAYS, text_out)
        self.assertNotIn("@example.test", text_out)

        code_json, json_out, _ = self.run_cli(keycloak, document, "--json")
        self.assertEqual(code_json, DIFFERENCES_EXIT_CODE)
        parsed = json.loads(json_out)
        remediation = parsed["remediation"]
        self.assertEqual(remediation["source_of_truth"], "idpass")
        self.assertEqual(remediation["writer"], "identity-sync")
        self.assertTrue(remediation["requires_approval"])
        self.assertEqual(remediation["status"], "pending_approval")
        self.assertEqual(
            [entry["operation"] for entry in remediation["actions"]],
            [
                "end_missing_organization_memberships_and_revoke_roles",
                "end_frappe_membership_and_revoke_roles",
                "provision_frappe_membership",
                "end_unlinked_frappe_membership_and_revoke_roles",
            ],
        )

    def test_matching_sources_report_in_sync_without_approval_required(self):
        keycloak = FakeIdpassAdmin({ORG_A: {STAYS}})
        document = {
            "organizations": [ORG_A],
            "members": [{"organization": ORG_A, "subject": STAYS, "membership": "MEM-0001"}],
        }
        code, text_out, _ = self.run_cli(keycloak, document)
        self.assertEqual(code, 0)
        self.assertIn("The two membership sources match.", text_out)
        self.assertNotIn("proposal digest:", text_out)

        code_json, json_out, _ = self.run_cli(keycloak, document, "--json")
        self.assertEqual(code_json, 0)
        remediation = json.loads(json_out)["remediation"]
        self.assertFalse(remediation["requires_approval"])
        self.assertEqual(remediation["status"], "in_sync")
        self.assertIsNone(remediation["proposal_digest"])
        self.assertEqual(remediation["actions"], [])

    def test_partial_or_invalid_approval_options_are_refused(self):
        keycloak = FakeIdpassAdmin({ORG_A: {ONLY_IDPASS}})
        document = {"organizations": [ORG_A], "members": []}
        for bad_flags in (
            ("--approval-id", "app-1"),
            ("--proposal-digest", "a" * 64),
            ("--approval-id", "bad id!", "--proposal-digest", "a" * 64),
            ("--approval-id", "app-1", "--proposal-digest", "not-a-digest"),
        ):
            with self.subTest(bad_flags=bad_flags):
                code, _, _ = self.run_cli(keycloak, document, *bad_flags)
                self.assertNotEqual(code, 0)
        self.assertEqual(keycloak.writes(), [])


if __name__ == "__main__":
    unittest.main()
