# SPDX-License-Identifier: MIT
"""CC-P536 (SIZE-CC-44): press_ops.py stays split by responsibility under the 999-line ceiling.

Tests verify:
1. `press_ops.py` and every extracted module stay at or under 999 lines and out of the large-file baseline.
2. Public names, runtime schemas, contract validation, two-company isolation, unauthorized principal rejection
   and unknown-outcome waiting on timeout all keep working through the `Toolbox` entry point.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import unittest

import support
from press_ai import press_ops
from press_ai.config import Config
from press_ai.contract import Contract
from press_ai.delegation import DelegatedGrant
from press_ai.errors import ApprovalError, ConfigError, PreconditionError, PressError
from press_ai.tools import Context, Toolbox, implemented_schemas
from support import PressCase, approve, make_config

PACKAGE = support.PACKAGE
REPO = os.path.dirname(os.path.dirname(PACKAGE))
BASELINE_FILE = os.path.join(REPO, "dev", "ai_readiness", "file_length_baseline.json")
LINE_LIMIT = 999

SPLIT_MODULES = (
    "tools/press-ai/press_ai/press_ops.py",
    "tools/press-ai/press_ai/press_reads.py",
    "tools/press-ai/press_ai/press_preconditions.py",
    "tools/press-ai/press_ai/press_mutations.py",
    "tools/press-ai/press_ai/press_tracking.py",
)

EXPECTED_PUBLIC_NAMES = {
    "APP",
    "BOOL",
    "BOTH",
    "Checks",
    "DOCNAME",
    "LIMIT",
    "MUTATIONS",
    "Mutation",
    "OPERATOR",
    "PRECONDITIONS",
    "READS",
    "ReadOp",
    "SITE",
    "TEAM",
    "TRACKERS",
    "TRIAGE_SCHEMA",
    "backup_age_verdict",
    "https_probe",
    "implemented_schemas",
    "object_schema",
    "press_execute",
    "press_propose",
    "press_read",
    "press_track",
    "press_triage_build",
    "read",
    "verify_backup_recency",
}

EXPECTED_READ_IDS = {
    "agent_job.get",
    "agent_job.list",
    "app_source.branches",
    "bench.list",
    "build.get",
    "deploy.status",
    "deploy_candidate.get",
    "deploy_candidate.list",
    "error_log.list",
    "press.version",
    "press_settings.flags",
    "release_group.dependencies",
    "release_group.get",
    "release_group.list",
    "server.get",
    "server.list",
    "site.backups",
    "site.create_options",
    "site.get",
    "site.https_check",
    "site.jobs",
    "team.context",
}

EXPECTED_MUTATION_IDS = {
    "app_release.create",
    "build.start",
    "deploy.start",
    "deploy_candidate.create",
    "release_group.add_app",
    "release_group.create",
    "site.backup",
    "site.install_app",
    "site.migrate",
}


def _count_lines(path: str) -> int:
    with open(path, "rb") as handle:
        content = handle.read()
    return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


class PressOpsSplitTests(unittest.TestCase):
    def test_cc_p536_a_press_ops_and_parts_stay_within_line_limit(self):
        for rel_path in SPLIT_MODULES:
            full_path = os.path.join(REPO, rel_path)
            self.assertTrue(os.path.isfile(full_path), f"missing module: {rel_path}")
            line_count = _count_lines(full_path)
            self.assertGreater(line_count, 0, rel_path)
            self.assertLessEqual(line_count, LINE_LIMIT, f"{rel_path} has {line_count} lines")

        if os.path.isfile(BASELINE_FILE):
            with open(BASELINE_FILE, encoding="utf-8") as handle:
                baseline_entries = json.load(handle).get("files", {})
            for rel_path in SPLIT_MODULES:
                self.assertNotIn(rel_path, baseline_entries)

    def test_cc_p536_b_public_names_and_contract_schemas_stay_identical(self):
        missing = sorted(name for name in EXPECTED_PUBLIC_NAMES if not hasattr(press_ops, name))
        self.assertEqual(missing, [])
        self.assertEqual(set(press_ops.READS), EXPECTED_READ_IDS)
        self.assertEqual(set(press_ops.MUTATIONS), EXPECTED_MUTATION_IDS)

        contract = Contract(os.path.join(PACKAGE, "contracts"))
        errors = contract.validate(
            implemented_schemas(),
            None,
            None,
            {op_id: mutation.preconditions for op_id, mutation in press_ops.MUTATIONS.items()},
        )
        self.assertEqual(errors, [])


class SizeCc44IsolationAndAuthorityTests(PressCase):
    PRINCIPAL = "team"
    TEAM = "team-size-cc-44-a"
    MUTATIONS = ("site.backup", "release_group.create")

    def setUp(self):
        super().setUp()
        self.site_a = "size-cc-44-a.example.test"
        self.group_a = "bench-size-cc-44-a"
        self.team_b = "team-size-cc-44-b"
        base_group = dict(self.fake.groups["bench-0042"], name=self.group_a, title="size-cc-44-a", team=self.TEAM)
        self.fake.groups[self.group_a] = base_group
        self.fake.group_apps[self.group_a] = [dict(row) for row in self.fake.group_apps["bench-0042"]]
        self.fake.group_servers[self.group_a] = list(self.fake.group_servers["bench-0042"])
        base_site = dict(
            self.fake.sites["school.example.test"],
            name=self.site_a,
            host_name=self.site_a,
            group=self.group_a,
            team=self.TEAM,
        )
        self.fake.sites[self.site_a] = base_site
        self.fake.backups[self.site_a] = []

    def _delegated_toolbox(self, team_name: str, user_email: str, token: str) -> tuple[Context, Toolbox]:
        settings = {
            "approval": {"state_dir": self.home.path("state")},
            "press": {
                "base_url": self.server.url,
                "principal": "team",
                "identity": "delegated",
                "team": team_name,
                "credentials": {"source": "delegated_grant"},
                "timeout_seconds": 5,
                "enabled_mutations": list(self.MUTATIONS),
                "allow_insecure_loopback": True,
            },
        }
        ctx = Context(Config(settings), clock=self.clock)
        ctx.delegate(
            DelegatedGrant(
                access_token=token,
                user=user_email,
                target=self.server.url,
                issuer=self.server.url,
                expires_at=self.clock() + dt.timedelta(minutes=10),
            )
        )
        return ctx, Toolbox(ctx)

    def test_cc_p536_b_two_companies_unauthorized_role_and_timeout_via_toolbox(self):
        token_a = "pressoauth" + "SizeCc44CompanyA0001"
        token_b = "pressoauth" + "SizeCc44CompanyB0002"
        self.fake.oauth_tokens = {
            token_a: "member-a@size-cc-44.example.test",
            token_b: "member-b@size-cc-44.example.test",
        }
        ctx_a, toolbox_a = self._delegated_toolbox(self.TEAM, "member-a@size-cc-44.example.test", token_a)
        _, toolbox_b = self._delegated_toolbox(self.team_b, "member-b@size-cc-44.example.test", token_b)

        # Company A reads and proposes/executes/tracks a backup on its own site through Toolbox.
        read_out = toolbox_a.call("press_read", {"operation": "site.get", "params": {"site": self.site_a}})
        self.assertEqual(read_out["result"]["untrusted_data"]["site"]["name"], self.site_a)
        self.assertNotIn("owner@example.test", json.dumps(read_out))

        proposal = toolbox_a.call("press_propose", {"operation": "site.backup", "params": {"site": self.site_a}})
        self.assertEqual(proposal["state"], "pending")
        approve(ctx_a, proposal["proposal_id"])

        # Company B cannot read Company A's site or execute/track Company A's approved proposal.
        self.fake.member_teams = {self.team_b}
        self.fake.default_team = self.team_b
        with self.assertRaises(PressError) as denied_read:
            toolbox_b.call("press_read", {"operation": "site.get", "params": {"site": self.site_a}})
        self.assertEqual(denied_read.exception.kind, "permission")
        with self.assertRaises(ApprovalError) as denied_exec:
            toolbox_b.call("press_execute", {"proposal_id": proposal["proposal_id"]})
        self.assertEqual(denied_exec.exception.code, "authority_changed")

        # Silent team fallback (non-member of Company A) is blocked by team.resolved_matches_config.
        with self.assertRaises(PreconditionError) as fallback_blocked:
            toolbox_a.call(
                "press_propose",
                {
                    "operation": "release_group.create",
                    "params": {
                        "title": "size-cc-44-unauthorized",
                        "version": "Version 16",
                        "cluster": "Default",
                        "apps": [{"app": "frappe", "source": "SRC-frappe-1"}],
                    },
                },
            )
        failed_checks = [c["id"] for c in fallback_blocked.exception.details["checks"] if c["ok"] is not True]
        self.assertIn("team.resolved_matches_config", failed_checks)

        # Unauthorized principal (team trying operator-only read and mutation) is rejected.
        with self.assertRaises(ConfigError) as wrong_read_role:
            toolbox_a.call("press_read", {"operation": "error_log.list", "params": {}})
        self.assertEqual(wrong_read_role.exception.code, "wrong_principal")
        _, op_mut_cfg = make_config(self.home, self.server.url, team=self.TEAM, mutations=("build.start",))
        with self.assertRaises(ConfigError) as wrong_mut_role:
            Toolbox(Context(op_mut_cfg, clock=self.clock)).call(
                "press_propose", {"operation": "build.start", "params": {"deploy_candidate": "cand-size-cc-44"}}
            )
        self.assertEqual(wrong_mut_role.exception.code, "wrong_principal")

        # Restore Company A membership and verify normal execution + tracking to succeeded.
        self.fake.member_teams = {self.TEAM}
        self.fake.default_team = self.TEAM
        executed = toolbox_a.call("press_execute", {"proposal_id": proposal["proposal_id"]})
        self.assertEqual(executed["state"], "accepted")
        self.assertEqual(toolbox_a.call("press_track", {"proposal_id": proposal["proposal_id"]})["state"], "in_progress")
        for job_row in self.fake.jobs.values():
            if job_row.get("site") == self.site_a and job_row.get("job_type") == "Backup Site":
                job_row["status"] = "Success"
        self.assertEqual(toolbox_a.call("press_track", {"proposal_id": proposal["proposal_id"]})["state"], "succeeded")

        # Timeout during execution puts the AI mutation into unknown waiting state while normal reads continue.
        second = toolbox_a.call("press_propose", {"operation": "site.backup", "params": {"site": self.site_a}})
        approve(ctx_a, second["proposal_id"])
        ctx_a.press().config.timeout = 1
        self.fake.delay["press.api.site.backup"] = 2
        timed_out = toolbox_a.call("press_execute", {"proposal_id": second["proposal_id"]})
        self.assertEqual(timed_out["state"], "unknown")
        self.fake.delay.clear()
        ctx_a.press().config.timeout = 5
        still_readable = toolbox_a.call("press_read", {"operation": "site.get", "params": {"site": self.site_a}})
        self.assertEqual(still_readable["result"]["untrusted_data"]["site"]["status"], "Active")
        with self.assertRaises(PreconditionError) as retry_blocked:
            toolbox_a.call("press_propose", {"operation": "site.backup", "params": {"site": self.site_a}})
        blocked_ids = [c["id"] for c in retry_blocked.exception.details["checks"] if c["ok"] is not True]
        self.assertIn("proposal.no_unknown_outcome", blocked_ids)


if __name__ == "__main__":
    unittest.main()
