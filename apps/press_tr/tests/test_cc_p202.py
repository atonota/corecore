# SPDX-License-Identifier: AGPL-3.0
"""CC-P202: billing operator bank transfer recording and credit allocation.

Exercises ``press_tr.api.ops.record_bank_transfer`` and ``press_tr.api.ops.allocate_credit``
against an in-memory Frappe site stub that enforces operator registration, Keycloak identity
links, role and document permissions, primary keys, and the composite unique index on
``(bank_account, bank_reference)``. Only synthetic sample identifiers are used.
"""

import copy
import importlib
import json
import runpy
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = APP_ROOT / "press_tr"
BANK_TRANSFER_DOCTYPE = "PTR Bank Transfer"
BALANCE_TRANSACTION_DOCTYPE = "Balance Transaction"
IDENTITY_LINK_DOCTYPE = "PTR Identity Link"
COMMENT_DOCTYPE = "Comment"
ISSUER = "https://login.example.test/realms/platform"
BILLING_OPERATOR = "billing-op@example.test"
BILLING_SUBJECT = "billing-sub-01"
SUPPORT_OPERATOR = "support-op@example.test"
SUPPORT_SUBJECT = "support-sub-01"
ADMIN_OPERATOR = "admin-op@example.test"
ADMIN_SUBJECT = "admin-sub-01"
SERVICE_ACCOUNT = "bridge@example.test"
CUSTOMER_USER = "customer@example.test"
SAMPLE_BANK_PRIMARY = "sample-receiving-try"
SAMPLE_BANK_SECONDARY = "sample-receiving-second"


class FakePermissionError(PermissionError):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDuplicateEntryError(Exception):
	http_status_code = 409


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class FakeDocument:
	def __init__(self, site, fields: dict):
		self._site = site
		for field_name, field_value in fields.items():
			setattr(self, field_name, field_value)

	def get(self, field_name: str, default=None):
		return getattr(self, field_name, default)

	def snapshot(self) -> dict:
		return {
			field_name: field_value
			for field_name, field_value in vars(self).items()
			if not field_name.startswith("_")
		}

	def check_permission(self, permission_type: str = "read") -> None:
		if not self._site.has_permission(self.doctype, permission_type, doc=self):
			self._site.throw("Permission denied.", FakePermissionError)

	def insert(self, ignore_permissions: bool = False):
		if not ignore_permissions and not self._site.has_permission(self.doctype, "create", doc=self):
			self._site.throw("Create permission denied.", FakePermissionError)
		self._site.insert_document(self)
		return self

	def submit(self):
		if not self._site.has_permission(self.doctype, "submit", doc=self):
			self._site.throw("Submit permission denied.", FakePermissionError)
		self._site.submit_document(self)
		return self

	def add_comment(
		self,
		comment_type: str = "Comment",
		text: str | None = None,
		comment_email: str | None = None,
		comment_by: str | None = None,
	):
		return self._site.insert_comment(
			reference_doctype=self.doctype,
			reference_name=self.name,
			comment_type=comment_type,
			content=text or comment_type,
			comment_email=comment_email or self._site.user,
			comment_by=comment_by,
		)

	def allocate_credit_amount(self, amount, source: str, remark: str | None = None, type: str = "Adjustment"):
		if self.doctype != "Team":
			raise AssertionError(f"allocate_credit_amount called on {self.doctype}")
		if not self._site.records["Team"][self.name].get("payment_mode"):
			# Mirror Press Team.allocate_credit_amount -> validate_payment_mode -> get_list("Stripe Payment Method"),
			# which denies Press Ops Billing whenever payment_mode is left unset before allocation.
			self._site.throw("Insufficient Permission for Stripe Payment Method", FakePermissionError)
		transaction = FakeDocument(
			self._site,
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": self.name,
				"type": type,
				"source": source,
				"currency": self.currency,
				"amount": amount,
				"description": remark,
				"docstatus": 0,
			},
		)
		transaction.insert()
		transaction.submit()
		return transaction

	def get_balance(self) -> Decimal:
		if self.doctype != "Team":
			raise AssertionError(f"get_balance called on {self.doctype}")
		return self._site.team_balance(self.name)


