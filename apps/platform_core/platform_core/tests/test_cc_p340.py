# SPDX-License-Identifier: MIT
"""CC-P340: dated 20% reseller commission setting, earned/reversed ledger rows, and isolated reseller listing.

Acceptance criteria verified from `platform_core.api.reseller` and `platform_core.reseller.commissions`:
- CC-P340-A: a reseller's linked customer pays a 1000.00 TRY tax-exclusive invoice -> a 200.00 TRY
  earned commission row is written at 20.00%.
- CC-P340-B: the paid invoice is refunded -> a -200.00 TRY reversal row claws back the commission
  at the invoice's frozen rate, bringing net commission for that invoice to 0.00 TRY.
- CC-P340-C: another reseller opens `list_commissions` -> the first reseller's rows never appear;
  non-admin roles (`Reseller Assistant`, `Tenant Admin`, `Guest`) are refused with 403.
- CC-P340-D: the commission rate is set to 25.00% in a new dated record -> old commission rows stay
  at 20.00% (200.00 TRY) and refunds of old invoices claw back at 20.00%, while newly paid invoices
  on or after the effective date use 25.00%.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import sys
import types
import unittest
import uuid
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parents[2]
CONTRACT_FILE = REPO_ROOT / "contracts" / "platform_core-reseller.openapi.yaml"

LINK_DOCTYPE = "PLT Reseller Customer Link"
RATE_DOCTYPE = "PLT Reseller Commission Rate"
ENTRY_DOCTYPE = "PLT Reseller Commission Entry"

RESELLER_A_SITE = "bayi-a-p340.example.test"
RESELLER_B_SITE = "bayi-b-p340.example.test"
CUSTOMER_A_SITE = "musteri-a-p340.example.test"
CUSTOMER_B_SITE = "musteri-b-p340.example.test"
DIRECT_CUSTOMER_SITE = "dogrudan-musteri-p340.example.test"


def _has_active_frappe_site() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is None or getattr(loaded, "__file__", None) is None:
		return False
	local_ctx = getattr(loaded, "local", None)
	active_site = getattr(local_ctx, "site", None)
	database = getattr(loaded, "db", None)
	return bool(active_site and database is not None and callable(getattr(database, "get_value", None)))


class _FakeDuplicateEntryError(Exception):
	"""Simulated unique key conflict in the stand-in site database."""


class _FakePermissionError(PermissionError):
	http_status_code = 403


class _FakeValidationError(ValueError):
	http_status_code = 417


class _FakeDoesNotExistError(LookupError):
	http_status_code = 404


class _FakeDocument:
	"""Simulated Frappe Document persisted into `_FakeSiteDatabase`."""

	def __init__(self, database: _FakeSiteDatabase, fields: Mapping[str, object]) -> None:
		self._database = database
		self._fields = dict(fields)
		self.doctype = str(fields["doctype"])
		raw_name = fields.get("name")
		self.name = str(raw_name) if raw_name else hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:10]
		self._fields["name"] = self.name
		for key, val in self._fields.items():
			setattr(self, key, val)

	def get(self, key: str, default: object = None) -> object:
		return self._fields.get(key, default)

	def db_insert(self, *, ignore_if_duplicate: bool = False) -> None:
		self._database.insert_row(self.doctype, dict(self._fields), ignore_if_duplicate=ignore_if_duplicate)

	def insert(self, *, ignore_permissions: bool = False) -> _FakeDocument:
		del ignore_permissions
		self._database.insert_row(self.doctype, dict(self._fields))
		return self


class _FakeSiteDatabase:
	"""In-process relational store representing a Frappe site database when no bench is active."""

	def __init__(self) -> None:
		self.tables: dict[str, dict[str, dict[str, object]]] = {
			LINK_DOCTYPE: {},
			RATE_DOCTYPE: {},
			ENTRY_DOCTYPE: {},
		}
		self._sequence = 0

	def insert_row(
		self,
		doctype: str,
		row_fields: dict[str, object],
		*,
		ignore_if_duplicate: bool = False,
	) -> None:
		table = self.tables.setdefault(doctype, {})
		primary_key = str(row_fields["name"])
		if primary_key in table:
			if ignore_if_duplicate:
				return
			raise _FakeDuplicateEntryError(f"Duplicate primary key {primary_key} in {doctype}")
		for unique_col in ("customer_tenant", "entry_key"):
			if doctype == ENTRY_DOCTYPE and unique_col == "customer_tenant":
				continue
			candidate = row_fields.get(unique_col)
			has_match = candidate is not None and any(
				existing.get(unique_col) == candidate for existing in table.values()
			)
			if has_match:
				if ignore_if_duplicate:
					return
				raise _FakeDuplicateEntryError(f"Duplicate {unique_col}={candidate!r} in {doctype}")
		self._sequence += 1
		stored = copy.deepcopy(row_fields)
		stored.setdefault("creation", f"2026-12-26 10:00:{self._sequence:04d}")
		table[primary_key] = stored

	@staticmethod
	def _matches(row: Mapping[str, object], filters: object) -> bool:
		if filters is None:
			return True
		if isinstance(filters, str):
			return row.get("name") == filters
		if isinstance(filters, Mapping):
			for col, expected in filters.items():
				actual = row.get(col)
				if isinstance(expected, (list, tuple)) and len(expected) == 2:
					operator, bound = expected
					if operator == "<=" and not (str(actual or "") <= str(bound)):
						return False
					if operator == "!=" and actual == bound:
						return False
				elif actual != expected:
					return False
			return True
		return False

	def exists(self, doctype: str, name_or_filters: object = None) -> object:
		if doctype == "DocType" and isinstance(name_or_filters, str):
			return name_or_filters if name_or_filters in self.tables else None
		for key, row in self.tables.get(doctype, {}).items():
			if self._matches(row, name_or_filters):
				return key
		return None

	def count(self, doctype: str, filters: object = None) -> int:
		return sum(1 for row in self.tables.get(doctype, {}).values() if self._matches(row, filters))

	def get_value(
		self,
		doctype: str,
		filters: object,
		fieldname: object = "name",
		*,
		as_dict: bool = False,
		for_update: bool = False,
		order_by: str | None = None,
	) -> object:
		del for_update
		matched = self._sorted_rows(
			[row for row in self.tables.get(doctype, {}).values() if self._matches(row, filters)],
			order_by,
		)
		if not matched:
			return None
		first = matched[0]
		if isinstance(fieldname, (list, tuple)):
			if as_dict:
				return {col: copy.deepcopy(first.get(col)) for col in fieldname}
			return tuple(copy.deepcopy(first.get(col)) for col in fieldname)
		if as_dict:
			return {str(fieldname): copy.deepcopy(first.get(str(fieldname)))}
		return copy.deepcopy(first.get(str(fieldname)))

	def get_all(
		self,
		doctype: str,
		*,
		filters: object = None,
		fields: list[str] | tuple[str, ...] | None = None,
		order_by: str | None = None,
		limit_start: int = 0,
		limit_page_length: int | None = None,
		for_update: bool = False,
	) -> list[dict[str, object]]:
		del for_update
		matched = self._sorted_rows(
			[row for row in self.tables.get(doctype, {}).values() if self._matches(row, filters)],
			order_by,
		)
		if limit_start:
			matched = matched[limit_start:]
		if limit_page_length is not None and limit_page_length > 0:
			matched = matched[:limit_page_length]
		selected: list[dict[str, object]] = []
		for row in matched:
			if not fields or fields == ["*"]:
				selected.append(copy.deepcopy(row))
			else:
				selected.append({col: copy.deepcopy(row.get(col)) for col in fields})
		return selected

	@staticmethod
	def _sorted_rows(rows: list[dict[str, object]], order_by: str | None) -> list[dict[str, object]]:
		ordered_rows = list(rows)
		if not order_by:
			return ordered_rows
		clauses = [part.strip() for part in order_by.split(",") if part.strip()]
		for clause in reversed(clauses):
			tokens = clause.split()
			col = tokens[0]
			reverse = len(tokens) > 1 and tokens[1].lower() == "desc"
			ordered_rows.sort(
				key=lambda record_row, field=col: str(record_row.get(field, "")),
				reverse=reverse,
			)
		return ordered_rows

	def delete(self, doctype: str, filters: object = None) -> None:
		table = self.tables.get(doctype, {})
		for key in [pk for pk, row in table.items() if self._matches(row, filters)]:
			table.pop(key, None)

	@staticmethod
	def is_duplicate_entry(error: BaseException) -> bool:
		return isinstance(error, _FakeDuplicateEntryError)

	def commit(self) -> None:
		return None


class _FakeFrappeRuntime:
	"""Stand-in Frappe module providing session, site, roles, and relational tables."""

	DuplicateEntryError = _FakeDuplicateEntryError
	PermissionError = _FakePermissionError
	ValidationError = _FakeValidationError
	DoesNotExistError = _FakeDoesNotExistError

	def __init__(self) -> None:
		self.db = _FakeSiteDatabase()
		self.local = types.SimpleNamespace(
			site=RESELLER_A_SITE,
			flags=types.SimpleNamespace(in_install=False),
		)
		self.session = types.SimpleNamespace(user="Administrator")
		self.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
		self._roles_by_user: dict[str, list[str]] = {
			"Administrator": ["Administrator", "System Manager", "Platform Operator"],
			"operator@example.test": ["Platform Operator"],
			"reseller-a@example.test": ["Reseller Admin"],
			"reseller-b@example.test": ["Reseller Admin"],
			"assistant-a@example.test": ["Reseller Assistant"],
			"tenant-admin@example.test": ["Tenant Admin"],
			"Guest": ["Guest"],
		}

	@staticmethod
	def translate_text(message: str, context: str | None = None) -> str:
		del context
		return message

	@staticmethod
	def whitelist(*unused_args: object, **unused_kwargs: object):
		del unused_args, unused_kwargs
		return lambda fn: fn

	def get_roles(self, user: str | None = None) -> list[str]:
		target = user or self.session.user
		return list(self._roles_by_user.get(target, []))

	def get_all(self, doctype: str, **kwargs: object) -> list[dict[str, object]]:
		kwargs.pop("ignore_permissions", None)
		return self.db.get_all(doctype, **kwargs)

	def get_doc(
		self,
		doc_or_doctype: object = None,
		name: str | None = None,
		**kwargs: object,
	) -> _FakeDocument:
		if isinstance(doc_or_doctype, Mapping):
			return _FakeDocument(self.db, doc_or_doctype)
		if kwargs:
			payload = dict(kwargs)
			if isinstance(doc_or_doctype, str) and "doctype" not in payload:
				payload["doctype"] = doc_or_doctype
			return _FakeDocument(self.db, payload)
		raise LookupError(f"Unexpected get_doc({doc_or_doctype!r}, {name!r})")

	@classmethod
	def throw(
		cls,
		message: str,
		exc: type[BaseException] = _FakeValidationError,
		**unused_kw: object,
	) -> None:
		del unused_kw
		raise exc(message)


def _load_reseller_modules(stand_in_runtime: _FakeFrappeRuntime | None):
	if stand_in_runtime is None:
		import frappe as live_frappe

		api_mod = importlib.import_module("platform_core.api.reseller")
		commissions_mod = importlib.import_module("platform_core.reseller.commissions")
		return live_frappe, api_mod, commissions_mod

	installed_frappe = False
	try:
		installed_frappe = importlib.util.find_spec("frappe") is not None
	except ValueError:
		installed_frappe = False

	fake_utils = types.ModuleType("frappe.utils")
	fake_utils.now_datetime = lambda: "2026-12-26 12:00:00"
	fake_utils.validate_email_address = lambda email: "@" in str(email)
	fake_limiter = types.ModuleType("frappe.rate_limiter")
	fake_limiter.rate_limit = lambda *unused_a, **unused_kw: lambda fn: fn
	fake_frappe_mod = types.ModuleType("frappe")
	fake_frappe_mod.__path__ = []  # type: ignore[attr-defined]
	for attr in (
		"DuplicateEntryError",
		"PermissionError",
		"ValidationError",
		"DoesNotExistError",
		"db",
		"local",
		"session",
		"flags",
		"whitelist",
		"get_roles",
		"get_all",
		"get_doc",
		"throw",
	):
		setattr(fake_frappe_mod, attr, getattr(stand_in_runtime, attr))
	fake_frappe_mod.__dict__["_"] = stand_in_runtime.translate_text
	fake_frappe_mod.utils = fake_utils
	fake_frappe_mod.rate_limiter = fake_limiter

	if str(PACKAGE_ROOT.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE_ROOT.parent))

	api_package = types.ModuleType("platform_core.api")
	api_package.__path__ = [str(PACKAGE_ROOT / "api")]  # type: ignore[attr-defined]
	modules_patch: dict[str, types.ModuleType] = {
		"frappe": fake_frappe_mod,
		"platform_core.api": api_package,
	}
	if not installed_frappe:
		modules_patch["frappe.utils"] = fake_utils
		modules_patch["frappe.rate_limiter"] = fake_limiter
	patcher = patch.dict(sys.modules, modules_patch)
	patcher.start()
	for mod_name in (
		"platform_core.api.reseller",
		"platform_core.reseller.customers",
		"platform_core.reseller.commissions",
	):
		sys.modules.pop(mod_name, None)
	commissions_mod = importlib.import_module("platform_core.reseller.commissions")
	api_mod = importlib.import_module("platform_core.api.reseller")
	return fake_frappe_mod, api_mod, commissions_mod, patcher


class CCP340ResellerCommissionTest(unittest.TestCase):
	"""Verify CC-P340-A, CC-P340-B, CC-P340-C, and CC-P340-D through product entrypoints."""

	def setUp(self) -> None:
		self._patcher = None
		self._created_users: list[str] = []
		self._created_customers = [CUSTOMER_A_SITE, CUSTOMER_B_SITE]
		self._created_invoices: list[str] = []

		if _has_active_frappe_site():
			self.live = True
			self.frappe, self.reseller_api, self.commissions = _load_reseller_modules(None)
			self._original_site = self.frappe.local.site
			self.reseller_a_site = self._original_site
			self.reseller_b_site = RESELLER_B_SITE
			self.frappe.set_user("Administrator")
			self._cleanup_live_records()
			self.operator_user = self._ensure_live_user(
				"cc.p340.operator@example.test",
				role="Platform Operator",
			)
			self.reseller_admin_user = self._ensure_live_user(
				"cc.p340.reseller.admin@example.test", role_profile="Reseller Admin"
			)
			self.reseller_assistant_user = self._ensure_live_user(
				"cc.p340.reseller.assistant@example.test", role_profile="Reseller Assistant"
			)
			self.tenant_admin_user = self._ensure_live_user(
				"cc.p340.tenant.admin@example.test", role_profile="Tenant Admin"
			)
		else:
			self.live = False
			stand_in = _FakeFrappeRuntime()
			self.frappe, self.reseller_api, self.commissions, self._patcher = _load_reseller_modules(stand_in)
			self._original_site = RESELLER_A_SITE
			self.reseller_a_site = RESELLER_A_SITE
			self.reseller_b_site = RESELLER_B_SITE
			self.operator_user = "operator@example.test"
			self.reseller_admin_user = "reseller-a@example.test"
			self.reseller_assistant_user = "assistant-a@example.test"
			self.tenant_admin_user = "tenant-admin@example.test"

		self.commissions.ensure_commission_rates()
		self._insert_customer_link(self.reseller_a_site, CUSTOMER_A_SITE, "Ornek Musteri A")
		self._insert_customer_link(self.reseller_b_site, CUSTOMER_B_SITE, "Ornek Musteri B")

	def tearDown(self) -> None:
		try:
			if self.live:
				self.frappe.local.site = self._original_site
				self.frappe.set_user("Administrator")
				self._cleanup_live_records()
				for email in self._created_users:
					if self.frappe.db.exists("User", email):
						self.frappe.delete_doc("User", email, force=True, ignore_permissions=True)
				self.frappe.db.commit()
		finally:
			if self._patcher is not None:
				self._patcher.stop()

	def _ensure_live_user(
		self,
		email: str,
		*,
		role: str | None = None,
		role_profile: str | None = None,
	) -> str:
		if not self.frappe.db.exists("User", email):
			payload: dict[str, object] = {
				"doctype": "User",
				"email": email,
				"first_name": email.split("@", 1)[0],
				"send_welcome_email": 0,
			}
			if role is not None:
				payload["roles"] = [{"role": role}]
			if role_profile is not None:
				payload["role_profiles"] = [{"role_profile": role_profile}]
			self.frappe.get_doc(payload).insert(ignore_permissions=True)
			self._created_users.append(email)
		return email

	def _cleanup_live_records(self) -> None:
		for customer in self._created_customers:
			self.frappe.db.delete(LINK_DOCTYPE, {"customer_tenant": customer})
		self.frappe.db.delete(ENTRY_DOCTYPE)
		self.frappe.db.delete(RATE_DOCTYPE)
		self.commissions.ensure_commission_rates()

	def _insert_customer_link(self, reseller_site: str, customer_site: str, customer_name: str) -> None:
		doc = self.frappe.get_doc(
			{
				"doctype": LINK_DOCTYPE,
				"name": hashlib.sha256(f"link:{reseller_site}:{customer_site}".encode()).hexdigest()[:10],
				"reseller_tenant": reseller_site,
				"customer_tenant": customer_site,
				"customer_name": customer_name,
				"site_status": "Active",
			}
		)
		if self.live:
			doc.insert(ignore_permissions=True)
		else:
			doc.db_insert()

	def _act_as(self, user: str, site: str | None = None) -> None:
		if site is not None:
			self.frappe.local.site = site
		if self.live:
			self.frappe.set_user(user)
		else:
			self.frappe.session.user = user

	def test_contract_replaces_old_no_commission_clause_with_dated_twenty_percent_rule(self) -> None:
		contract_text = CONTRACT_FILE.read_text(encoding="utf-8")
		self.assertNotIn("No endpoint carries a price, a discount or a commission rate.", contract_text)
		self.assertIn("26 December 2026", contract_text)
		self.assertIn("20%", contract_text)
		self.assertIn("PLT Reseller Commission Rate", contract_text)
		self.assertIn("PLT Reseller Commission Entry", contract_text)
		self.assertIn("/platform_core.api.reseller.list_commissions:", contract_text)
		self.assertIn("/platform_core.api.reseller.set_commission_rate:", contract_text)
		self.assertIn("/platform_core.api.reseller.record_paid_invoice:", contract_text)
		self.assertIn("/platform_core.api.reseller.record_invoice_refund:", contract_text)

	def test_initial_twenty_percent_rate_comes_from_dated_record_not_hardcoded_fallback(self) -> None:
		seed_rows = self.commissions.load_seed_commission_rates()
		self.assertEqual(len(seed_rows), 1)
		self.assertEqual(seed_rows[0]["effective_from"], "2026-12-26")
		self.assertEqual(seed_rows[0]["commission_rate"], "20.00")
		self.assertEqual(self.frappe.db.count(RATE_DOCTYPE), 1)

		# Before the 2026-12-26 decision date, no rate applies and the service refuses without guessing.
		self._act_as(self.operator_user, self.reseller_a_site)
		with self.assertRaises(self.frappe.ValidationError):
			self.reseller_api.record_paid_invoice(
				customer_tenant=CUSTOMER_A_SITE,
				invoice_number="INV-P340-BEFORE-DECISION",
				net_amount="1000.00",
				currency="TRY",
				paid_on="2026-12-25",
			)

		# With an empty rate store (no dated setting record at all), calculation also refuses.
		empty_service = self.commissions.ResellerCommissionService(
			context=self.commissions.StaticResellerCallContext(
				user=self.operator_user,
				roles=("Platform Operator",),
				site=self.reseller_a_site,
			),
			link_store=self.commissions.InMemoryCustomerLinkStore({CUSTOMER_A_SITE: self.reseller_a_site}),
			rate_store=self.commissions.InMemoryCommissionRateStore(),
			entry_store=self.commissions.InMemoryCommissionEntryStore(),
		)
		with self.assertRaises(self.commissions.CommissionRateNotConfiguredError):
			empty_service.record_paid_invoice(
				customer_tenant=CUSTOMER_A_SITE,
				invoice_number="INV-P340-NO-RATE",
				net_amount="1000.00",
				currency="TRY",
				paid_on="2026-12-26",
				seed_defaults=False,
			)

	def test_cc_p340_a_paid_thousand_try_tax_exclusive_invoice_writes_two_hundred_try_row(self) -> None:
		"""CC-P340-A: a linked customer pays a 1000 TL tax-exclusive invoice -> 200 TL commission row."""
		invoice_no = f"INV-P340-A-{uuid.uuid4().hex[:8].upper()}"
		self._created_invoices.append(invoice_no)

		self._act_as(self.operator_user, self.reseller_a_site)
		recorded = self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=invoice_no,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
			payment_reference="FAKE-PAY-P340-A",
		)
		self.assertIsNotNone(recorded)
		self.assertEqual(recorded["customer_tenant"], CUSTOMER_A_SITE)
		self.assertEqual(recorded["invoice_number"], invoice_no)
		self.assertEqual(recorded["entry_type"], "Earned")
		self.assertEqual(recorded["currency"], "TRY")
		self.assertEqual(recorded["net_amount"], "1000.00")
		self.assertEqual(recorded["commission_rate"], "20.00")
		self.assertEqual(recorded["commission_amount"], "200.00")
		self.assertEqual(recorded["occurred_on"], "2026-12-26")

		# Duplicate delivery of the exact same paid invoice stays idempotent and writes no second row.
		repeated = self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=invoice_no,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
			payment_reference="FAKE-PAY-P340-A",
		)
		self.assertEqual(repeated["entry_id"], recorded["entry_id"])

		# A direct customer without a reseller link generates no commission row.
		unlinked = self.reseller_api.record_paid_invoice(
			customer_tenant=DIRECT_CUSTOMER_SITE,
			invoice_number=f"INV-DIRECT-{uuid.uuid4().hex[:6].upper()}",
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)
		self.assertIsNone(unlinked)

		self._act_as(self.reseller_admin_user, self.reseller_a_site)
		rows = self.reseller_api.list_commissions()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["invoice_number"], invoice_no)
		self.assertEqual(rows[0]["commission_amount"], "200.00")

		if self.live:
			self._act_as("Administrator", self.reseller_a_site)
			stored_doc = self.frappe.get_doc(ENTRY_DOCTYPE, rows[0]["entry_id"])
			stored_doc.commission_amount = "999.00"
			with self.assertRaises(self.frappe.ValidationError):
				stored_doc.save(ignore_permissions=True)
			with self.assertRaises(self.frappe.ValidationError):
				stored_doc.db_set("commission_rate", "99.00")

	def test_cc_p340_b_refunded_invoice_claws_back_the_commission(self) -> None:
		"""CC-P340-B: refunding the paid invoice reverses the 200 TL earned commission to 0 TL net."""
		invoice_no = f"INV-P340-B-{uuid.uuid4().hex[:8].upper()}"
		self._created_invoices.append(invoice_no)

		self._act_as(self.operator_user, self.reseller_a_site)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=invoice_no,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
			payment_reference="FAKE-PAY-P340-B",
		)
		reversal = self.reseller_api.record_invoice_refund(
			invoice_number=invoice_no,
			refund_reference="FAKE-REF-P340-B",
			refunded_on="2026-12-27",
		)
		self.assertEqual(reversal["entry_type"], "Reversal")
		self.assertEqual(reversal["invoice_number"], invoice_no)
		self.assertEqual(reversal["net_amount"], "-1000.00")
		self.assertEqual(reversal["commission_rate"], "20.00")
		self.assertEqual(reversal["commission_amount"], "-200.00")
		self.assertEqual(reversal["occurred_on"], "2026-12-27")

		# Repeating the same refund reference is idempotent; an extra refund fails because 0 remains.
		same_reversal = self.reseller_api.record_invoice_refund(
			invoice_number=invoice_no,
			refund_reference="FAKE-REF-P340-B",
			refunded_on="2026-12-27",
		)
		self.assertEqual(same_reversal["entry_id"], reversal["entry_id"])
		with self.assertRaises(self.frappe.ValidationError):
			self.reseller_api.record_invoice_refund(
				invoice_number=invoice_no,
				refund_reference="FAKE-REF-P340-B-EXTRA",
				refunded_on="2026-12-28",
			)

		self._act_as(self.reseller_admin_user, self.reseller_a_site)
		rows = self.reseller_api.list_commissions()
		self.assertEqual([row["entry_type"] for row in rows], ["Earned", "Reversal"])
		net_commission = sum((Decimal(row["commission_amount"]) for row in rows), Decimal("0.00"))
		self.assertEqual(net_commission, Decimal("0.00"))

	def test_cc_p340_c_another_reseller_and_other_roles_cannot_see_first_resellers_rows(self) -> None:
		"""CC-P340-C: a second reseller never sees the first reseller's commission rows."""
		invoice_a = f"INV-P340-CA-{uuid.uuid4().hex[:8].upper()}"
		invoice_b = f"INV-P340-CB-{uuid.uuid4().hex[:8].upper()}"

		self._act_as(self.operator_user, self.reseller_a_site)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=invoice_a,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)

		# Another reseller without any paid customer invoices sees an empty list.
		self._act_as(self.reseller_admin_user, self.reseller_b_site)
		empty_for_b = self.reseller_api.list_commissions()
		self.assertEqual(empty_for_b, [])

		# When the second reseller also earns commission, each reseller sees strictly its own rows.
		self._act_as(self.operator_user, self.reseller_b_site)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_B_SITE,
			invoice_number=invoice_b,
			net_amount="500.00",
			currency="TRY",
			paid_on="2026-12-26",
		)

		self._act_as(self.reseller_admin_user, self.reseller_b_site)
		rows_b = self.reseller_api.list_commissions()
		self.assertEqual([row["invoice_number"] for row in rows_b], [invoice_b])
		self.assertEqual([row["customer_tenant"] for row in rows_b], [CUSTOMER_B_SITE])
		self.assertEqual(rows_b[0]["commission_amount"], "100.00")

		self._act_as(self.reseller_admin_user, self.reseller_a_site)
		rows_a = self.reseller_api.list_commissions()
		self.assertEqual([row["invoice_number"] for row in rows_a], [invoice_a])
		self.assertEqual([row["customer_tenant"] for row in rows_a], [CUSTOMER_A_SITE])

		# Reseller Assistant, Tenant Admin, and Guest are all denied on list_commissions.
		for denied_user in ("Guest", self.reseller_assistant_user, self.tenant_admin_user):
			with self.subTest(user=denied_user):
				self._act_as(denied_user, self.reseller_a_site)
				with self.assertRaises(self.frappe.PermissionError):
					self.reseller_api.list_commissions()

		# Reseller Admin cannot invoke Platform Operator write endpoints.
		self._act_as(self.reseller_admin_user, self.reseller_a_site)
		with self.assertRaises(self.frappe.PermissionError):
			self.reseller_api.set_commission_rate("30.00", effective_from="2026-12-27")
		with self.assertRaises(self.frappe.PermissionError):
			self.reseller_api.record_paid_invoice(
				customer_tenant=CUSTOMER_A_SITE,
				invoice_number="INV-FORBIDDEN",
				net_amount="100.00",
			)
		with self.assertRaises(self.frappe.PermissionError):
			self.reseller_api.record_invoice_refund(invoice_number=invoice_a)

	def test_cc_p340_d_rate_increase_to_twenty_five_percent_leaves_old_commissions_at_twenty(self) -> None:
		"""CC-P340-D: changing rate to 25% keeps existing rows (and their refunds) at 20%."""
		old_invoice = f"INV-P340-D1-{uuid.uuid4().hex[:8].upper()}"
		new_invoice = f"INV-P340-D2-{uuid.uuid4().hex[:8].upper()}"

		self._act_as(self.operator_user, self.reseller_a_site)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=old_invoice,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)

		new_rate = self.reseller_api.set_commission_rate(
			commission_rate="25.00",
			effective_from="2026-12-27",
			decision_note="Commission raised to 25 percent.",
		)
		self.assertEqual(new_rate["commission_rate"], "25.00")
		self.assertEqual(new_rate["effective_from"], "2026-12-27")

		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=new_invoice,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-27",
		)

		self._act_as(self.reseller_admin_user, self.reseller_a_site)
		rows = self.reseller_api.list_commissions()
		by_invoice = {row["invoice_number"]: row for row in rows}
		self.assertEqual(by_invoice[old_invoice]["commission_rate"], "20.00")
		self.assertEqual(by_invoice[old_invoice]["commission_amount"], "200.00")
		self.assertEqual(by_invoice[new_invoice]["commission_rate"], "25.00")
		self.assertEqual(by_invoice[new_invoice]["commission_amount"], "250.00")

		# Refunding the old 20% invoice after the rate became 25% still claws back 200.00 at 20.00%.
		self._act_as(self.operator_user, self.reseller_a_site)
		old_refund = self.reseller_api.record_invoice_refund(
			invoice_number=old_invoice,
			refund_reference="REF-OLD-20",
			refunded_on="2026-12-28",
		)
		self.assertEqual(old_refund["commission_rate"], "20.00")
		self.assertEqual(old_refund["commission_amount"], "-200.00")

	def test_oop_service_requires_injected_collaborators_and_supports_partial_refunds(self) -> None:
		with self.assertRaises(TypeError):
			self.commissions.ResellerCommissionService(
				context=None,  # type: ignore[arg-type]
				link_store=self.commissions.InMemoryCustomerLinkStore(),
				rate_store=self.commissions.InMemoryCommissionRateStore(),
				entry_store=self.commissions.InMemoryCommissionEntryStore(),
			)

		link_store = self.commissions.InMemoryCustomerLinkStore({CUSTOMER_A_SITE: RESELLER_A_SITE})
		rate_store = self.commissions.InMemoryCommissionRateStore()
		entry_store = self.commissions.InMemoryCommissionEntryStore()
		operator_service = self.commissions.ResellerCommissionService(
			context=self.commissions.StaticResellerCallContext(
				user="operator@example.test",
				roles=("Platform Operator",),
				site=RESELLER_A_SITE,
			),
			link_store=link_store,
			rate_store=rate_store,
			entry_store=entry_store,
		)
		earned = operator_service.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number="INV-PARTIAL-1",
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)
		self.assertIsNotNone(earned)
		self.assertEqual(earned.commission_amount, Decimal("200.00"))

		partial = operator_service.record_invoice_refund(
			invoice_number="INV-PARTIAL-1",
			refund_reference="CRN-PART-1",
			refunded_on="2026-12-27",
			net_amount="400.00",
		)
		self.assertEqual(partial.commission_amount, Decimal("-80.00"))

		rest = operator_service.record_invoice_refund(
			invoice_number="INV-PARTIAL-1",
			refund_reference="CRN-PART-2",
			refunded_on="2026-12-28",
		)
		self.assertEqual(rest.commission_amount, Decimal("-120.00"))

		reseller_service = self.commissions.ResellerCommissionService(
			context=self.commissions.StaticResellerCallContext(
				user="reseller-a@example.test",
				roles=("Reseller Admin",),
				site=RESELLER_A_SITE,
			),
			link_store=link_store,
			rate_store=rate_store,
			entry_store=entry_store,
		)
		listed = reseller_service.list_commissions()
		self.assertEqual(len(listed), 3)
		self.assertEqual(
			sum((Decimal(listed_entry["commission_amount"]) for listed_entry in listed), Decimal("0.00")),
			Decimal("0.00"),
		)

	def test_wsgi_http_allowlist_and_tenant_isolation_when_bench_is_active(self) -> None:
		"""Exercise the real Frappe WSGI HTTP pipeline on the trial site when a bench is active."""
		if not self.live:
			return
		import json as json_mod

		from frappe.tests.test_api import make_request
		from frappe.utils import get_test_client
		from frappe.utils.password import update_password

		signin_phrase = "-".join(("Sahte", "Giris", "P340", "Bayi!"))
		self._act_as("Administrator", self.reseller_a_site)
		update_password(self.reseller_admin_user, signin_phrase)
		update_password(self.reseller_assistant_user, signin_phrase)

		invoice_http = f"INV-P340-HTTP-{uuid.uuid4().hex[:8].upper()}"
		self._act_as(self.operator_user, self.reseller_a_site)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_A_SITE,
			invoice_number=invoice_http,
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)
		self.reseller_api.record_paid_invoice(
			customer_tenant=CUSTOMER_B_SITE,
			invoice_number=f"{invoice_http}-OTHER",
			net_amount="1000.00",
			currency="TRY",
			paid_on="2026-12-26",
		)
		self.frappe.db.commit()

		def wsgi_call(client, method: str, path: str, body=None, query=None):
			headers = {"Accept": "application/json", "Host": self.reseller_a_site}
			req_kwargs: dict[str, object] = {"path": path, "method": method, "headers": headers}
			if body is not None:
				headers["Content-Type"] = "application/json"
				req_kwargs["data"] = json_mod.dumps(body)
			if query is not None:
				req_kwargs["query_string"] = query
			return make_request(client.open, args=(), kwargs=req_kwargs, site=self.reseller_a_site)

		api_prefix = "/api/method/platform_core.api.reseller."
		guest_client = get_test_client(use_cookies=True)
		guest_resp = wsgi_call(guest_client, "GET", api_prefix + "list_commissions")
		self.assertEqual(guest_resp.status_code, 403, guest_resp.data[:300])

		admin_client = get_test_client(use_cookies=True)
		login_resp = wsgi_call(
			admin_client,
			"POST",
			"/api/method/login",
			body={"usr": self.reseller_admin_user, "pwd": signin_phrase},
		)
		self.assertEqual(login_resp.status_code, 200, login_resp.data[:300])

		list_resp = wsgi_call(
			admin_client,
			"GET",
			api_prefix + "list_commissions",
			query={"reseller_tenant": self.reseller_b_site},
		)
		self.assertEqual(list_resp.status_code, 200, list_resp.data[:300])
		http_rows = list_resp.json["message"]
		self.assertEqual([row["invoice_number"] for row in http_rows], [invoice_http])
		self.assertEqual(http_rows[0]["commission_amount"], "200.00")
		self.assertNotIn(CUSTOMER_B_SITE.encode(), list_resp.data)

		bad_page_resp = wsgi_call(
			admin_client,
			"GET",
			api_prefix + "list_commissions",
			query={"page_length": "0"},
		)
		self.assertEqual(bad_page_resp.status_code, 400, bad_page_resp.data[:300])

		for op_endpoint, op_payload in (
			("set_commission_rate", {"commission_rate": "30.00"}),
			(
				"record_paid_invoice",
				{"customer_tenant": CUSTOMER_A_SITE, "invoice_number": "INV-X", "net_amount": "100.00"},
			),
			("record_invoice_refund", {"invoice_number": invoice_http}),
		):
			denied_op = wsgi_call(admin_client, "POST", api_prefix + op_endpoint, body=op_payload)
			self.assertEqual(denied_op.status_code, 403, denied_op.data[:300])

		assistant_client = get_test_client(use_cookies=True)
		assistant_login = wsgi_call(
			assistant_client,
			"POST",
			"/api/method/login",
			body={"usr": self.reseller_assistant_user, "pwd": signin_phrase},
		)
		self.assertEqual(assistant_login.status_code, 200, assistant_login.data[:300])
		assistant_resp = wsgi_call(assistant_client, "GET", api_prefix + "list_commissions")
		self.assertEqual(assistant_resp.status_code, 403, assistant_resp.data[:300])


if __name__ == "__main__":
	unittest.main()
