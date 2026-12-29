# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the closure periods and the real erasure setting (CC-P760, part 1).

Two periods replace the 30 day retention setting: a 32 day withdrawal period and a 180 day backup
erasure period. Real erasure starts turned off. While it is off, the manual erasure endpoint refuses
and deletes nothing. A migration keeps old deletion dates at least six calendar months after closure.
The tests reuse the in-memory Press of CC-30 and CC-P225. All data is invented.
"""

import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import test_cc_30 as closure_base
import test_cc_p225 as erasure_base

SETTINGS = Path(__file__).resolve().parents[1] / "press_tr/press_identity/custom/press_settings.json"
REAL_ERASURE = "custom_ptr_real_erasure_enabled"


def setting_fields() -> dict:
	return {field["fieldname"]: field for field in json.loads(SETTINGS.read_text())["custom_fields"]}


class ClosurePeriodDefaultsTest(unittest.TestCase):
	setUp = closure_base.OrganizationClosureTest.setUp
	close_event = closure_base.OrganizationClosureTest.close_event

	def test_defaults_are_32_withdrawal_days_180_backup_days_and_real_erasure_off(self):
		fields = setting_fields()
		self.assertNotIn("custom_ptr_closure_retention_days", fields)
		self.assertEqual(fields["custom_ptr_closure_withdrawal_days"]["default"], "32")
		self.assertEqual(fields["custom_ptr_backup_erasure_days"]["default"], "180")
		self.assertEqual(fields[REAL_ERASURE]["fieldtype"], "Check")
		self.assertEqual(fields[REAL_ERASURE]["default"], "0")
		# Press Settings was never saved, so the closure reads the field defaults.
		framework = self.framework
		framework.db.get_single_value = lambda doctype, field: None
		framework.get_meta = lambda doctype: SimpleNamespace(
			get_field=lambda name: SimpleNamespace(default=fields[name]["default"])
		)
		framework.enqueue = Mock()

		self.close_event("org-a")

		[record] = self.press.records.values()
		self.assertEqual(record["delete_on"], self.press.clock_time.date() + timedelta(days=32 + 180))


class RealErasureSettingTest(unittest.TestCase):
	today = erasure_base.TenantErasureTest.today
	start = erasure_base.TenantErasureTest.start
	erase = erasure_base.TenantErasureTest.erase

	def test_b4_manual_erasure_is_refused_while_real_erasure_is_off(self):
		self.start(delete_on=date(2026, 12, 1))
		self.settings = {REAL_ERASURE: int(setting_fields()[REAL_ERASURE]["default"])}

		with self.assertRaises(erasure_base.Refused):
			self.erase()

		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(self.press.snapshots_dropped, [])
		self.assertEqual(self.press.cleaned_servers, [])
		self.assertEqual({row["files_availability"] for row in self.press.tables["Site Backup"]}, {"Available"})
		self.assertEqual(len(self.press.tables["Site Config"]), 18)
		self.assertEqual(len(self.keycloak.clients), 6)
		self.assertEqual(self.keycloak.requests, [])
		self.assertEqual(self.press.tables["PTR Tenant Erasure"], [])
		self.assertEqual(self.press.checked_teams, [])

	def test_old_closure_deletion_date_is_not_earlier_than_six_calendar_months(self):
		self.start(delete_on=None)
		closures = self.press.tables["PTR Organization Closure"]
		closures[:] = [
			# Closed under the old 30 day setting. Moves to six calendar months after closure.
			{"name": "old-short", "closed_at": datetime(2026, 8, 31, 15, 0), "delete_on": date(2026, 9, 30)},
			# A later date stays as it is.
			{"name": "old-later", "closed_at": datetime(2026, 11, 2, 8, 0), "delete_on": date(2027, 7, 1)},
			{"name": "no-date", "closed_at": datetime(2026, 12, 20, 8, 0), "delete_on": None},
		]
		removed = []
		self.framework.delete_doc_if_exists = lambda doctype, name: removed.append((doctype, name))
		erasure_base.load(
			"press_tr.press_identity.closure_periods", erasure_base.APP / "press_identity" / "closure_periods.py"
		)
		migration = erasure_base.load(
			"press_tr.patches.keep_closure_deletion_after_contract_floor",
			erasure_base.APP / "patches" / "keep_closure_deletion_after_contract_floor.py",
		)

		migration.execute()
		migration.execute()

		self.assertEqual(
			{row["name"]: row["delete_on"] for row in closures},
			{"old-short": date(2027, 2, 28), "old-later": date(2027, 7, 1), "no-date": date(2027, 6, 20)},
		)
		self.assertEqual(
			removed, [("Custom Field", "Press Settings-custom_ptr_closure_retention_days")] * 2
		)


if __name__ == "__main__":
	unittest.main()