class FakePressBillingSite:
	"""In-memory Frappe and Press billing ledger with role, identity-link and unique-index checks."""

	def __init__(self):
		self.user = BILLING_OPERATOR
		self.session_meta: dict[str, str] = {}
		self.response_headers: dict[str, str] = {}
		self.audit_records: list[dict] = []
		self.counter = 0
		self.hide_first_transfer_lookup = False
		self.conf = {
			"press_operator_accounts": {
				BILLING_OPERATOR: {"issuer": ISSUER, "subject": BILLING_SUBJECT},
				SUPPORT_OPERATOR: {"issuer": ISSUER, "subject": SUPPORT_SUBJECT},
				ADMIN_OPERATOR: {"issuer": ISSUER, "subject": ADMIN_SUBJECT},
			},
			"press_service_users": [SERVICE_ACCOUNT],
		}
		self.users = {
			BILLING_OPERATOR: {
				"enabled": 1,
				"user_type": "System User",
				"roles": ["Press Ops Billing", "Desk User", "All", "Guest"],
				"role_profile_name": None,
			},
			SUPPORT_OPERATOR: {
				"enabled": 1,
				"user_type": "System User",
				"roles": ["Press Support Agent", "Desk User", "All", "Guest"],
				"role_profile_name": None,
			},
			ADMIN_OPERATOR: {
				"enabled": 1,
				"user_type": "System User",
				"roles": ["Press Ops Admin", "Desk User", "All", "Guest"],
				"role_profile_name": None,
			},
			SERVICE_ACCOUNT: {
				"enabled": 1,
				"user_type": "System User",
				"roles": ["Press Service", "Desk User", "All", "Guest"],
				"role_profile_name": None,
			},
			CUSTOMER_USER: {
				"enabled": 1,
				"user_type": "Website User",
				"roles": ["Press User", "All", "Guest"],
				"role_profile_name": None,
			},
			"Administrator": {
				"enabled": 1,
				"user_type": "System User",
				"roles": ["Administrator", "System Manager", "Desk User", "All", "Guest"],
				"role_profile_name": None,
			},
			"Guest": {
				"enabled": 1,
				"user_type": "Website User",
				"roles": ["Guest"],
				"role_profile_name": None,
			},
		}
		self.records: dict[str, dict[str, dict]] = {
			"Team": {
				"team-alpha": {"currency": "TRY", "user": CUSTOMER_USER},
				"team-beta": {"currency": "TRY", "user": "second-customer@example.test"},
				"team-usd": {"currency": "USD", "user": "usd-customer@example.test"},
			},
			IDENTITY_LINK_DOCTYPE: {
				"link-billing": {
					"name": "link-billing",
					"user": BILLING_OPERATOR,
					"issuer": ISSUER,
					"subject": BILLING_SUBJECT,
				},
				"link-support": {
					"name": "link-support",
					"user": SUPPORT_OPERATOR,
					"issuer": ISSUER,
					"subject": SUPPORT_SUBJECT,
				},
				"link-admin": {
					"name": "link-admin",
					"user": ADMIN_OPERATOR,
					"issuer": ISSUER,
					"subject": ADMIN_SUBJECT,
				},
			},
			BANK_TRANSFER_DOCTYPE: {},
			BALANCE_TRANSACTION_DOCTYPE: {},
			COMMENT_DOCTYPE: {},
			"User Role Profile": {},
		}
		self.doctype_permissions = {
			"Team": {"Press Ops Billing": {"read", "select"}},
			BALANCE_TRANSACTION_DOCTYPE: {"Press Ops Billing": {"read", "write", "create", "submit"}},
			BANK_TRANSFER_DOCTYPE: {"Press Ops Billing": {"read", "write", "create", "report", "export"}},
		}

	def roles_of(self, user: str | None = None) -> list[str]:
		target = user or self.user
		profile = self.users.get(target)
		return list(profile["roles"]) if profile else ["Guest"]

	def has_permission(self, doctype: str, ptype: str = "read", doc=None) -> bool:
		granted_by_role = self.doctype_permissions.get(doctype, {})
		active_roles = set(self.roles_of())
		return any(ptype in granted_by_role.get(role, set()) for role in active_roles)

	def throw(self, message: str, exc=None, *args, **kwargs):
		exception_type = exc or FakeValidationError
		raise exception_type(message)

	def team_balance(self, team_name: str) -> Decimal:
		submitted = [
			row
			for row in self.records[BALANCE_TRANSACTION_DOCTYPE].values()
			if row["team"] == team_name and row.get("docstatus") == 1
		]
		if not submitted:
			return Decimal("0.00")
		return submitted[-1]["ending_balance"]

	def _matches(self, row_name: str, row: dict, filters) -> bool:
		if isinstance(filters, str):
			return row_name == filters
		for field_name, expected in (filters or {}).items():
			actual = row_name if field_name == "name" else row.get(field_name)
			if isinstance(expected, (list, tuple)) and len(expected) == 2:
				operator, operand = expected
				if operator == "is" and operand == "set":
					if actual in (None, ""):
						return False
				else:
					raise AssertionError(f"Unsupported filter operator: {operator}")
			elif actual != expected:
				return False
		return True

	def db_exists(self, doctype: str, filters=None) -> bool:
		if doctype == "User":
			if isinstance(filters, str):
				return filters in self.users
			return any(
				self._matches(account_name, account_row, filters)
				for account_name, account_row in self.users.items()
			)
		rows = self.records.get(doctype, {})
		if isinstance(filters, str):
			return filters in rows
		return any(self._matches(row_name, row, filters) for row_name, row in rows.items())

	def db_get_value(self, doctype: str, filters, fieldname="name", as_dict: bool = False, for_update: bool = False):
		if doctype == BANK_TRANSFER_DOCTYPE and self.hide_first_transfer_lookup:
			self.hide_first_transfer_lookup = False
			return None
		if doctype == "User":
			profile = self.users.get(filters) if isinstance(filters, str) else None
			if profile is None:
				return None
			if isinstance(fieldname, (list, tuple)):
				return tuple(profile.get(key) for key in fieldname)
			return profile.get(fieldname)
		rows = self.records.get(doctype, {})
		matched_name = None
		matched_row = None
		for row_name, row in rows.items():
			if self._matches(row_name, row, filters):
				matched_name = row_name
				matched_row = row
				break
		if matched_row is None:
			return None
		merged = {"name": matched_name, **matched_row}
		if isinstance(fieldname, (list, tuple)):
			if as_dict:
				return SimpleNamespace(**{key: merged.get(key) for key in fieldname})
			return tuple(merged.get(key) for key in fieldname)
		if as_dict:
			return SimpleNamespace(**{fieldname: merged.get(fieldname)})
		return merged.get(fieldname)

	def db_set_value(self, doctype: str, name: str, fieldname, field_value=None, update_modified: bool = True):
		row = self.records[doctype][name]
		if isinstance(fieldname, dict):
			row.update(fieldname)
		else:
			row[fieldname] = field_value

	def get_doc(self, doctype_or_mapping, name: str | None = None, for_update: bool = False):
		if isinstance(doctype_or_mapping, dict):
			return FakeDocument(self, copy.deepcopy(doctype_or_mapping))
		rows = self.records.get(doctype_or_mapping, {})
		if name not in rows:
			self.throw(f"{doctype_or_mapping} {name} not found", FakeDoesNotExistError)
		return FakeDocument(self, {"doctype": doctype_or_mapping, "name": name, **copy.deepcopy(rows[name])})

	def insert_document(self, document: FakeDocument) -> None:
		payload = document.snapshot()
		doctype = payload["doctype"]
		if not payload.get("name"):
			self.counter += 1
			prefix = "ptr-bt" if doctype == BANK_TRANSFER_DOCTYPE else "bt"
			payload["name"] = f"{prefix}-{self.counter:04d}"
			document.name = payload["name"]
		rows = self.records.setdefault(doctype, {})
		if payload["name"] in rows:
			raise FakeDuplicateEntryError(payload["name"])
		if doctype == BANK_TRANSFER_DOCTYPE:
			pair = (payload.get("bank_account"), payload.get("bank_reference"))
			for existing in rows.values():
				if (existing.get("bank_account"), existing.get("bank_reference")) == pair:
					raise FakeDuplicateEntryError(f"Duplicate bank reference: {pair}")
		payload.setdefault("owner", self.user)
		rows[payload["name"]] = payload

	def submit_document(self, document: FakeDocument) -> None:
		if document.doctype != BALANCE_TRANSACTION_DOCTYPE:
			raise AssertionError(f"Unexpected submit on {document.doctype}")
		has_submitted = any(
			row["team"] == document.team and row.get("docstatus") == 1
			for row in self.records[BALANCE_TRANSACTION_DOCTYPE].values()
		)
		last_balance = float(self.team_balance(document.team)) if has_submitted else 0
		# Mirror Press BalanceTransaction.before_submit: (last_balance or 0) + self.amount
		raw_ending_balance = (last_balance or 0) + document.amount
		ending_balance = Decimal(str(raw_ending_balance)).quantize(Decimal("0.01"))
		document.docstatus = 1
		document.ending_balance = float(ending_balance)
		document.unallocated_amount = float(Decimal(str(document.amount)).quantize(Decimal("0.01")))
		stored = self.records[BALANCE_TRANSACTION_DOCTYPE][document.name]
		stored["docstatus"] = 1
		stored["ending_balance"] = ending_balance
		stored["unallocated_amount"] = Decimal(str(document.unallocated_amount)).quantize(Decimal("0.01"))

	def insert_comment(
		self,
		*,
		reference_doctype: str,
		reference_name: str,
		comment_type: str,
		content: str,
		comment_email: str,
		comment_by: str | None,
	):
		self.counter += 1
		comment_name = f"comment-{self.counter:04d}"
		entry = {
			"doctype": COMMENT_DOCTYPE,
			"name": comment_name,
			"comment_type": comment_type,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"content": content,
			"comment_email": comment_email,
			"comment_by": comment_by,
		}
		self.records[COMMENT_DOCTYPE][comment_name] = entry
		return FakeDocument(self, entry)

	def comments_for(self, reference_doctype: str, reference_name: str) -> list[dict]:
		return [
			dict(row)
			for row in self.records[COMMENT_DOCTYPE].values()
			if row["reference_doctype"] == reference_doctype and row["reference_name"] == reference_name
		]

	def build_frappe_module(self) -> ModuleType:
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework._ = lambda message, *args, **kwargs: message
		framework.PermissionError = FakePermissionError
		framework.ValidationError = FakeValidationError
		framework.DuplicateEntryError = FakeDuplicateEntryError
		framework.DoesNotExistError = FakeDoesNotExistError
		framework.throw = self.throw
		framework.whitelist = lambda **_options: lambda function: function
		framework.get_roles = self.roles_of
		framework.has_permission = self.has_permission
		framework.get_doc = self.get_doc
		framework.conf = self.conf
		framework.session = SimpleNamespace(user=self.user, data=self.session_meta)
		framework.local = SimpleNamespace(response={}, response_headers=self.response_headers)
		framework.logger = lambda *_args, **_kwargs: SimpleNamespace(
			setLevel=lambda *_level: None,
			info=lambda record: self.audit_records.append(dict(record)),
		)
		framework.db = SimpleNamespace(
			exists=self.db_exists,
			get_value=self.db_get_value,
			set_value=self.db_set_value,
			savepoint=lambda _name: None,
			rollback=lambda **_kwargs: None,
			add_unique=Mock(),
		)
		document_module = ModuleType("frappe.model.document")
		document_module.Document = object
		model_module = ModuleType("frappe.model")
		model_module.document = document_module
		framework.model = model_module
		return framework


