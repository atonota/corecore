# SPDX-License-Identifier: MIT
"""SU-13: the Suite source and distribution inventory is tied to the pinned release.

deploy/parity/source_inventory.json records the license, source, commit, change state and the
license review before customer exposure of Suite. "parity.py build" refuses to build while a
row or a field is missing. Each test works on an isolated copy of the files it reads.
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PARITY = ROOT / "deploy/parity"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "deploy/remote"))
sys.path.insert(0, str(PARITY))

import parity  # noqa: E402
import source_inventory  # noqa: E402

FILES = (
    "deploy/parity/source_inventory.json",
    "deploy/parity/release.env",
    "deploy/images/tenant-trial.Dockerfile",
    "dev/Dockerfile.tenant",
    "docs/decisions/0053-suite-trial.md",
)


class SuiteInventoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="su_13-"))
        self.addCleanup(shutil.rmtree, self.root)
        for name in FILES:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.root / name)
        self.path = self.root / "deploy/parity/source_inventory.json"

    def edit(self, change):
        inventory = json.loads(self.path.read_text(encoding="utf-8"))
        change(inventory)
        self.path.write_text(json.dumps(inventory), encoding="utf-8")

    def test_suite_row_records_license_source_commit_change_state_and_review(self):
        self.assertEqual(source_inventory.problems(ROOT), [])
        row = source_inventory.rows(ROOT)["suite"]
        self.assertEqual(row["license"], "AGPL-3.0")
        self.assertEqual(row["source"], "https://github.com/frappe/suite")
        self.assertEqual(row["commit"], parity.pins()["PARITY_SUITE_COMMIT"])
        self.assertIs(row["modified"], False)
        self.assertIs(row["customer_exposure"], False)
        self.assertIn(row["license_review"]["status"], ("pending", "approved"))
        self.assertTrue((ROOT / row["license_review"]["record"]).is_file())

    def test_missing_row_or_field_fails_the_check_and_the_release_build(self):
        broken = {
            "row": lambda inventory: inventory["apps"].clear(),
            "license": lambda inventory: inventory["apps"][0].pop("license"),
            "source": lambda inventory: inventory["apps"][0].update(source="https://example.test/suite"),
            "commit": lambda inventory: inventory["apps"][0].update(commit="0" * 40),
            "modified": lambda inventory: inventory["apps"][0].pop("modified"),
            "changed source": lambda inventory: inventory["apps"][0].update(modified=True),
            "review": lambda inventory: inventory["apps"][0].pop("license_review"),
            "exposure": lambda inventory: inventory["apps"][0].update(customer_exposure=True),
        }
        original = self.path.read_text(encoding="utf-8")
        for case, change in broken.items():
            with self.subTest(case):
                self.path.write_text(original, encoding="utf-8")
                self.edit(change)
                self.assertNotEqual(source_inventory.problems(self.root), [])
                with patch.object(sys, "stdout"), patch.object(sys, "stderr"):
                    self.assertEqual(source_inventory.main(["--root", str(self.root)]), 1)
                with patch.object(parity, "BACKEND", self.root), patch.object(parity, "docker") as docker:
                    with self.assertRaisesRegex(parity.ParityError, "source_inventory"):
                        parity.build(pin=False)
                docker.assert_not_called()

    def test_approved_review_opens_customer_exposure(self):
        self.edit(lambda inventory: inventory["apps"][0].update(
            customer_exposure=True,
            license_review={"status": "approved", "record": "docs/decisions/0053-suite-trial.md",
                            "reviewer_role": "product owner", "date": "2027-01-02"}))
        self.assertEqual(source_inventory.problems(self.root), [])


if __name__ == "__main__":
    unittest.main()
