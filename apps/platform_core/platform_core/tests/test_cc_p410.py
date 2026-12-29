# SPDX-License-Identifier: MIT
"""CC-P410: one endpoint returns the pending approvals of the signed-in user.

Expected behaviour comes from task CC-P410:

- The pending approvals of every module come back from one paged endpoint.
- Only the records that the user can approve at that moment come back.
- Each item names the module, the record, the step, the requester and the waiting time.
- CC-P410-A: the user has pending work in two modules. Both items come back in the same list.
- CC-P410-B: the user loses the role. The item leaves the list on the next request.

Frappe Workflow keeps one open "Workflow Action" row for each record that waits for a step.
The row lists the roles that may act. The tests call the whitelisted endpoint
`platform_core.pending_approvals.list_pending_approvals`. Frappe is a local stand-in of the
"cc-p410" trial site. It holds two sample modules, their workflows, records and open actions.
Each test builds its own site, so the cases share no state.
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from datetime import datetime, timedelta
from operator import eq, ge, gt, le, lt
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

ENDPOINT = "platform_core.pending_approvals"
WORKFLOW_ACTION = "Workflow Action"
PERMITTED_ROLE = "Workflow Action Permitted Role"
NOW = datetime(2026, 12, 28, 12, 0, 0)

LEAVE = "Sample Leave Request"
PURCHASE = "Sample Purchase Request"
LEAVE_ROLE = "Sample Leave Approver"
PURCHASE_ROLE = "Sample Purchase Approver"


class _PermissionError(Exception):
	pass


class _DoesNotExistError(Exception):
	pass


class _ValidationError(Exception):
	pass


class TrialSite:
	"""The "cc-p410" trial site. Two modules each run a Frappe workflow with one approval step."""

	name = "cc-p410"

	def __init__(self):
		self.roles: dict[str, set[str]] = {}
		self.modules = {LEAVE: "Sample HR", PURCHASE: "Sample Buying"}
		self.workflows = {
			LEAVE: [
				{"state": "Waiting Manager", "action": "Approve", "next_state": "Approved", "allowed": LEAVE_ROLE},
				{"state": "Waiting Manager", "action": "Reject", "next_state": "Rejected", "allowed": LEAVE_ROLE},
			],
			PURCHASE: [
				{
					"state": "Waiting Finance",
					"action": "Approve",
					"next_state": "Approved",
					"allowed": PURCHASE_ROLE,
				},
			],
		}
		self.records: dict[tuple[str, str], dict] = {}
		self.actions: list[dict] = []
		self.opened_records = 0
		# Records that the record rules hide from a user, as (user, doctype, name).
		self.hidden: set[tuple[str, str, str]] = set()
		self.frappe = self._build_frappe()

	# Sample data -----------------------------------------------------------------------------

	def add_user(self, user: str, *roles: str) -> None:
		self.roles[user] = {"All", "Desk User", *roles}

	def remove_role(self, user: str, role: str) -> None:
		self.roles[user].discard(role)

	def request(self, doctype: str, name: str, requester: str, state: str, hours_ago: int, roles) -> None:
		"""The requester saves a record into an approval step. Frappe opens one Workflow Action."""
		self.records[(doctype, name)] = {"doctype": doctype, "name": name, "owner": requester, "workflow_state": state}
		self.actions.append(
			{
				"name": f"wa-{len(self.actions) + 1:05d}",
				"reference_doctype": doctype,
				"reference_name": name,
				"workflow_state": state,
				"status": "Open",
				"owner": requester,
				"creation": NOW - timedelta(hours=hours_ago),
				"permitted_roles": list(roles),
			}
		)

	# Frappe stand-in -------------------------------------------------------------------------

	def _build_frappe(self):
		site = self
		frappe = types.ModuleType("frappe")
		frappe.PermissionError = _PermissionError
		frappe.DoesNotExistError = _DoesNotExistError
		frappe.ValidationError = _ValidationError
		frappe.session = SimpleNamespace(user="Guest")
		frappe.local = SimpleNamespace(site=site.name)
		frappe._ = lambda text, *args, **kwargs: text

		def whitelist(*args, **kwargs):
			def decorate(function):
				function.whitelisted = kwargs
				return function

			return decorate

		def throw(message, exc=Exception, *args, **kwargs):
			raise exc(message)

		def get_roles(user=None):
			return sorted(site.roles.get(user or frappe.session.user, set()))

		def matches(row, condition):
			field, operator, expected = condition
			if operator == "in":
				return row[field] in expected
			if field == "creation" and isinstance(expected, str):
				expected = datetime.fromisoformat(expected)
			comparisons = {"=": eq, "<": lt, "<=": le, ">": gt, ">=": ge}
			if operator not in comparisons:
				raise AssertionError(f"Unexpected operator {operator}.")
			return comparisons[operator](row[field], expected)

		def get_all(
			doctype, filters=None, fields=None, order_by=None, start=0, page_length=None, distinct=False, or_filters=None
		):
			if doctype != WORKFLOW_ACTION:
				raise AssertionError(f"Unexpected DocType {doctype}.")
			rows = list(site.actions)
			for condition in filters or []:
				if len(condition) == 3:
					rows = [row for row in rows if matches(row, condition)]
				else:
					child, field, operator, role_names = condition
					if (child, field, operator) != (PERMITTED_ROLE, "role", "in"):
						raise AssertionError(f"Unexpected child filter {condition}.")
					rows = [row for row in rows if set(row["permitted_roles"]) & set(role_names)]
			if or_filters:
				rows = [row for row in rows if any(matches(row, condition) for condition in or_filters)]
			if order_by != "creation asc, name asc":
				raise AssertionError(f"Unexpected order {order_by}.")
			rows.sort(key=lambda row: (row["creation"], row["name"]))
			rows = rows[start : start + page_length] if page_length else rows[start:]
			return [frappe._dict({field: row[field] for field in fields}) for row in rows]

		def get_doc(doctype, name):
			site.opened_records += 1
			record = site.records.get((doctype, name))
			if record is None:
				raise _DoesNotExistError(name)
			return SimpleNamespace(**record, get=record.get, as_dict=lambda: dict(record))

		def has_permission(doctype, ptype="read", doc=None, user=None, **kwargs):
			user = user or frappe.session.user
			if doc is None:
				# Frappe 16 workflow_action.json: only "Desk User" may read Workflow Action rows.
				if (doctype, ptype) != (WORKFLOW_ACTION, "read"):
					raise AssertionError(f"Unexpected DocType right {doctype} {ptype}.")
				return "Desk User" in site.roles.get(user, set())
			return (user, doctype, doc.name) not in site.hidden

		frappe._dict = lambda fields=None: SimpleNamespace(**(fields or {}))
		frappe.whitelist = whitelist
		frappe.throw = throw
		frappe.get_roles = get_roles
		frappe.get_all = get_all
		frappe.get_doc = get_doc
		frappe.has_permission = has_permission
		frappe.get_meta = lambda doctype: SimpleNamespace(module=site.modules[doctype])
		frappe.utils = SimpleNamespace(now_datetime=lambda: NOW)

		workflow = types.ModuleType("frappe.model.workflow")

		def get_transitions(doc, workflow=None, raise_exception=False):
			# Frappe 16 frappe/model/workflow.py:45: read right, current state, session roles, condition.
			if not has_permission(doc.doctype, "read", doc=doc):
				raise _PermissionError("read")
			roles = get_roles()
			return [
				dict(transition)
				for transition in site.workflows[doc.doctype]
				if transition["state"] == doc.workflow_state and transition["allowed"] in roles
			]

		def has_approval_access(user, doc, transition):
			# Frappe 16 frappe/model/workflow.py:307.
			return user == "Administrator" or transition.get("allow_self_approval") or user != doc.get("owner")

		workflow.get_transitions = get_transitions
		workflow.get_workflow_name = lambda doctype: f"{doctype} Workflow" if doctype in site.workflows else None
		workflow.get_workflow_state_field = lambda name: "workflow_state"
		workflow.has_approval_access = has_approval_access
		model = types.ModuleType("frappe.model")
		model.workflow = workflow
		frappe.model = model
		rate_limiter = types.ModuleType("frappe.rate_limiter")
		# The real limiter counts requests in the cache. This site sends too few requests to reach it.
		rate_limiter.rate_limit = lambda **kwargs: lambda function: function
		frappe.rate_limiter = rate_limiter
		self.modules_for_import = {
			"frappe": frappe,
			"frappe.model": model,
			"frappe.model.workflow": workflow,
			"frappe.rate_limiter": rate_limiter,
		}
		return frappe

	def activate(self, test_case: unittest.TestCase):
		test_case.enterContext(patch.dict(sys.modules, self.modules_for_import))
		sys.modules.pop(ENDPOINT, None)
		module = importlib.import_module(ENDPOINT)
		test_case.addCleanup(sys.modules.pop, ENDPOINT, None)
		return module

	def as_user(self, user: str) -> None:
		self.frappe.session.user = user


class ApprovalCase(unittest.TestCase):
	APPROVER = "cc-p410.onayci@example.test"
	LEAVE_REQUESTER = "cc-p410.izin@example.test"
	BUYER = "cc-p410.satinalma@example.test"

	def setUp(self):
		self.site = TrialSite()
		self.endpoint = self.site.activate(self)
		self.site.add_user(self.APPROVER, LEAVE_ROLE, PURCHASE_ROLE)
		self.site.add_user(self.LEAVE_REQUESTER)
		self.site.add_user(self.BUYER, PURCHASE_ROLE)

	def pending(self, user, **arguments):
		self.site.as_user(user)
		return self.endpoint.list_pending_approvals(**arguments)


class TestCCP410AApprovalsOfTwoModules(ApprovalCase):
	"""CC-P410-A: the user has pending work in two modules."""

	def setUp(self):
		super().setUp()
		self.site.request(LEAVE, "SLR-0001", self.LEAVE_REQUESTER, "Waiting Manager", 5, [LEAVE_ROLE])
		self.site.request(PURCHASE, "SPR-0001", self.BUYER, "Waiting Finance", 2, [PURCHASE_ROLE])

	def test_cc_p410_a_items_of_two_modules_come_back_in_one_list(self):
		page = self.pending(self.APPROVER)

		self.assertEqual(
			page["approvals"],
			[
				{
					"module": "Sample HR",
					"reference_doctype": LEAVE,
					"reference_name": "SLR-0001",
					"step": "Waiting Manager",
					"actions": ["Approve", "Reject"],
					"requested_by": self.LEAVE_REQUESTER,
					"requested_at": "2026-12-28 07:00:00",
					"waiting_seconds": 5 * 3600,
				},
				{
					"module": "Sample Buying",
					"reference_doctype": PURCHASE,
					"reference_name": "SPR-0001",
					"step": "Waiting Finance",
					"actions": ["Approve"],
					"requested_by": self.BUYER,
					"requested_at": "2026-12-28 10:00:00",
					"waiting_seconds": 2 * 3600,
				},
			],
		)
		self.assertEqual((page["start"], page["page_length"], page["has_more"]), (0, 20, False))

	def test_cc_p410_a_pages_hold_the_approvable_items_in_order(self):
		first = self.pending(self.APPROVER, start=0, page_length=1)
		second = self.pending(self.APPROVER, start="1", page_length="1")

		self.assertEqual([approval["reference_name"] for approval in first["approvals"]], ["SLR-0001"])
		self.assertTrue(first["has_more"])
		self.assertEqual([approval["reference_name"] for approval in second["approvals"]], ["SPR-0001"])
		self.assertFalse(second["has_more"])

	def test_cc_p410_a_only_items_the_user_can_approve_now_come_back(self):
		# The buyer has the purchase role but asked for the purchase. Self approval is not allowed.
		self.assertEqual(self.pending(self.BUYER)["approvals"], [])
		# A record rule hides the leave record from the approver, for example another company.
		self.site.hidden.add((self.APPROVER, LEAVE, "SLR-0001"))
		# A completed action and a record that moved on to another step are not pending.
		self.site.request(LEAVE, "SLR-0002", self.LEAVE_REQUESTER, "Waiting Manager", 1, [LEAVE_ROLE])
		self.site.actions[-1]["status"] = "Completed"
		self.site.request(PURCHASE, "SPR-0002", self.BUYER, "Waiting Finance", 1, [PURCHASE_ROLE])
		self.site.records[(PURCHASE, "SPR-0002")]["workflow_state"] = "Approved"
		# A pending action whose record was deleted is dropped.
		self.site.request(PURCHASE, "SPR-0003", self.BUYER, "Waiting Finance", 1, [PURCHASE_ROLE])
		del self.site.records[(PURCHASE, "SPR-0003")]

		page = self.pending(self.APPROVER)

		self.assertEqual([approval["reference_name"] for approval in page["approvals"]], ["SPR-0001"])

	def test_cc_p410_a_page_size_is_bounded_and_checked(self):
		self.assertEqual(self.pending(self.APPROVER, page_length=1000)["page_length"], 100)
		with self.assertRaises(_ValidationError):
			self.pending(self.APPROVER, start="first")


class TestCCP410BRoleLoss(ApprovalCase):
	"""CC-P410-B: the user loses the role."""

	def test_cc_p410_b_item_leaves_the_list_on_the_next_request(self):
		self.site.request(LEAVE, "SLR-0001", self.LEAVE_REQUESTER, "Waiting Manager", 3, [LEAVE_ROLE])
		self.site.request(PURCHASE, "SPR-0001", self.BUYER, "Waiting Finance", 1, [PURCHASE_ROLE])
		before = self.pending(self.APPROVER)
		self.assertEqual([approval["reference_name"] for approval in before["approvals"]], ["SLR-0001", "SPR-0001"])

		self.site.remove_role(self.APPROVER, LEAVE_ROLE)
		after = self.pending(self.APPROVER)

		self.assertEqual([approval["reference_name"] for approval in after["approvals"]], ["SPR-0001"])
		# The open action itself is unchanged. Only the user's current role decides.
		self.assertEqual(self.site.actions[0]["status"], "Open")

	def test_cc_p410_b_transition_role_counts_not_only_the_stored_role(self):
		# The action row still lists the role, but the workflow no longer lets that role act.
		self.site.request(LEAVE, "SLR-0001", self.LEAVE_REQUESTER, "Waiting Manager", 3, [LEAVE_ROLE])
		self.site.workflows[LEAVE] = []

		self.assertEqual(self.pending(self.APPROVER)["approvals"], [])


class TestBoundedScan(ApprovalCase):
	"""Security finding M5: one request checks a bounded number of open rows."""

	def _add_requests(self, count: int, *, readable: bool) -> None:
		for _row in range(count):
			name = f"SLR-{len(self.site.actions) + 1:04d}"
			self.site.request(LEAVE, name, self.LEAVE_REQUESTER, "Waiting Manager", 1, [LEAVE_ROLE])
			if not readable:
				self.site.hidden.add((self.APPROVER, LEAVE, name))

	def _walk(self, **arguments) -> list[str]:
		names, cursor = [], None
		for _page in range(50):
			page = self.pending(self.APPROVER, cursor=cursor, **arguments)
			names += [approval["reference_name"] for approval in page["approvals"]]
			self.assertEqual(page["has_more"], page["next_cursor"] is not None)
			cursor = page["next_cursor"]
			if cursor is None:
				return names
		self.fail("The cursor did not reach the end.")

	def test_rows_the_user_cannot_approve_do_not_make_one_request_unbounded(self):
		limit = self.endpoint.MAX_SCANNED_ROWS
		self._add_requests(2 * limit, readable=False)
		self._add_requests(1, readable=True)

		page = self.pending(self.APPROVER)

		self.assertLessEqual(self.site.opened_records, limit)
		self.assertEqual(page["approvals"], [])
		self.assertTrue(page["has_more"])
		self.assertEqual(self._walk(), [f"SLR-{2 * limit + 1:04d}"])

	def test_cursor_pages_hold_every_item_once(self):
		self._add_requests(7, readable=True)
		expected = [f"SLR-{number:04d}" for number in range(1, 8)]
		self.assertEqual(self._walk(page_length=3), expected)
		# A second open row of a listed record does not list the record again.
		self.site.request(LEAVE, "SLR-0001", self.LEAVE_REQUESTER, "Waiting Manager", 0, [LEAVE_ROLE])
		self.assertEqual(self._walk(page_length=3), expected)

	def test_cursor_does_not_skip_items_after_an_approval(self):
		self._add_requests(4, readable=True)
		first = self.pending(self.APPROVER, page_length=2)
		self.site.actions[0]["status"] = "Completed"
		second = self.pending(self.APPROVER, page_length=2, cursor=first["next_cursor"])
		self.assertEqual([approval["reference_name"] for approval in second["approvals"]], ["SLR-0003", "SLR-0004"])

	def test_start_continues_through_the_cursor(self):
		limit = self.endpoint.MAX_SCANNED_ROWS
		self._add_requests(limit + 5, readable=True)
		self.assertEqual(self._walk(start=limit + 2), [f"SLR-{limit + number:04d}" for number in (3, 4, 5)])

	def test_a_cursor_gives_no_right_and_a_broken_one_is_refused(self):
		self._add_requests(2, readable=True)
		cursor = self.pending(self.APPROVER, page_length=1)["next_cursor"]
		self.assertEqual(self.pending(self.BUYER, cursor=cursor)["approvals"], [])
		for broken in ("x", "!!", cursor[:-6], "W10", 5, "A" * 5000, "WyJ4IiwieSIsMF0"):
			with self.subTest(cursor=str(broken)[:20]), self.assertRaises(_ValidationError):
				self.pending(self.APPROVER, cursor=broken)


if __name__ == "__main__":
	unittest.main()
