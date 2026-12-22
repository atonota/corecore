# SPDX-License-Identifier: MIT
"""Every commit of the old frappesetup backend branch has a recorded decision (AJA-4563).

The product code left the frappesetup repository. Its backend branch still holds commits that
touch the old code folder. The ledger in docs/evidence names each of them and says whether its content
reached this repository, still has to move, or is obsolete. No commit may be lost silently.

    python3 -I -m unittest discover -s deploy/tests
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
READINESS = ROOT / "dev" / "ai_readiness"
LEDGER = ROOT / "docs" / "evidence" / "frappesetup-backend-mapping.json"
REPORT = ROOT / "docs" / "evidence" / "frappesetup-backend-mapping.md"
DECISIONS = {"moved", "to_move", "obsolete"}
SHA = re.compile(r"^[0-9a-f]{40}$")


class FrappesetupBackendMappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
        cls.commits = cls.ledger["commits"]

    def test_source_is_pinned(self):
        source = self.ledger["source"]
        self.assertEqual(source["repository"], "karacaismail/frappesetup")
        self.assertEqual(source["branch"], "backend")
        self.assertRegex(source["tip"], SHA)
        self.assertRegex(source["main"], SHA)
        self.assertRegex(self.ledger["target"]["main"], SHA)

    def test_every_commit_has_one_known_decision(self):
        shas = [row["sha"] for row in self.commits]
        self.assertEqual(len(shas), len(set(shas)))
        for row in self.commits:
            with self.subTest(sha=row["sha"]):
                self.assertRegex(row["sha"], SHA)
                self.assertIn(row["decision"], DECISIONS)
                self.assertTrue(row["subject"].strip())

    def test_open_decisions_give_a_reason_and_a_group(self):
        for row in self.commits:
            if row["decision"] == "moved" and not row.get("reason"):
                continue
            with self.subTest(sha=row["sha"]):
                self.assertTrue(row.get("reason", "").strip())
                if row["decision"] != "moved":
                    self.assertTrue(row.get("group", "").strip())

    def test_totals_match_the_rows(self):
        totals = self.ledger["totals"]
        for decision in DECISIONS:
            with self.subTest(decision=decision):
                count = sum(1 for row in self.commits if row["decision"] == decision)
                self.assertEqual(totals[decision], count)
        self.assertEqual(totals["all"], len(self.commits))
        identity = sum(1 for row in self.commits if row["decision"] != "moved" and row["identity"])
        self.assertEqual(totals["open_identity"], identity)

    def test_report_lists_every_open_commit(self):
        text = REPORT.read_text(encoding="utf-8")
        for row in self.commits:
            if row["decision"] == "moved":
                continue
            with self.subTest(sha=row["sha"]):
                self.assertIn(f"`{row['sha'][:8]}`", text)

    def test_ledger_and_report_avoid_the_forbidden_name(self):
        # D-13 bans one product name everywhere. Quoted commit subjects carry no exception.
        sys.path.insert(0, str(READINESS))
        try:
            from forbidden_name import match_lines
        finally:
            sys.path.remove(str(READINESS))
        for path in (LEDGER, REPORT):
            with self.subTest(path=path.name):
                lines = path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(list(match_lines(lines)), [])


if __name__ == "__main__":
    unittest.main()