class OperatorBankTransferAndCreditTests(unittest.TestCase):
	def load_modules(self, site: FakePressBillingSite):
		framework = site.build_frappe_module()
		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(PACKAGE_ROOT / "api")]

		module_overrides = {
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"press_tr.api": api_package,
			# CC-P204: press_tr.api.ops also loads the iyzico refund client. These tests never call it.
			"requests": ModuleType("requests"),
		}
		cleared = (
			"press_tr.press_identity.operators",
			"press_tr.press_billing.ops",
			"press_tr.press_billing.refunds",
			"press_tr.iyzico",
			"press_tr.api.ops",
		)
		for patcher in (
			patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
			patch.dict(sys.modules, module_overrides),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for name in cleared:
			sys.modules.pop(name, None)
			self.addCleanup(sys.modules.pop, name, None)
		operators_module = importlib.import_module("press_tr.press_identity.operators")
		billing_ops_module = importlib.import_module("press_tr.press_billing.ops")
		endpoint_module = importlib.import_module("press_tr.api.ops")
		return framework, operators_module, billing_ops_module, endpoint_module

	def test_cc_p202_a_operator_records_bank_transfer_and_increases_balance_once(self):
		"""CC-P202-A: a billing operator records one bank transfer and increases team balance once."""
		site = FakePressBillingSite()
		_framework, _operators, _domain, ops_endpoint = self.load_modules(site)

		reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="1250.50",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="  trf-2026-0001  ",
			reason="Verified incoming wire receipt 2026-12-26",
		)

		self.assertEqual(reply["team"], "team-alpha")
		self.assertEqual(reply["bank_account"], SAMPLE_BANK_PRIMARY)
		self.assertEqual(reply["bank_reference"], "TRF-2026-0001")
		self.assertEqual(reply["amount"], "1250.50")
		self.assertEqual(reply["currency"], "TRY")
		self.assertTrue(reply["name"])
		self.assertTrue(reply["balance_transaction"])
		self.assertEqual(site.team_balance("team-alpha"), Decimal("1250.50"))
		self.assertEqual(site.records["Team"]["team-alpha"]["payment_mode"], "Prepaid Credits")
		self.assertEqual(len(site.records[BANK_TRANSFER_DOCTYPE]), 1)
		self.assertEqual(len(site.records[BALANCE_TRANSACTION_DOCTYPE]), 1)

		transaction_row = site.records[BALANCE_TRANSACTION_DOCTYPE][reply["balance_transaction"]]
		self.assertEqual(transaction_row["source"], "Prepaid Credits")
		self.assertEqual(Decimal(str(transaction_row["amount"])).quantize(Decimal("0.01")), Decimal("1250.50"))

		for target_doctype, target_name in (
			(BALANCE_TRANSACTION_DOCTYPE, reply["balance_transaction"]),
			(BANK_TRANSFER_DOCTYPE, reply["name"]),
		):
			comments = site.comments_for(target_doctype, target_name)
			self.assertEqual(len(comments), 1)
			self.assertEqual(comments[0]["comment_email"], BILLING_OPERATOR)
			self.assertIn(BILLING_OPERATOR, comments[0]["content"])
			self.assertIn("Verified incoming wire receipt 2026-12-26", comments[0]["content"])

	def test_cc_p202_b_replayed_transfer_returns_first_record_without_changing_balance(self):
		"""CC-P202-B: repeating the same account, reference and amount returns the first record."""
		site = FakePressBillingSite()
		_framework, _operators, _domain, ops_endpoint = self.load_modules(site)

		first_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="500.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="ref-ab-900",
			reason="Initial wire entry",
		)
		site.response_headers.clear()
		second_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount=500,
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="  REF-ab-900 ",
			reason="Operator retried after network timeout",
		)

		self.assertEqual(second_reply, first_reply)
		self.assertEqual(site.response_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("500.00"))
		self.assertEqual(len(site.records[BANK_TRANSFER_DOCTYPE]), 1)
		self.assertEqual(len(site.records[BALANCE_TRANSACTION_DOCTYPE]), 1)
		self.assertEqual(
			len(site.comments_for(BALANCE_TRANSACTION_DOCTYPE, first_reply["balance_transaction"])),
			1,
		)

		# Simulate a concurrent duplicate hitting the database unique index on insert.
		site.hide_first_transfer_lookup = True
		site.response_headers.clear()
		concurrent_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount=Decimal("500.00"),
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="REF-AB-900",
			reason="Concurrent duplicate submission",
		)
		self.assertEqual(concurrent_reply, first_reply)
		self.assertEqual(site.response_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("500.00"))
		self.assertEqual(len(site.records[BALANCE_TRANSACTION_DOCTYPE]), 1)

	def test_cc_p202_c_conflicting_transfer_returns_422_bank_reference_conflict_error(self):
		"""CC-P202-C: reusing a bank reference on the same account with different details returns 422."""
		site = FakePressBillingSite()
		_framework, _operators, billing_ops, ops_endpoint = self.load_modules(site)

		first_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="500.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="wire-77",
			reason="Original wire receipt",
		)

		conflict_cases = (
			{"team": "team-alpha", "amount": "750.00", "currency": "TRY"},
			{"team": "team-beta", "amount": "500.00", "currency": "TRY"},
			{"team": "team-alpha", "amount": "500.00", "currency": "USD"},
		)
		for conflict_fields in conflict_cases:
			with self.subTest(conflict_fields=conflict_fields):
				with self.assertRaises(billing_ops.BankReferenceConflictError) as caught:
					ops_endpoint.record_bank_transfer(
						team=conflict_fields["team"],
						amount=conflict_fields["amount"],
						bank_account=SAMPLE_BANK_PRIMARY,
						bank_reference="  WIRE-77 ",
						reason="Conflicting retry",
						currency=conflict_fields["currency"],
					)
				self.assertEqual(caught.exception.http_status_code, 422)
				self.assertEqual(str(caught.exception), "This bank reference is already used.")

		self.assertEqual(site.team_balance("team-alpha"), Decimal("500.00"))
		self.assertEqual(site.team_balance("team-beta"), Decimal("0.00"))
		self.assertEqual(len(site.records[BALANCE_TRANSACTION_DOCTYPE]), 1)

		# A different receiving bank account may legitimately produce the same reference string.
		second_bank_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="300.00",
			bank_account=SAMPLE_BANK_SECONDARY,
			bank_reference="WIRE-77",
			reason="Separate bank receipt with same bank-local reference",
		)
		self.assertNotEqual(second_bank_reply["name"], first_reply["name"])
		self.assertEqual(site.team_balance("team-alpha"), Decimal("800.00"))

	def test_cc_p202_d_non_operator_callers_receive_403(self):
		"""CC-P202-D: callers without a registered Press Ops Billing operator identity get HTTP 403."""
		unregistered_billing = "rogue-billing@example.test"
		denied_callers = (
			"Guest",
			CUSTOMER_USER,
			SUPPORT_OPERATOR,
			ADMIN_OPERATOR,
			SERVICE_ACCOUNT,
			"Administrator",
			unregistered_billing,
		)
		for caller in denied_callers:
			with self.subTest(caller=caller):
				site = FakePressBillingSite()
				site.users[unregistered_billing] = {
					"enabled": 1,
					"user_type": "System User",
					"roles": ["Press Ops Billing", "Desk User", "All", "Guest"],
					"role_profile_name": None,
				}
				site.user = caller
				_framework, _operators, _domain, ops_endpoint = self.load_modules(site)

				with self.assertRaises(FakePermissionError) as transfer_denied:
					ops_endpoint.record_bank_transfer(
						team="team-alpha",
						amount="100.00",
						bank_account=SAMPLE_BANK_PRIMARY,
						bank_reference="ref-denied",
						reason="Unauthorized attempt",
					)
				self.assertEqual(transfer_denied.exception.http_status_code, 403)

				with self.assertRaises(FakePermissionError) as credit_denied:
					ops_endpoint.allocate_credit(
						team="team-alpha",
						amount="100.00",
						source="Free Credits",
						reason="Unauthorized attempt",
					)
				self.assertEqual(credit_denied.exception.http_status_code, 403)
				self.assertEqual(site.team_balance("team-alpha"), Decimal("0.00"))
				self.assertEqual(site.records[BANK_TRANSFER_DOCTYPE], {})
				self.assertEqual(site.records[BALANCE_TRANSACTION_DOCTYPE], {})

		# Case-altered identity link subject must also be denied (exact link check).
		tampered_site = FakePressBillingSite()
		tampered_site.records[IDENTITY_LINK_DOCTYPE]["link-billing"]["subject"] = BILLING_SUBJECT.upper()
		_framework, _operators, _domain, tampered_endpoint = self.load_modules(tampered_site)
		with self.assertRaises(FakePermissionError):
			tampered_endpoint.allocate_credit(
				team="team-alpha",
				amount="50.00",
				source="Free Credits",
				reason="Mismatched identity link",
			)

	def test_cc_p202_allocate_credit_records_source_operator_and_reason_comment(self):
		"""allocate_credit adds positive credit with the chosen source and writes operator and reason."""
		site = FakePressBillingSite()
		_framework, _operators, _domain, ops_endpoint = self.load_modules(site)

		allocated = ops_endpoint.allocate_credit(
			team="team-alpha",
			amount="275.25",
			source="Free Credits",
			reason="SLA credit approved under ticket SUP-402",
		)

		self.assertEqual(allocated["team"], "team-alpha")
		self.assertEqual(allocated["amount"], "275.25")
		self.assertEqual(allocated["currency"], "TRY")
		self.assertEqual(allocated["source"], "Free Credits")
		self.assertEqual(allocated["ending_balance"], "275.25")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("275.25"))

		comments = site.comments_for(BALANCE_TRANSACTION_DOCTYPE, allocated["name"])
		self.assertEqual(len(comments), 1)
		self.assertEqual(comments[0]["comment_email"], BILLING_OPERATOR)
		self.assertIn(BILLING_OPERATOR, comments[0]["content"])
		self.assertIn("SLA credit approved under ticket SUP-402", comments[0]["content"])

		second_allocated = ops_endpoint.allocate_credit(
			team="team-alpha",
			amount="124.75",
			source="Prepaid Credits",
			reason="Manual balance top-up adjustment",
		)
		self.assertEqual(second_allocated["ending_balance"], "400.00")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("400.00"))

	def test_cc_p202_mandatory_reason_and_input_validation(self):
		"""Every call requires a non-empty reason, positive two-decimal amount, and valid identifiers."""
		site = FakePressBillingSite()
		_framework, _operators, _domain, ops_endpoint = self.load_modules(site)

		for blank_reason in (None, "", "   "):
			with self.subTest(blank_reason=blank_reason):
				with self.assertRaises(FakeValidationError):
					ops_endpoint.record_bank_transfer(
						team="team-alpha",
						amount="100.00",
						bank_account=SAMPLE_BANK_PRIMARY,
						bank_reference="ref-reason",
						reason=blank_reason,
					)
				with self.assertRaises(FakeValidationError):
					ops_endpoint.allocate_credit(
						team="team-alpha",
						amount="100.00",
						source="Free Credits",
						reason=blank_reason,
					)

		for bad_amount in (None, "", "0", "0.00", 0, -25, "-25.00", "12.345", True, False, "abc"):
			with self.subTest(bad_amount=bad_amount):
				with self.assertRaises(FakeValidationError):
					ops_endpoint.allocate_credit(
						team="team-alpha",
						amount=bad_amount,
						source="Free Credits",
						reason="Testing invalid amount",
					)

		with self.assertRaises(FakeValidationError):
			ops_endpoint.allocate_credit(
				team="team-alpha",
				amount="50.00",
				source="Unknown Source",
				reason="Testing invalid source",
			)

		with self.assertRaises(FakeValidationError):
			ops_endpoint.record_bank_transfer(
				team="team-alpha",
				amount="50.00",
				bank_account=SAMPLE_BANK_PRIMARY,
				bank_reference="ref-wrong-currency",
				reason="Wrong currency for TRY team",
				currency="USD",
			)

		self.assertEqual(site.team_balance("team-alpha"), Decimal("0.00"))
		self.assertEqual(site.records[BANK_TRANSFER_DOCTYPE], {})
		self.assertEqual(site.records[BALANCE_TRANSACTION_DOCTYPE], {})

	def test_cc_p202_doctype_declares_unique_database_index_and_closed_ai_writes(self):
		"""PTR Bank Transfer defines the composite unique database index and closes generic AI writes."""
		doctype_dir = PACKAGE_ROOT / "press_billing" / "doctype" / "ptr_bank_transfer"
		definition = json.loads((doctype_dir / "ptr_bank_transfer.json").read_text(encoding="utf-8"))
		self.assertEqual(definition["name"], BANK_TRANSFER_DOCTYPE)
		self.assertEqual(definition["module"], "Press Billing")
		fields_by_name = {field["fieldname"]: field for field in definition["fields"]}
		for required_field in (
			"team",
			"bank_account",
			"bank_reference",
			"amount",
			"currency",
			"balance_transaction",
			"reason",
		):
			self.assertIn(required_field, fields_by_name)
			self.assertEqual(fields_by_name[required_field]["read_only"], 1)
			self.assertTrue(fields_by_name[required_field]["description"])

		site = FakePressBillingSite()
		framework, _operators, _domain, _ops_endpoint = self.load_modules(site)
		sys.modules.pop("press_tr.press_billing.doctype.ptr_bank_transfer.ptr_bank_transfer", None)
		doctype_module = importlib.import_module(
			"press_tr.press_billing.doctype.ptr_bank_transfer.ptr_bank_transfer"
		)
		doctype_module.on_doctype_update()
		framework.db.add_unique.assert_called_once_with(
			BANK_TRANSFER_DOCTYPE,
			["bank_account", "bank_reference"],
			constraint_name="unique_bank_account_reference",
		)

		hooks_namespace = runpy.run_path(str(PACKAGE_ROOT / "hooks.py"))
		self.assertIn(BANK_TRANSFER_DOCTYPE, hooks_namespace["ai_write_closed_doctypes"])


if __name__ == "__main__":
	unittest.main()
