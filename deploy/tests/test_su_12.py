# SPDX-License-Identifier: MIT
"""SU-12: the Suite upgrade rollback drill runs on a separate trial copy with fake data.

SU-12-A: the copy is restored from the backup with the previous image; the eight products match.
SU-12-B: a share lost for one of two companies is reported; a role without rights gets nothing.
A fake bench and a fake Frappe stand in for the containers. No Docker or live system is used.
"""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))
PRODUCTS = ("Drive", "Writer", "Sheets", "Slides", "Draw", "Meet", "Mail", "Calendar")
BACKUP = ("sites/su-12/db.sql.gz", "sites/su-12/files.tar", "sites/su-12/private-files.tar")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


drill = load("suite_rollback_drill_under_test", "deploy/suite_rollback_drill.py")
fingerprint = load("suite_rollback_under_test", "apps/platform_core/platform_core/setup/suite_rollback.py")


def fake_frappe(shares, roles=("System Manager",)):
    """Two companies, each with one record of every product; `shares` lists the companies shared."""
    frappe = ModuleType("frappe")
    doctypes = {product: [f"{product} Item"] for product in PRODUCTS}
    link = SimpleNamespace(fieldname="company", options="Company")
    rows = [{"name": f"{company}-1", "company": company} for company in ("company-a", "company-b")]

    def get_all(doctype, filters=None, fields=None, pluck=None, order_by=None):
        if doctype == "DocType":
            return list(doctypes[filters["module"]])
        if doctype == "DocShare":
            wanted = filters["share_doctype"][1]
            return [{"share_doctype": d, "share_name": f"{c}-1", "user": f"member@{c}.example", "read": 1}
                    for d in wanted for c in shares]
        if doctype in ("DocPerm", "Custom DocPerm", "User Permission"):
            return [{"parent": d, "role": "Suite User", "read": 1} for d in filters[next(iter(filters))][1]
                    if doctype == "DocPerm"]
        return [dict(row) for row in rows]

    def only_for(role):
        if role not in roles:
            raise PermissionError(role)

    frappe.get_all = get_all
    frappe.only_for = only_for
    frappe.get_meta = lambda doctype: SimpleNamespace(get_link_fields=lambda: [link],
                                                      get_dynamic_link_fields=lambda: [])
    frappe.db = SimpleNamespace(count=lambda doctype: len(rows))
    return frappe


def snapshot(frappe):
    with patch.dict(sys.modules, {"frappe": frappe}):
        return fingerprint.product_snapshot()


class FakeBench:
    """Runs drill steps: records each command with the image tag it ran under."""

    def __init__(self, copy_snapshot):
        self.copy_snapshot = copy_snapshot
        self.calls = []

    def __call__(self, argv, stdin=None):
        self.calls.append((os.environ.get("FS_STACK_IMAGE_TAG"), argv))
        if argv[:2] == ["bench", "--site"] and argv[3] == "execute":
            return drill.json.dumps(self.copy_snapshot) + "\n"
        return ""


class SuiteRollbackDrillTests(unittest.TestCase):
    def setUp(self):
        self.before = snapshot(fake_frappe(shares=("company-a", "company-b")))

    def test_rollback_copy_restores_backup_with_previous_image_and_eight_products_match(self):
        bench = FakeBench(self.before)
        with patch.dict(os.environ, {"FS_STACK_IMAGE_TAG": "su-12-new"}):
            drill_report = drill.verify(bench, self.before, BACKUP, "su-12-rollback.localhost", "su-12-old")
            self.assertEqual(os.environ["FS_STACK_IMAGE_TAG"], "su-12-new")

        self.assertEqual(drill_report["problems"], [])
        self.assertTrue(drill_report["ok"])
        self.assertEqual(sorted(drill_report["after"]), sorted(PRODUCTS))
        self.assertEqual(self.before["Writer"]["objects"], {"Writer Item": 2})
        self.assertEqual({tag for tag, _ in bench.calls}, {"su-12-old"})
        commands = [argv for _, argv in bench.calls]
        self.assertIn(drill.CREATE, commands[0])
        self.assertEqual(commands[1][-4:], ["su-12-rollback.localhost", *BACKUP])
        self.assertEqual(commands[2][:5], ["bench", "--site", "su-12-rollback.localhost", "execute", drill.SNAPSHOT])
        self.assertIn(drill.DROP, commands[3])
        self.assertTrue(all("su-12.localhost" not in argv for argv in commands))

    def test_rollback_reports_lost_company_share_and_refuses_unauthorized_role(self):
        after = snapshot(fake_frappe(shares=("company-a",)))
        drill_report = drill.verify(FakeBench(after), self.before, BACKUP, "su-12-rollback.localhost", "su-12-old")

        self.assertFalse(drill_report["ok"])
        self.assertEqual(drill_report["problems"], [f"{product}: permissions differ" for product in PRODUCTS])
        with self.assertRaises(PermissionError):
            snapshot(fake_frappe(shares=("company-a",), roles=("Suite User",)))
        for unsafe in ("su-12.localhost", "tenant1.localhost"):
            with self.assertRaises(drill.DrillError):
                drill.verify(FakeBench(after), self.before, BACKUP, unsafe, "su-12-old")
        empty = {product: {"objects": {}} for product in PRODUCTS}
        self.assertIn("Mail: no Suite DocType before the upgrade", drill.compare(empty, self.before))


if __name__ == "__main__":
    unittest.main()
