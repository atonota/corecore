"""One read joins the tool, approval and cost records of a conversation (G-87).

The records share the SHA-256 of the `Mcp-Conversation-Id` header in `session_id` (G-64).
The read keeps the caller's record permissions and stops before any read without the role.
The retention test states the default periods: 365 days for the action log, 30 days for proposals.
The usage log period is tested with the gateway (`test_audit_maintenance`).
"""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from platform_core.ai import audit_trail, retention

SESSION = "a" * 64
OTHER = "b" * 64


def row(**values):
	return frappe._dict(values)


LOGS = [
	row(
		name="log-call",
		creation=datetime(2026, 12, 1, 10, 0, 1),
		user="u@example.test",
		stage="call",
		tool="plt_search_doctypes",
		tool_class="read",
		decision="allowed",
		result="succeeded",
		proposal=None,
		approval_state=None,
		target_doctype=None,
		version=None,
		duration_ms=12,
	),
	row(
		name="log-approve",
		creation=datetime(2026, 12, 1, 10, 0, 5),
		user="m@example.test",
		stage="approve",
		tool="plt_update_document",
		tool_class="write",
		decision="allowed",
		result="succeeded",
		proposal="prop-1",
		approval_state="approved",
		target_doctype="Note",
		version="ver-1",
		duration_ms=8,
	),
]
PROPOSALS = [
	row(
		name="prop-1",
		creation=datetime(2026, 12, 1, 10, 0, 3),
		user="u@example.test",
		tool="plt_update_document",
		status="approved",
		result="succeeded",
		risk_level="R2",
		decided_at=datetime(2026, 12, 1, 10, 0, 5),
		second_approver=None,
		second_approved_at=None,
	),
]
USAGE = [
	row(
		name="use-1",
		attempted_at=datetime(2026, 12, 1, 10, 0, 2),
		user="u@example.test",
		model="m",
		usage_known=1,
		input_tokens=100,
		output_tokens=20,
		cost_known=1,
		cost=0.000123,
		currency="USD",
		result="success",
	),
	row(
		name="use-2",
		attempted_at=datetime(2026, 12, 1, 10, 0, 4),
		user="u@example.test",
		model="m",
		usage_known=0,
		input_tokens=0,
		output_tokens=0,
		cost_known=0,
		cost=0,
		currency="USD",
		result="unknown",
	),
]


