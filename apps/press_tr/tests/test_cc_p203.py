# SPDX-License-Identifier: AGPL-3.0
"""CC-P203: operator payment due extension, team suspension and uncollectible invoices.

Exercises ``press_tr.api.ops.extend_payment_due``, ``suspend_team``, ``unsuspend_team`` and
``mark_as_uncollectible`` against the in-memory Press billing site of CC-P202. The fake adds
Invoice, Payment Due Extension and Site records and mirrors the Press methods the endpoints call:
``Team.suspend_sites``, ``Team.unsuspend_sites`` (press/press/doctype/team/team.py, lines 1571 and
1617 at the pinned Press commit), ``PaymentDueExtension.before_insert`` and ``on_submit``
(press/press/doctype/payment_due_extension/payment_due_extension.py). Only synthetic data is used.
"""

import copy
import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

import test_cc_p202 as billing_fixture  # noqa: E402

APP_ROOT = billing_fixture.APP_ROOT
PACKAGE_ROOT = billing_fixture.PACKAGE_ROOT
BILLING_OPERATOR = billing_fixture.BILLING_OPERATOR
SUPPORT_OPERATOR = billing_fixture.SUPPORT_OPERATOR
SERVICE_ACCOUNT = billing_fixture.SERVICE_ACCOUNT
CUSTOMER_USER = billing_fixture.CUSTOMER_USER
FakePermissionError = billing_fixture.FakePermissionError
FakeValidationError = billing_fixture.FakeValidationError
INVOICE_DOCTYPE = "Invoice"
EXTENSION_DOCTYPE = "Payment Due Extension"
SITE_DOCTYPE = "Site"
TODAY = "2026-12-26"


