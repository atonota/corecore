"""The gateway clears the conversation digest of its usage records after 90 days (G-87, AJA-2500).

The usage record itself stays 365 days. Only `session_id` is emptied. The period is fixed.
A preview chooses the records, and the clear takes back exactly those names. The test with
real records is `platform_core/tests/test_ai_retention_entries.py`.
"""

import inspect
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from platform_core.model_gateway import api, maintenance

NOW = datetime(2026, 12, 1)


class SessionClearTests(unittest.TestCase):
	def run_clear(self, *, batch=(), purge_batch=(), count=0, **kwargs):
		"""Call the gateway function with a stand-in database. Return the outcome and the stand-in."""

		def chosen(filters, *, for_update=False):
			# The purge batch is chosen with the 365 day filter, which has a `result` key.
			rows = purge_batch if "result" in filters else batch
			return [SimpleNamespace(name=name, modified=NOW) for name in rows]

		with (
			patch.object(maintenance, "frappe") as framework,
			patch.object(maintenance, "_require_retention_manager"),
			patch.object(maintenance, "now_datetime", return_value=NOW),
			patch.object(maintenance, "_purge_batch", side_effect=chosen) as batches,
		):
			framework.ValidationError = frappe.ValidationError
			framework.db.count.return_value = count
			outcome = maintenance.clear_usage_sessions(**kwargs)
		return outcome, framework, batches

	def test_period_is_a_fixed_90_days(self):
		self.assertEqual(maintenance.SESSION_DAYS, 90)
		# The caller cannot pass another period.
		self.assertEqual(
			set(inspect.signature(maintenance.clear_usage_sessions).parameters), {"dry_run", "names"}
		)
		_result, framework, _batches = self.run_clear(dry_run=True)

		filters = framework.db.count.call_args.args[1]
		self.assertEqual(filters["attempted_at"], ["<", NOW - timedelta(days=90)])
		self.assertEqual(filters["session_id"], ["is", "set"])

	def test_preview_returns_names_and_writes_nothing(self):
		outcome, framework, _batches = self.run_clear(dry_run=True, batch=["u-1", "u-2"], count=3)

		self.assertEqual(outcome, {"eligible": 3, "cleared": 0, "names": ["u-1", "u-2"]})
		framework.db.set_value.assert_not_called()
		framework.get_doc.assert_not_called()

	def test_preview_skips_the_records_the_purge_deletes_anyway(self):
		_result, framework, batches = self.run_clear(dry_run=True, purge_batch=["old-1"])

		chosen_filters = batches.call_args_list[-1].args[0]
		self.assertEqual(chosen_filters["name"], ["not in", ["old-1"]])
		self.assertEqual(framework.db.count.call_args.args[1]["name"], ["not in", ["old-1"]])

	def test_clear_empties_only_the_digest_of_the_previewed_names(self):
		outcome, framework, batches = self.run_clear(
			dry_run=False, names=["u-1", "u-2"], batch=["u-1", "u-2"]
		)

		self.assertTrue(batches.call_args.kwargs["for_update"])
		framework.db.set_value.assert_called_once_with(
			maintenance.USAGE_LOG, {"name": ["in", ["u-1", "u-2"]]}, "session_id", None, update_modified=False
		)
		framework.delete_doc.assert_not_called()
		self.assertEqual(outcome["cleared"], 2)

	def test_clear_refuses_a_changed_selection_and_writes_nothing(self):
		with self.assertRaises(frappe.ValidationError):
			self.run_clear(dry_run=False, names=["u-1", "u-2"], batch=["u-1"])

	def test_clear_refuses_names_that_are_not_a_preview(self):
		for names in (None, "u-1", ["u-1", "u-1"], [""], [7]):
			with self.subTest(names=names), self.assertRaises(frappe.ValidationError):
				self.run_clear(dry_run=False, names=names)

	def test_the_shared_module_offers_the_function(self):
		self.assertIs(api.clear_usage_sessions, maintenance.clear_usage_sessions)


if __name__ == "__main__":
	unittest.main()
