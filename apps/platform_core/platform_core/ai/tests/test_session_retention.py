"""The retention command clears the conversation digest after 90 days (G-87, AJA-2500).

Decision AJA-5650: conversation content is never stored. Conversation metadata stays 90 days.
The metadata is the `session_id` digest of "AI Action Log" and "AI Usage Log" records.
The records themselves stay 365 days. The 90 days are fixed. A caller cannot change them.
The test with real records is `platform_core/tests/test_ai_retention_entries.py`.
"""

import inspect
import unittest
from unittest.mock import Mock, patch

import frappe

from platform_core.ai import retention

OWN = {"logs": ["old-log"], "logs_waiting": 1, "proposals": [], "proposals_waiting": 0}
SESSIONS = {"names": ["log-1", "log-2"], "waiting": 3}


class Gateway:
	"""Stand-ins for the gateway's two shared functions. They record every call."""

	def __init__(self, usage=("u-old",), sessions=("u-1", "u-2"), *, fail_clear=None):
		self.usage, self.sessions, self.fail_clear = list(usage), list(sessions), fail_clear
		self.clears: list[list[str]] = []
		self.deletes: list[list[str]] = []

	def purge_usage_logs(self, *, dry_run: bool = False, names=None) -> dict:
		if dry_run:
			return {"eligible": len(self.usage), "deleted": 0, "names": list(self.usage)}
		self.deletes.append(list(names))
		return {"eligible": len(self.usage), "deleted": len(names), "names": list(names)}

	def clear_usage_sessions(self, *, dry_run: bool = False, names=None) -> dict:
		if dry_run:
			return {"eligible": len(self.sessions) + 1, "cleared": 0, "names": list(self.sessions)}
		if self.fail_clear is not None:
			raise self.fail_clear
		self.clears.append(list(names))
		return {"eligible": len(self.sessions) + 1, "cleared": len(names), "names": list(names)}


class SessionRetentionTests(unittest.TestCase):
	def run_purge(self, gateway=None, *, sessions=SESSIONS, call=None, **kwargs):
		gateway = gateway or Gateway()
		module = Mock(spec=["purge_usage_logs", "clear_usage_sessions"])
		module.purge_usage_logs = gateway.purge_usage_logs
		module.clear_usage_sessions = gateway.clear_usage_sessions
		with (
			patch.object(retention.frappe, "only_for"),
			patch.object(retention.store, "select_expired", return_value=dict(OWN)),
			patch.object(retention.store, "select_old_sessions", return_value=dict(sessions)) as select,
			patch.object(retention.store, "delete_selected") as delete,
			patch.object(retention.store, "clear_sessions", side_effect=lambda names: len(names)) as clear,
			patch("platform_core.model_gateway.api", module, create=True),
			patch.dict("sys.modules", {"platform_core.model_gateway.api": module}),
		):
			outcome = (call or retention.purge)(**kwargs)
		return outcome, SimpleCalls(select=select, delete=delete, clear=clear, gateway=gateway)

	def test_the_period_is_a_fixed_90_days(self):
		self.assertEqual(retention.SESSION_DAYS, 90)
		for function in (retention.purge, retention.select, retention.purge_from_web):
			self.assertFalse(
				[name for name in inspect.signature(function).parameters if "session" in name], function
			)
		_result, calls = self.run_purge(older_than_days=800)

		# A longer log period does not change the 90 days. The chosen log deletes are skipped.
		calls.select.assert_called_once_with(90, retention.BATCH_SIZE, ["old-log"])

	def test_preview_counts_the_digests_to_clear_apart_from_the_deletes(self):
		outcome, calls = self.run_purge()

		self.assertEqual(
			outcome["sessions"],
			{
				"session_days": 90,
				"logs": 2,
				"logs_waiting": 3,
				"logs_cleared": 0,
				"usage_logs": {"status": "ok", "eligible": 3, "to_clear": 2, "cleared": 0},
			},
		)
		self.assertEqual(outcome["logs"], 1)
		calls.clear.assert_not_called()
		self.assertEqual(calls.gateway.clears, [])

	def test_delete_run_clears_exactly_the_previewed_digests(self):
		outcome, calls = self.run_purge(dry_run=False)

		calls.clear.assert_called_once_with(["log-1", "log-2"])
		self.assertEqual(calls.gateway.clears, [["u-1", "u-2"]])
		self.assertEqual(calls.gateway.deletes, [["u-old"]])
		self.assertEqual(outcome["sessions"]["logs_cleared"], 2)
		self.assertEqual(outcome["sessions"]["usage_logs"]["cleared"], 2)

	def test_a_refused_gateway_clear_stops_the_run_before_this_layer_writes(self):
		gateway = Gateway(fail_clear=frappe.ValidationError("changed"))
		with self.assertRaises(frappe.ValidationError):
			self.run_purge(gateway, dry_run=False)

	def test_the_digest_covers_the_digests_to_clear(self):
		first, _calls = self.run_purge(call=retention.select)
		changed, _calls = self.run_purge(call=retention.select, sessions={"names": ["log-1"], "waiting": 3})
		other_usage, _calls = self.run_purge(Gateway(sessions=("u-9", "u-2")), call=retention.select)

		self.assertNotEqual(first[2], changed[2])
		self.assertNotEqual(first[2], other_usage[2])
		self.assertEqual(first[1]["session_logs"], ["log-1", "log-2"])
		self.assertEqual(first[1]["usage_session_names"], ["u-1", "u-2"])

	def test_a_gateway_without_the_function_is_reported_as_not_run(self):
		module = Mock(spec=["purge_usage_logs"])
		module.purge_usage_logs = Gateway().purge_usage_logs
		with (
			patch.object(retention.frappe, "only_for"),
			patch.object(retention.store, "select_expired", return_value=dict(OWN)),
			patch.object(retention.store, "select_old_sessions", return_value=dict(SESSIONS)),
			patch.dict("sys.modules", {"platform_core.model_gateway.api": module}),
			patch("platform_core.model_gateway.api", module, create=True),
		):
			outcome = retention.purge()

		self.assertEqual(
			outcome["sessions"]["usage_logs"], {"status": "not_run", "reason": "gateway_clear_unavailable"}
		)


class SimpleCalls:
	def __init__(self, **values):
		self.__dict__.update(values)


if __name__ == "__main__":
	unittest.main()