class FakeSession(dict):
	"""Frappe session: a dict whose ``user`` key is also an attribute."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key, field_value):
		self[key] = field_value


class FakeOpsDocument(billing_fixture.FakeDocument):
	def __init__(self, site, fields: dict):
		super().__init__(site, fields)
		self._flags = SimpleNamespace(ignore_permissions=False)

	@property
	def flags(self):
		return self._flags

	def save(self, ignore_permissions: bool = False):
		if not ignore_permissions and not self._site.has_permission(self.doctype, "write", doc=self):
			self._site.throw("Write permission denied.", FakePermissionError)
		if self.doctype == INVOICE_DOCTYPE and getattr(self, "period_start", None):
			# Mirrors Press Invoice.validate_dates: every save resets due_date to period_end.
			self.due_date = self.period_end
		self._site.save_document(self)
		return self

	def submit(self):
		if not self.flags.ignore_permissions and not self._site.has_permission(self.doctype, "submit", doc=self):
			self._site.throw("Submit permission denied.", FakePermissionError)
		self._site.submit_document(self)
		return self

	def suspend_sites(self, reason=None):
		# Mirrors Press Team.suspend_sites: every non-archived, non-suspended paid site of the team.
		return self._site.change_team_sites(self.name, "Suspended", reason)

	def unsuspend_sites(self, reason=None):
		# Mirrors Press Team.unsuspend_sites: every suspended site of the team becomes Active.
		return self._site.change_team_sites(self.name, "Active", reason)


class FakePressOpsSite(billing_fixture.FakePressBillingSite):
	def __init__(self):
		super().__init__()
		self.site_activity: list[tuple[str, str, str | None]] = []
		self.records[INVOICE_DOCTYPE] = {
			"inv-0001": {
				"team": "team-alpha",
				"status": "Unpaid",
				"docstatus": 0,
				"due_date": "2026-12-20",
				"period_start": "2026-11-01",
				"period_end": "2026-11-30",
				"total": 1500.0,
			},
			"inv-0002": {
				"team": "team-alpha",
				"status": "Paid",
				"docstatus": 1,
				"due_date": "2026-11-20",
				"total": 900.0,
			},
			"inv-0003": {
				"team": "team-beta",
				"status": "Unpaid",
				"docstatus": 0,
				"due_date": "2026-06-01",
				"total": 300.0,
			},
		}
		self.records[EXTENSION_DOCTYPE] = {}
		self.records[SITE_DOCTYPE] = {
			"alpha-one.example.test": {"team": "team-alpha", "status": "Active", "free": 0},
			"alpha-two.example.test": {"team": "team-alpha", "status": "Inactive", "free": 0},
			"alpha-old.example.test": {"team": "team-alpha", "status": "Archived", "free": 0},
			"beta-one.example.test": {"team": "team-beta", "status": "Active", "free": 0},
		}
		self.doctype_permissions[INVOICE_DOCTYPE] = {
			"Press Ops Billing": {"read", "write", "create", "submit", "print"}
		}
		# operators.BILLING_PERMISSIONS: the billing role may create a draft extension but not submit it.
		self.doctype_permissions[EXTENSION_DOCTYPE] = {"Press Ops Billing": {"read", "write", "create"}}
		self.failing_sites: set[str] = set()
		self.locked_teams: list[str] = []

	def has_permission(self, doctype: str, ptype: str = "read", doc=None) -> bool:
		# Frappe grants every permission to Administrator.
		return self.user == "Administrator" or super().has_permission(doctype, ptype, doc=doc)

	def get_doc(self, doctype_or_mapping, name: str | None = None, for_update: bool = False):
		if isinstance(doctype_or_mapping, dict):
			return FakeOpsDocument(self, copy.deepcopy(doctype_or_mapping))
		rows = self.records.get(doctype_or_mapping, {})
		if name not in rows:
			self.throw(f"{doctype_or_mapping} {name} not found", billing_fixture.FakeDoesNotExistError)
		return FakeOpsDocument(self, {"doctype": doctype_or_mapping, "name": name, **copy.deepcopy(rows[name])})

	def insert_document(self, document) -> None:
		if document.doctype == EXTENSION_DOCTYPE:
			# Mirrors PaymentDueExtension.validate and before_insert.
			if document.extension_date < TODAY:
				self.throw("The extension date must be today or later.")
			for row in self.records[EXTENSION_DOCTYPE].values():
				if row["team"] == document.team and row.get("docstatus") == 1 and row["extension_date"] >= TODAY:
					self.throw("This team already has an active payment due extension.")
			self.counter += 1
			document.name = f"pde-{self.counter:04d}"
			document.docstatus = 0
			document.status = "Draft"
		super().insert_document(document)

	def submit_document(self, document) -> None:
		if document.doctype != EXTENSION_DOCTYPE:
			super().submit_document(document)
			return
		# Mirrors PaymentDueExtension.before_submit and on_submit.
		document.docstatus = 1
		document.status = "Active"
		self.records[EXTENSION_DOCTYPE][document.name].update(docstatus=1, status="Active")
		self.records["Team"][document.team]["extend_payment_due_suspension"] = 1

	def save_document(self, document) -> None:
		payload = document.snapshot()
		self.records[payload["doctype"]][payload["name"]] = {
			field_name: field_value
			for field_name, field_value in payload.items()
			if field_name not in {"doctype", "name"}
		}

	def change_team_sites(self, team_name: str, target_status: str, reason) -> list[str]:
		selected = self._team_sites(team_name, target_status)
		for name in selected:
			try:
				self._change_site(name, target_status, reason)
			except FakePermissionError:
				if target_status == "Active":
					# Press Team.unsuspend_sites has no try block, so the error stops the request.
					raise
				# Press Team.suspend_sites logs the error and continues with the next site.
		return selected

	def _change_site(self, name: str, target_status: str, reason) -> None:
		# Mirrors Site.suspend and Site.unsuspend: Site Activity insert, Site save and Agent Job insert.
		# Only Administrator, as in the Press job, holds these rights in this fake.
		if self.user != "Administrator" or name in self.failing_sites:
			self.throw("Insufficient Permission for Site Activity", FakePermissionError)
		self.records[SITE_DOCTYPE][name]["status"] = target_status
		self.site_activity.append((name, target_status, reason))

	def _team_sites(self, team_name: str, target_status: str) -> list[str]:
		if target_status == "Suspended":
			selected = [
				name
				for name, row in self.records[SITE_DOCTYPE].items()
				if row["team"] == team_name and row["status"] not in ("Archived", "Suspended") and not row["free"]
			]
		else:
			selected = [
				name
				for name, row in self.records[SITE_DOCTYPE].items()
				if row["team"] == team_name and row["status"] == "Suspended"
			]
		return selected

	def site_statuses(self, team_name: str) -> dict[str, str]:
		return {
			name: row["status"] for name, row in self.records[SITE_DOCTYPE].items() if row["team"] == team_name
		}

	def build_frappe_module(self) -> ModuleType:
		framework = super().build_frappe_module()
		framework.utils = SimpleNamespace(today=lambda: TODAY)
		framework.db.get_value = self.ops_get_value
		framework.session = FakeSession(user=self.user, data=self.session_meta)

		def set_user(user):
			self.user = user
			framework.session.user = user

		framework.set_user = set_user
		self.framework = framework
		return framework

	def ops_get_value(self, doctype, filters, fieldname="name", as_dict=False, for_update=False):
		if doctype == "Team" and for_update:
			self.locked_teams.append(filters)
		if doctype == SITE_DOCTYPE and isinstance(filters, str):
			row = self.records[SITE_DOCTYPE].get(filters)
			return None if row is None else row.get(fieldname)
		return self.db_get_value(doctype, filters, fieldname, as_dict=as_dict, for_update=for_update)

	def db_exists(self, doctype: str, filters=None) -> bool:
		if doctype == EXTENSION_DOCTYPE and isinstance(filters, dict):
			return any(
				row["team"] == filters["team"]
				and row.get("docstatus") == filters["docstatus"]
				and row["extension_date"] >= filters["extension_date"][1]
				for row in self.records[EXTENSION_DOCTYPE].values()
			)
		return super().db_exists(doctype, filters)


class OperatorAccountActionTests(unittest.TestCase):
	def load_endpoint(self, site: FakePressOpsSite):
		framework = site.build_frappe_module()
		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(PACKAGE_ROOT / "api")]
		module_overrides = {
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"press_tr.api": api_package,
		}
		for patcher in (
			patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
			patch.dict(sys.modules, module_overrides),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for name in ("press_tr.press_identity.operators", "press_tr.press_billing.ops", "press_tr.api.ops"):
			sys.modules.pop(name, None)
			self.addCleanup(sys.modules.pop, name, None)
		return importlib.import_module("press_tr.api.ops")

	def assert_operator_comment(self, site, doctype: str, name: str, reason: str) -> None:
		comments = site.comments_for(doctype, name)
		self.assertEqual(len(comments), 1, f"{doctype} {name} comments: {comments}")
		self.assertEqual(comments[0]["comment_email"], BILLING_OPERATOR)
		self.assertIn(BILLING_OPERATOR, comments[0]["content"])
		self.assertIn(reason, comments[0]["content"])

	def test_cc_p203_a_operator_extends_invoice_payment_due_and_reason_is_in_comment(self):
		"""CC-P203-A: the new due date is stored and the reason appears in the record comment."""
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		reason = "Customer asked for two more weeks after a bank holiday"

		reply = ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason=f"  {reason}  ")

		self.assertEqual(site.records[INVOICE_DOCTYPE]["inv-0001"]["due_date"], "2027-01-15")
		self.assertEqual(site.records[INVOICE_DOCTYPE]["inv-0001"]["status"], "Unpaid")
		extensions = site.records[EXTENSION_DOCTYPE]
		self.assertEqual(len(extensions), 1)
		extension_name, extension = next(iter(extensions.items()))
		self.assertEqual(extension["team"], "team-alpha")
		self.assertEqual(extension["extension_date"], "2027-01-15")
		self.assertEqual(extension["reason"], reason)
		self.assertEqual(extension["docstatus"], 1)
		self.assertEqual(extension["status"], "Active")
		self.assertEqual(site.records["Team"]["team-alpha"]["extend_payment_due_suspension"], 1)
		self.assertEqual(
			reply,
			{
				"invoice": "inv-0001",
				"team": "team-alpha",
				"due_date": "2027-01-15",
				"payment_due_extension": extension_name,
			},
		)
		self.assert_operator_comment(site, INVOICE_DOCTYPE, "inv-0001", reason)
		self.assert_operator_comment(site, EXTENSION_DOCTYPE, extension_name, reason)

	def test_cc_p203_b_operator_suspends_then_unsuspends_team_sites(self):
		"""CC-P203-B: the team's sites stop first and start again later."""
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)

		suspended = ops.suspend_team(team="team-alpha", reason="Invoice inv-0001 is overdue")

		self.assertEqual(
			site.site_statuses("team-alpha"),
			{
				"alpha-one.example.test": "Suspended",
				"alpha-two.example.test": "Suspended",
				"alpha-old.example.test": "Archived",
			},
		)
		self.assertEqual(site.site_statuses("team-beta"), {"beta-one.example.test": "Active"})
		self.assertEqual(
			suspended,
			{
				"team": "team-alpha",
				"status": "suspended",
				"sites": ["alpha-one.example.test", "alpha-two.example.test"],
				"failed_sites": [],
			},
		)
		self.assertIn(("alpha-one.example.test", "Suspended", "Invoice inv-0001 is overdue"), site.site_activity)

		reopened = ops.unsuspend_team(team="team-alpha", reason="Payment arrived by bank transfer")

		self.assertEqual(
			site.site_statuses("team-alpha"),
			{
				"alpha-one.example.test": "Active",
				"alpha-two.example.test": "Active",
				"alpha-old.example.test": "Archived",
			},
		)
		self.assertEqual(reopened["status"], "active")
		self.assertEqual(reopened["sites"], ["alpha-one.example.test", "alpha-two.example.test"])
		self.assertEqual(reopened["failed_sites"], [])
		comments = site.comments_for("Team", "team-alpha")
		self.assertEqual(len(comments), 2)
		self.assertIn("Invoice inv-0001 is overdue", comments[0]["content"])
		self.assertIn("Payment arrived by bank transfer", comments[1]["content"])
		self.assertTrue(all(BILLING_OPERATOR in comment["content"] for comment in comments))

	def test_cc_p203_c_blank_reason_is_rejected_and_records_do_not_change(self):
		"""CC-P203-C: the server rejects a missing or blank reason and changes no record."""
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		before = copy.deepcopy(site.records)
		calls = (
			lambda reason: ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason=reason),
			lambda reason: ops.suspend_team(team="team-alpha", reason=reason),
			lambda reason: ops.unsuspend_team(team="team-alpha", reason=reason),
			lambda reason: ops.mark_as_uncollectible(invoice="inv-0003", reason=reason),
		)
		for call in calls:
			for blank in (None, "", "   ", "\n\t"):
				with self.subTest(call=call, reason=blank):
					with self.assertRaises(FakeValidationError):
						call(blank)
		self.assertEqual(site.records, before)
		self.assertEqual(site.site_activity, [])

	def test_cc_p203_mark_as_uncollectible_uses_press_status_and_comment(self):
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)

		reply = ops.mark_as_uncollectible(invoice="inv-0003", reason="Unpaid for more than six months")

		self.assertEqual(site.records[INVOICE_DOCTYPE]["inv-0003"]["status"], "Uncollectible")
		self.assertEqual(reply, {"invoice": "inv-0003", "team": "team-beta", "status": "Uncollectible"})
		self.assert_operator_comment(site, INVOICE_DOCTYPE, "inv-0003", "Unpaid for more than six months")

	def test_cc_p203_invalid_requests_change_nothing(self):
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		before = copy.deepcopy(site.records)
		invalid_calls = {
			"past date": lambda: ops.extend_payment_due(invoice="inv-0001", due_date="2026-12-01", reason="r"),
			"not later than due": lambda: ops.extend_payment_due(
				invoice="inv-0003", due_date="2026-05-01", reason="r"
			),
			"bad date": lambda: ops.extend_payment_due(invoice="inv-0001", due_date="15.01.2027", reason="r"),
			"paid invoice extension": lambda: ops.extend_payment_due(
				invoice="inv-0002", due_date="2027-01-15", reason="r"
			),
			"paid invoice uncollectible": lambda: ops.mark_as_uncollectible(invoice="inv-0002", reason="r"),
			"missing team": lambda: ops.suspend_team(team="  ", reason="r"),
			"missing invoice": lambda: ops.mark_as_uncollectible(invoice=None, reason="r"),
			"long reason": lambda: ops.suspend_team(team="team-alpha", reason="x" * 1001),
		}
		for label, call in invalid_calls.items():
			with self.subTest(label):
				with self.assertRaises(FakeValidationError):
					call()
		self.assertEqual(site.records, before)

	def test_cc_p203_active_extension_conflict_keeps_invoice_due_date(self):
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason="First extension")
		site.records[INVOICE_DOCTYPE]["inv-0004"] = {
			"team": "team-alpha",
			"status": "Unpaid",
			"docstatus": 0,
			"due_date": "2026-12-22",
			"total": 50.0,
		}
		before = copy.deepcopy(site.records)

		with self.assertRaises(FakeValidationError) as raised:
			ops.extend_payment_due(invoice="inv-0004", due_date="2027-02-01", reason="Second extension")

		self.assertEqual(raised.exception.http_status_code, 409)
		self.assertEqual(site.records, before)

	def test_cc_p203_non_operator_callers_receive_403_and_change_nothing(self):
		for caller in ("Guest", "Administrator", CUSTOMER_USER, SERVICE_ACCOUNT, SUPPORT_OPERATOR):
			with self.subTest(caller=caller):
				site = FakePressOpsSite()
				site.user = caller
				ops = self.load_endpoint(site)
				before = copy.deepcopy(site.records)
				for call in (
					lambda: ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason="r"),
					lambda: ops.suspend_team(team="team-alpha", reason="r"),
					lambda: ops.unsuspend_team(team="team-alpha", reason="r"),
					lambda: ops.mark_as_uncollectible(invoice="inv-0003", reason="r"),
				):
					with self.assertRaises(FakePermissionError):
						call()
				self.assertEqual(site.records, before)

	def test_cc_p203_billing_role_without_extension_create_is_denied(self):
		site = FakePressOpsSite()
		site.doctype_permissions[EXTENSION_DOCTYPE] = {"Press Ops Billing": {"read", "write"}}
		ops = self.load_endpoint(site)
		before = copy.deepcopy(site.records)
		with self.assertRaises(FakePermissionError):
			ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason="r")
		self.assertEqual(site.records, before)

	def test_cc_p203_billing_role_cannot_submit_extension_outside_the_endpoint(self):
		site = FakePressOpsSite()
		self.load_endpoint(site)
		operators = importlib.import_module("press_tr.press_identity.operators")
		self.assertNotIn("submit", operators.BILLING_PERMISSIONS[EXTENSION_DOCTYPE])

	def test_cc_p203_site_actions_restore_the_operator_session(self):
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		ops.suspend_team(team="team-alpha", reason="Overdue")
		self.assertEqual(site.user, BILLING_OPERATOR)
		self.assertEqual(site.framework.session.user, BILLING_OPERATOR)
		site.failing_sites.add("alpha-two.example.test")
		with self.assertRaises(FakePermissionError):
			ops.unsuspend_team(team="team-alpha", reason="Paid")
		self.assertEqual(site.user, BILLING_OPERATOR)
		self.assertEqual(site.framework.session.user, BILLING_OPERATOR)

	def test_cc_p203_suspend_reports_sites_that_press_could_not_stop(self):
		site = FakePressOpsSite()
		site.failing_sites.add("alpha-two.example.test")
		ops = self.load_endpoint(site)
		reply = ops.suspend_team(team="team-alpha", reason="Overdue")
		self.assertEqual(reply["status"], "partial")
		self.assertEqual(reply["failed_sites"], ["alpha-two.example.test"])
		self.assertEqual(site.records[SITE_DOCTYPE]["alpha-one.example.test"]["status"], "Suspended")
		self.assertEqual(site.records[SITE_DOCTYPE]["alpha-two.example.test"]["status"], "Inactive")

	def test_cc_p203_extension_locks_the_team_before_the_active_check(self):
		site = FakePressOpsSite()
		ops = self.load_endpoint(site)
		ops.extend_payment_due(invoice="inv-0001", due_date="2027-01-15", reason="r")
		self.assertEqual(site.locked_teams, ["team-alpha"])

	def test_cc_p203_endpoints_are_operator_methods(self):
		policy_source = (PACKAGE_ROOT / "press_identity" / "request_policy.py").read_text()
		for method in ("extend_payment_due", "suspend_team", "unsuspend_team", "mark_as_uncollectible"):
			with self.subTest(method):
				self.assertTrue(f'"press_tr.api.ops.{method}"' in policy_source, method)


if __name__ == "__main__":
	unittest.main()