class ConversationTrailTests(unittest.TestCase):
	def read(self, session=SESSION, *, logs=LOGS, proposals=PROPOSALS, usage=USAGE):
		sources = {
			audit_trail.LOG: logs,
			audit_trail.PROPOSAL: proposals,
			audit_trail.USAGE_LOG: usage,
		}
		get_list = Mock(side_effect=lambda doctype, **kwargs: list(sources[doctype]))
		# Each source gets its own reference, so a crossed lookup shows in the filters.
		self.lookup = Mock(side_effect=lambda digest, doctype: [f"ref-{doctype}"])
		with (
			patch.object(audit_trail, "audit_references", self.lookup),
			patch.object(audit_trail.frappe, "only_for") as only_for,
			patch.object(audit_trail.frappe, "has_permission"),
			patch.object(audit_trail.frappe, "get_list", get_list),
		):
			trail = audit_trail.conversation_trail(session)
		return trail, get_list, only_for

	def test_one_read_joins_tool_approval_and_cost_records_in_time_order(self):
		trail, _get_list, _only_for = self.read()

		self.assertEqual(trail["session_id"], SESSION)
		self.assertEqual(
			[(event["kind"], event["name"]) for event in trail["events"]],
			[
				("tool", "log-call"),
				("cost", "use-1"),
				("approval", "prop-1"),
				("cost", "use-2"),
				("approval", "log-approve"),
			],
		)
		self.assertEqual(trail["truncated"], [])

	def test_every_source_is_read_by_the_same_conversation_digest(self):
		_result, get_list, _only_for = self.read()

		self.assertEqual(
			{call.args[0] for call in get_list.call_args_list},
			{audit_trail.LOG, audit_trail.PROPOSAL, audit_trail.USAGE_LOG},
		)
		self.assertEqual(
			[call.args for call in self.lookup.call_args_list],
			[
				(SESSION, audit_trail.LOG),
				(SESSION, audit_trail.PROPOSAL),
				(SESSION, audit_trail.USAGE_LOG),
			],
		)
		for call in get_list.call_args_list:
			doctype = call.args[0]
			self.assertEqual(call.kwargs["filters"], {"session_id": ["in", [f"ref-{doctype}"]]})
			# The read keeps the caller's permissions. Nothing skips them.
			self.assertNotIn("ignore_permissions", call.kwargs)

	def test_cost_is_exact_text_and_unknown_cost_stays_unknown(self):
		trail, _get_list, _only_for = self.read()
		costs = {event["name"]: event for event in trail["events"] if event["kind"] == "cost"}

		self.assertEqual(costs["use-1"]["cost"], "0.000123")
		self.assertEqual(costs["use-1"]["currency"], "USD")
		self.assertIsNone(costs["use-2"]["cost"])
		self.assertIsNone(costs["use-2"]["input_tokens"])

	def test_a_whole_cost_has_no_trailing_zero(self):
		whole = [
			row(**{**USAGE[0], "name": "use-9", "cost": 9.0}),
			row(**{**USAGE[0], "name": "use-10", "cost": 10.50}),
		]
		trail, _get_list, _only_for = self.read(usage=whole)
		costs = {event["name"]: event["cost"] for event in trail["events"] if event["kind"] == "cost"}

		self.assertEqual(costs, {"use-9": "9", "use-10": "10.5"})

	def test_the_trail_carries_no_message_content_or_arguments(self):
		trail, get_list, _only_for = self.read()

		for call in get_list.call_args_list:
			self.assertFalse({"args_json", "preview_json", "revert_json", "ip"} & set(call.kwargs["fields"]))
		for event in trail["events"]:
			self.assertFalse({"args_json", "preview_json", "revert_json", "ip"} & set(event))

	def test_a_full_source_is_reported_as_truncated(self):
		many = [row(**{**USAGE[0], "name": f"use-{index}"}) for index in range(audit_trail.MAX_ROWS + 1)]
		trail, _get_list, _only_for = self.read(usage=many)

		self.assertEqual(trail["truncated"], [audit_trail.USAGE_LOG])
		self.assertEqual(sum(1 for event in trail["events"] if event["kind"] == "cost"), audit_trail.MAX_ROWS)

	def test_oldest_permitted_row_can_come_from_a_later_batch(self):
		references = ["hidden", "later", "tie-b", "oldest", "tie-a"]
		visible = {
			name: row(**{**LOGS[0], "name": name, "creation": when})
			for name, when in [("later", 3), ("tie-b", 2), ("oldest", 1), ("tie-a", 2)]
		}

		def permitted_rows(doctype, *, filters, fields, order_by, limit_page_length):
			batch = filters["session_id"][1]
			self.assertLessEqual(len(batch), audit_trail.MAX_ROWS + 1)
			return sorted(
				(visible[ref] for ref in batch if ref in visible),
				key=lambda record: (record.creation, record.name),
			)[:limit_page_length]

		with (
			patch.object(audit_trail, "MAX_ROWS", 2),
			patch.object(audit_trail, "audit_references", side_effect=[references, [], []]),
			patch.object(frappe, "only_for"),
			patch.object(frappe, "has_permission"),
			patch.object(frappe, "get_list", side_effect=permitted_rows),
		):
			trail = audit_trail.conversation_trail(SESSION)
		self.assertEqual([event["name"] for event in trail["events"]], ["oldest", "tie-a"])
		self.assertEqual(trail["truncated"], [audit_trail.LOG])

	def test_role_is_checked_before_any_read(self):
		with (
			patch.object(audit_trail.frappe, "only_for", side_effect=frappe.PermissionError),
			patch.object(audit_trail.frappe, "get_list") as get_list,
		):
			with self.assertRaises(frappe.PermissionError):
				audit_trail.conversation_trail(SESSION)
		get_list.assert_not_called()

	def test_doctype_permission_is_checked_before_the_index_is_read(self):
		# The caller holds the role but not read permission on the action log.
		def refuse(doctype, ptype="read", throw=False, **kwargs):
			if doctype == audit_trail.LOG and ptype == "read" and throw:
				raise frappe.PermissionError(doctype)
			return True

		for references in ([], ["ref-1"]):
			lookup = Mock(return_value=references)
			with (
				self.subTest(references=references),
				patch.object(audit_trail, "audit_references", lookup),
				patch.object(audit_trail.frappe, "only_for"),
				patch.object(audit_trail.frappe, "has_permission", side_effect=refuse),
				patch.object(
					audit_trail.frappe, "get_list", side_effect=frappe.PermissionError(audit_trail.LOG)
				) as get_list,
			):
				with self.assertRaises(frappe.PermissionError) as raised:
					audit_trail.conversation_trail(SESSION)
				self.assertEqual(raised.exception.args, (audit_trail.LOG,))
				lookup.assert_not_called()
				get_list.assert_not_called()

	def test_a_value_that_is_not_a_digest_is_refused_before_any_read(self):
		for candidate in (None, "", "A" * 64, "a" * 63, "conversation-1", 7):
			with (
				self.subTest(candidate=candidate),
				patch.object(audit_trail.frappe, "only_for"),
				patch.object(audit_trail.frappe, "get_list") as get_list,
			):
				with self.assertRaises(frappe.ValidationError):
					audit_trail.conversation_trail(candidate)
				get_list.assert_not_called()


class DefaultRetentionTests(unittest.TestCase):
	def test_action_log_and_proposal_defaults(self):
		chosen = {"logs": [], "logs_waiting": 0, "proposals": [], "proposals_waiting": 0}
		with (
			patch.object(retention.frappe, "only_for"),
			patch.object(retention.store, "select_expired", return_value=chosen) as select,
			patch.object(retention, "_preview_usage_logs", return_value=({"status": "not_run"}, None)),
			patch.object(retention.store, "select_old_sessions", return_value={"names": [], "waiting": 0}),
			patch.object(retention, "_preview_usage_sessions", return_value=({"status": "not_run"}, None)),
		):
			preview = retention.purge()

		select.assert_called_once_with(365, 30, retention.BATCH_SIZE)
		self.assertEqual((preview["older_than_days"], preview["proposal_days"]), (365, 30))
		self.assertTrue(preview["dry_run"])


if __name__ == "__main__":
	unittest.main()
