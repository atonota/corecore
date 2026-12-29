# SPDX-License-Identifier: MIT
"""CC-P295: sanctions and export control screening gate and fake provider for purchases.

Expected behaviour comes from task CC-P295:

- CC-P295-A: an organisation on the fake block list requests a purchase on an isolated "cc-p295"
  trial site. The purchase stops with HTTP 422 and returns `SANCTIONS_MATCH`.
- CC-P295-B: the screening provider does not answer. The purchase stops and returns
  `SCREENING_UNAVAILABLE`.
- CC-P295-C: an organisation that is not on the block list requests a purchase. The purchase
  completes as today.
- Every screening decision appends an audit record without personal data (no organisation or
  person name in the audit fields, error log or error payload).
"""

from __future__ import annotations

import ast
import datetime
import importlib
import importlib.util
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = (
	"frappe" in sys.modules and getattr(sys.modules["frappe"], "__file__", None) is not None
) or importlib.util.find_spec("frappe") is not None

PURCHASE_DOCTYPE = "ToDo"
PURCHASE_MARKER = "cc-p295 trial purchase"
BLOCKED_ORG = "Sanctioned Example Holdings Ltd"
CLEAR_ORG = "Clear Horizon Software Ltd"
SILENT_BUYER_NAME = " Jane Buyer Personal Co "
ISSUED_DATE = datetime.date(2026, 12, 26)

SAMPLE_LINES = [
	{"line_id": "L1", "description": "Core Plan", "net": "100.00", "tax_class": "standard"},
]
SAMPLE_TAX_RULES = {
	"TR": {
		"standard": {
			"status": "calculated",
			"rate": "20",
			"reason": "TAX_STANDARD_RATE",
		}
	}
}


def _purchase_uuid(seed: int) -> str:
	return str(uuid.UUID(int=seed, version=4))


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, assigned) -> None:
		self[key] = assigned


def _build_frappe_stand_in(site_name: str) -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when no bench is installed."""

	class ValidationError(Exception):
		http_status_code = 417

	class StandInPermissionError(PermissionError):
		http_status_code = 403

	def throw_error(message: str, exc=ValidationError) -> None:
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise ValidationError(message)

	inserted_purchases: list[dict] = []
	audit_rows: dict[str, dict] = {}
	logged_errors: list[dict[str, str]] = []

	class StandInDoc(dict):
		def insert(self):
			inserted_purchases.append(dict(self))
			return self

		def db_insert(self):
			row_copy = dict(self)
			if row_copy.get("doctype") == "Activity Log":
				audit_rows[str(row_copy["name"])] = row_copy
			else:
				inserted_purchases.append(row_copy)
			return self

		@property
		def doctype(self) -> str:
			return str(self["doctype"])

	def build_doc(*positional, **keywords) -> StandInDoc:
		if positional and isinstance(positional[0], dict):
			return StandInDoc(positional[0])
		return StandInDoc(keywords)

	database = types.SimpleNamespace(
		exists=lambda doctype, entry_id: doctype == "Activity Log" and entry_id in audit_rows,
		commit=lambda: None,
	)

	local_ctx = types.SimpleNamespace(
		site=site_name,
		lang="en-GB",
		response=_AttrDict(),
		session=_AttrDict(
			user="Administrator",
			data=_AttrDict(platform_site=site_name, platform_member="Administrator"),
		),
		flags=_AttrDict(in_migrate=False, in_install=False, in_patch=False),
	)

	class StandInFrappe(types.ModuleType):
		@property
		def response(self):
			return self.local.response

		@property
		def session(self):
			return self.local.session

		@property
		def flags(self):
			return self.local.flags

	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = lambda: datetime.datetime(2026, 12, 26, 15, 0, 0)

	frappe_mod = StandInFrappe("frappe")
	frappe_mod.__dict__.update(
		_=lambda text, context=None: text,
		ValidationError=ValidationError,
		PermissionError=StandInPermissionError,
		throw=throw_error,
		local=local_ctx,
		conf=_AttrDict(),
		db=database,
		get_doc=build_doc,
		get_hooks=lambda *_pos, **_kw: [],
		get_installed_apps=lambda: ["platform_core"],
		log_error=lambda **fields: logged_errors.append(
			{str(field_key): str(field_val) for field_key, field_val in fields.items()}
		),
		utils=frappe_utils,
		inserted_purchases=inserted_purchases,
		audit_rows=audit_rows,
		logged_errors=logged_errors,
	)
	return {"frappe": frappe_mod, "frappe.utils": frappe_utils}


def _load_product_modules(site_name: str = "cc-p295.example.test"):
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		import frappe as active_frappe

		return (
			active_frappe,
			importlib.import_module("platform_core.market_gate"),
			importlib.import_module("platform_core.sanctions_screening"),
			importlib.import_module("platform_core.tax_invoice"),
			importlib.import_module("platform_core.audit_history"),
		)

	stand_ins = _build_frappe_stand_in(site_name)
	with patch.dict(sys.modules, stand_ins):
		for module_name in (
			"platform_core.market_gate",
			"platform_core.audit_history",
			"platform_core.sanctions_screening",
			"platform_core.tax_invoice",
		):
			sys.modules.pop(module_name, None)
		market_gate_mod = importlib.import_module("platform_core.market_gate")
		sanctions_mod = importlib.import_module("platform_core.sanctions_screening")
		tax_invoice_mod = importlib.import_module("platform_core.tax_invoice")
		audit_mod = importlib.import_module("platform_core.audit_history")
	return stand_ins["frappe"], market_gate_mod, sanctions_mod, tax_invoice_mod, audit_mod


FRAPPE_RUNTIME, MARKET_GATE_MOD, SANCTIONS_MOD, TAX_INVOICE_MOD, AUDIT_MOD = _load_product_modules(
	"cc-p295.example.test"
)


class UnresponsiveProvider:
	"""Screening provider stand-in that fails to respond and embeds the input name in its error."""

	provider_name = "timeout-stub"

	def screen(self, screening_input):
		raise TimeoutError(f"Upstream timeout for {screening_input.organization_name}")


class CustomContractProvider:
	"""Independent implementation of SanctionsScreeningProvider used to verify constructor DI."""

	provider_name = "custom-contract"

	def __init__(self, denied_payment_country: str) -> None:
		self._denied_payment_country = denied_payment_country
		self.received_inputs = []

	def screen(self, screening_input):
		self.received_inputs.append(screening_input)
		return SANCTIONS_MOD.SanctionsScreeningOutcome(
			matched=screening_input.payment_country == self._denied_payment_country,
			provider_name=self.provider_name,
		)


class CCP295SanctionsScreeningTest(unittest.TestCase):
	def setUp(self) -> None:
		self.frappe = FRAPPE_RUNTIME
		self.market_gate = MARKET_GATE_MOD
		self.sanctions = SANCTIONS_MOD
		self.tax_invoice = TAX_INVOICE_MOD
		self.audit_history = AUDIT_MOD
		if REAL_FRAPPE:
			self.frappe.set_user("Administrator")
			self.frappe.db.delete(PURCHASE_DOCTYPE, {"description": PURCHASE_MARKER})
			self.frappe.db.delete("Activity Log", {"reference_doctype": PURCHASE_DOCTYPE})
			self.frappe.db.delete("Activity Log", {"reference_doctype": "PLT Tax Invoice"})
			self.frappe.local.response = self.frappe._dict()
		else:
			self.frappe.inserted_purchases.clear()
			self.frappe.audit_rows.clear()
			self.frappe.logged_errors.clear()
			self.frappe.conf.clear()
			self.frappe.local.response.clear()

	def _purchase_count(self) -> int:
		if REAL_FRAPPE:
			return int(self.frappe.db.count(PURCHASE_DOCTYPE, {"description": PURCHASE_MARKER}))
		return len(
			[
				row
				for row in self.frappe.inserted_purchases
				if row.get("doctype") == PURCHASE_DOCTYPE and row.get("description") == PURCHASE_MARKER
			]
		)

	def _audit_records(self) -> list[dict]:
		if REAL_FRAPPE:
			return list(
				self.frappe.get_all(
					"Activity Log",
					filters={"reference_doctype": ["in", [PURCHASE_DOCTYPE, "PLT Tax Invoice"]]},
					fields=["name", "subject", "status", "reference_doctype", "reference_name", "content"],
				)
			)
		return list(self.frappe.audit_rows.values())

	def _assert_no_personal_data_in_audit(self, forbidden_text: str) -> list[dict]:
		records = self._audit_records()
		self.assertGreaterEqual(len(records), 1)
		cleaned_forbidden = forbidden_text.strip()
		for record in records:
			serialized = json.dumps(record, ensure_ascii=False, default=str)
			self.assertNotIn(cleaned_forbidden, serialized)
			self.assertNotIn(cleaned_forbidden.casefold(), serialized.casefold())
		return records

	def test_cc_p295_a_listed_organisation_stops_purchase_with_422_and_sanctions_match(self) -> None:
		fake_provider = self.sanctions.FakeSanctionsScreeningProvider(blocked_organizations=[BLOCKED_ORG])
		audit_service = self.audit_history.AuditHistory(runtime=self.frappe)
		screening_gate = self.sanctions.SanctionsScreeningGate(
			fake_provider,
			audit_history=audit_service,
			runtime=self.frappe,
		)
		purchase_gate = self.sanctions.PurchaseGate(
			screening_gate=screening_gate,
			market_checker=self.market_gate.require_open_market,
			runtime=self.frappe,
		)

		with self.assertRaises(self.sanctions.SanctionsMatchError) as caught_record:
			purchase_gate.create_purchase(
				PURCHASE_DOCTYPE,
				{"description": PURCHASE_MARKER},
				market="TR",
				billing_country="TR",
				organization_name=BLOCKED_ORG,
				payment_country="DE",
			)

		self.assertEqual(caught_record.exception.http_status_code, 422)
		self.assertEqual(caught_record.exception.code, "SANCTIONS_MATCH")
		self.assertEqual(self.frappe.local.response.get("http_status_code"), 422)
		self.assertEqual(
			self.frappe.local.response.get("screening_error"),
			{
				"code": "SANCTIONS_MATCH",
				"billing_country": "TR",
				"payment_country": "DE",
			},
		)
		self.assertEqual(self._purchase_count(), 0)
		self.assertEqual(
			fake_provider.calls,
			[
				self.sanctions.SanctionsScreeningInput(
					billing_country="TR",
					organization_name=BLOCKED_ORG,
					payment_country="DE",
				)
			],
		)

		invoice_book = self.tax_invoice.InvoiceBook(self.tax_invoice.InMemoryInvoiceStore())
		with self.assertRaises(self.sanctions.SanctionsMatchError) as caught_invoice:
			self.tax_invoice.purchase(
				SAMPLE_LINES,
				billing_country="TR",
				currency="TRY",
				discount="0.00",
				rules=SAMPLE_TAX_RULES,
				idempotency_key=_purchase_uuid(0x295A),
				invoice_number="INV-CC-P295-A",
				issued_on=ISSUED_DATE,
				book=invoice_book,
				organization_name=BLOCKED_ORG,
				payment_country="DE",
				screening_gate=screening_gate,
			)

		self.assertEqual(caught_invoice.exception.http_status_code, 422)
		self.assertEqual(caught_invoice.exception.code, "SANCTIONS_MATCH")
		self.assertEqual(len(invoice_book), 0)

		audit_rows = self._assert_no_personal_data_in_audit(BLOCKED_ORG)
		self.assertEqual(len(audit_rows), 2)
		for row in audit_rows:
			self.assertEqual(row["status"], "Failed")
			payload = json.loads(row["content"])
			self.assertEqual(payload["code"], "SANCTIONS_MATCH")
			self.assertEqual(payload["billing_country"], "TR")
			self.assertEqual(payload["payment_country"], "DE")
			self.assertNotIn("organization_name", payload)

	def test_cc_p295_b_unresponsive_provider_stops_purchase_with_screening_unavailable(self) -> None:
		audit_service = self.audit_history.AuditHistory(runtime=self.frappe)
		screening_gate = self.sanctions.SanctionsScreeningGate(
			UnresponsiveProvider(),
			audit_history=audit_service,
			runtime=self.frappe,
		)
		purchase_gate = self.sanctions.PurchaseGate(
			screening_gate=screening_gate,
			market_checker=self.market_gate.require_open_market,
			runtime=self.frappe,
		)

		with self.assertRaises(self.sanctions.ScreeningUnavailableError) as caught_record:
			purchase_gate.create_purchase(
				PURCHASE_DOCTYPE,
				{"description": PURCHASE_MARKER},
				market="TR",
				billing_country="TR",
				organization_name=SILENT_BUYER_NAME,
				payment_country="TR",
			)

		self.assertEqual(caught_record.exception.http_status_code, 503)
		self.assertEqual(caught_record.exception.code, "SCREENING_UNAVAILABLE")
		self.assertEqual(self.frappe.local.response.get("http_status_code"), 503)
		self.assertEqual(
			self.frappe.local.response.get("screening_error"),
			{
				"code": "SCREENING_UNAVAILABLE",
				"billing_country": "TR",
				"payment_country": "TR",
			},
		)
		self.assertEqual(self._purchase_count(), 0)

		fake_unavailable = self.sanctions.FakeSanctionsScreeningProvider(unavailable=True)
		unavailable_gate = self.sanctions.SanctionsScreeningGate(
			fake_unavailable,
			audit_history=audit_service,
			runtime=self.frappe,
		)
		invoice_book = self.tax_invoice.InvoiceBook(self.tax_invoice.InMemoryInvoiceStore())
		with self.assertRaises(self.sanctions.ScreeningUnavailableError) as caught_invoice:
			self.tax_invoice.purchase(
				SAMPLE_LINES,
				billing_country="TR",
				currency="TRY",
				discount="0.00",
				rules=SAMPLE_TAX_RULES,
				idempotency_key=_purchase_uuid(0x295B),
				invoice_number="INV-CC-P295-B",
				issued_on=ISSUED_DATE,
				book=invoice_book,
				organization_name=SILENT_BUYER_NAME,
				payment_country="TR",
				screening_gate=unavailable_gate,
			)

		self.assertEqual(caught_invoice.exception.code, "SCREENING_UNAVAILABLE")
		self.assertEqual(len(invoice_book), 0)

		audit_rows = self._assert_no_personal_data_in_audit(SILENT_BUYER_NAME)
		self.assertEqual(len(audit_rows), 2)
		for row in audit_rows:
			self.assertEqual(row["status"], "Failed")
			payload = json.loads(row["content"])
			self.assertEqual(payload["code"], "SCREENING_UNAVAILABLE")
			self.assertNotIn("organization_name", payload)
		if not REAL_FRAPPE:
			for logged in self.frappe.logged_errors:
				self.assertNotIn(SILENT_BUYER_NAME.strip(), json.dumps(logged))

	def test_cc_p295_c_unlisted_organisation_completes_purchase_as_today(self) -> None:
		fake_provider = self.sanctions.FakeSanctionsScreeningProvider(blocked_organizations=[BLOCKED_ORG])
		audit_service = self.audit_history.AuditHistory(runtime=self.frappe)
		screening_gate = self.sanctions.SanctionsScreeningGate(
			fake_provider,
			audit_history=audit_service,
			runtime=self.frappe,
		)
		purchase_gate = self.sanctions.PurchaseGate(
			screening_gate=screening_gate,
			market_checker=self.market_gate.require_open_market,
			runtime=self.frappe,
		)

		created_doc = purchase_gate.create_purchase(
			PURCHASE_DOCTYPE,
			{"description": PURCHASE_MARKER},
			market="TR",
			billing_country="TR",
			organization_name=CLEAR_ORG,
			payment_country="GB",
		)

		self.assertEqual(created_doc.doctype, PURCHASE_DOCTYPE)
		self.assertEqual(self._purchase_count(), 1)
		self.assertNotIn("market_error", self.frappe.local.response)
		self.assertNotIn("screening_error", self.frappe.local.response)

		invoice_book = self.tax_invoice.InvoiceBook(self.tax_invoice.InMemoryInvoiceStore())
		purchase_receipt = self.tax_invoice.purchase(
			SAMPLE_LINES,
			billing_country="TR",
			currency="TRY",
			discount="0.00",
			rules=SAMPLE_TAX_RULES,
			idempotency_key=_purchase_uuid(0x295C),
			invoice_number="INV-CC-P295-C",
			issued_on=ISSUED_DATE,
			book=invoice_book,
			organization_name=CLEAR_ORG,
			payment_country="GB",
			screening_gate=screening_gate,
		)

		self.assertEqual(purchase_receipt["operation"], "purchase")
		self.assertEqual(purchase_receipt["totals"]["gross"]["value"], "120.00")
		self.assertEqual(len(invoice_book), 1)
		self.assertEqual(invoice_book.open("INV-CC-P295-C")["totals"]["gross"]["value"], "120.00")

		audit_rows = self._assert_no_personal_data_in_audit(CLEAR_ORG)
		self.assertEqual(len(audit_rows), 2)
		for row in audit_rows:
			self.assertEqual(row["status"], "Success")
			payload = json.loads(row["content"])
			self.assertEqual(payload["code"], "CLEAR")
			self.assertEqual(payload["billing_country"], "TR")
			self.assertEqual(payload["payment_country"], "GB")

	def test_closed_market_stops_before_screening_provider_runs(self) -> None:
		fake_provider = self.sanctions.FakeSanctionsScreeningProvider(blocked_organizations=[BLOCKED_ORG])
		screening_gate = self.sanctions.SanctionsScreeningGate(
			fake_provider,
			audit_history=self.audit_history.AuditHistory(runtime=self.frappe),
			runtime=self.frappe,
		)
		purchase_gate = self.sanctions.PurchaseGate(
			screening_gate=screening_gate,
			market_checker=self.market_gate.require_open_market,
			runtime=self.frappe,
		)

		with self.assertRaises(self.market_gate.MarketNotOpenError) as caught:
			purchase_gate.create_purchase(
				PURCHASE_DOCTYPE,
				{"description": PURCHASE_MARKER},
				market="DE",
				billing_country="DE",
				organization_name=CLEAR_ORG,
				payment_country="DE",
			)

		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(fake_provider.calls, [])
		self.assertEqual(self._purchase_count(), 0)

	def test_trial_site_settings_select_fake_provider_and_block_listed_organisation(self) -> None:
		trial_settings = {
			self.sanctions.SANCTIONS_PROVIDER_KEY: "fake",
			self.sanctions.FAKE_BLOCKED_ORGANIZATIONS_KEY: [BLOCKED_ORG],
		}
		with patch.dict(self.frappe.conf, trial_settings):
			gate_from_site = self.sanctions.SanctionsScreeningGate.from_settings(runtime=self.frappe)
			purchase_gate = self.sanctions.PurchaseGate(
				screening_gate=gate_from_site,
				market_checker=self.market_gate.require_open_market,
				runtime=self.frappe,
			)
			with self.assertRaises(self.sanctions.SanctionsMatchError) as refused:
				purchase_gate.create_purchase(
					PURCHASE_DOCTYPE,
					{"description": PURCHASE_MARKER},
					market="TR",
					billing_country="TR",
					organization_name=BLOCKED_ORG.lower(),
					payment_country="TR",
				)
			self.assertEqual(refused.exception.http_status_code, 422)
			self.assertEqual(refused.exception.code, "SANCTIONS_MATCH")
			self.assertEqual(self._purchase_count(), 0)

			self.frappe.local.response.clear()
			allowed_doc = purchase_gate.create_purchase(
				PURCHASE_DOCTYPE,
				{"description": PURCHASE_MARKER},
				market="TR",
				billing_country="TR",
				organization_name=CLEAR_ORG,
				payment_country="TR",
			)
			self.assertEqual(allowed_doc.doctype, PURCHASE_DOCTYPE)
			self.assertEqual(self._purchase_count(), 1)

	def test_custom_provider_and_create_in_open_market_work_through_injected_contract(self) -> None:
		custom_provider = CustomContractProvider(denied_payment_country="ZZ")
		self.assertIsInstance(custom_provider, self.sanctions.SanctionsScreeningProvider)
		screening_gate = self.sanctions.SanctionsScreeningGate(
			custom_provider,
			audit_history=self.audit_history.AuditHistory(runtime=self.frappe),
			runtime=self.frappe,
		)

		with self.assertRaises(self.sanctions.SanctionsMatchError) as refused:
			self.market_gate.create_in_open_market(
				PURCHASE_DOCTYPE,
				{"description": PURCHASE_MARKER},
				"TR",
				screening_gate=screening_gate,
				screening_input=self.sanctions.SanctionsScreeningInput(
					billing_country="TR",
					organization_name=CLEAR_ORG,
					payment_country="ZZ",
				),
			)

		self.assertEqual(refused.exception.code, "SANCTIONS_MATCH")
		self.assertEqual(self._purchase_count(), 0)

	def test_unconfigured_provider_stops_purchase_with_screening_unavailable(self) -> None:
		with patch.dict(self.frappe.conf, {self.sanctions.SANCTIONS_PROVIDER_KEY: ""}):
			gate_from_site = self.sanctions.SanctionsScreeningGate.from_settings(runtime=self.frappe)
			purchase_gate = self.sanctions.PurchaseGate(
				screening_gate=gate_from_site,
				market_checker=self.market_gate.require_open_market,
				runtime=self.frappe,
			)
			with self.assertRaises(self.sanctions.ScreeningUnavailableError) as refused:
				purchase_gate.create_purchase(
					PURCHASE_DOCTYPE,
					{"description": PURCHASE_MARKER},
					market="TR",
					billing_country="TR",
					organization_name=CLEAR_ORG,
					payment_country="TR",
				)
		self.assertEqual(refused.exception.http_status_code, 503)
		self.assertEqual(refused.exception.code, "SCREENING_UNAVAILABLE")
		self.assertEqual(self._purchase_count(), 0)
		self._assert_no_personal_data_in_audit(CLEAR_ORG)

	def test_headless_tax_invoice_purchase_records_pii_free_fallback_audit(self) -> None:
		fake_provider = self.sanctions.FakeSanctionsScreeningProvider(blocked_organizations=[BLOCKED_ORG])
		headless_runtime = types.SimpleNamespace(local=types.SimpleNamespace(response={}))
		headless_gate = self.sanctions.SanctionsScreeningGate(fake_provider, runtime=headless_runtime)
		invoice_book = self.tax_invoice.InvoiceBook(self.tax_invoice.InMemoryInvoiceStore())

		with self.assertRaises(self.sanctions.SanctionsMatchError) as refused:
			self.tax_invoice.purchase(
				SAMPLE_LINES,
				billing_country="TR",
				currency="TRY",
				discount="0.00",
				rules=SAMPLE_TAX_RULES,
				idempotency_key=_purchase_uuid(0x295D),
				invoice_number="INV-CC-P295-D",
				issued_on=ISSUED_DATE,
				book=invoice_book,
				organization_name=BLOCKED_ORG,
				payment_country="TR",
				screening_gate=headless_gate,
			)

		self.assertEqual(refused.exception.code, "SANCTIONS_MATCH")
		self.assertEqual(len(invoice_book), 0)
		fallback_rows = headless_gate.fallback_audit_records()
		self.assertEqual(len(fallback_rows), 1)
		self.assertNotIn(BLOCKED_ORG, json.dumps(fallback_rows, default=str))

	def test_market_gate_keeps_no_platform_layer_imports_or_market_codes(self) -> None:
		source_tree = ast.parse(Path(self.market_gate.__file__).read_text(encoding="utf-8"))
		for syntax_node in ast.walk(source_tree):
			if isinstance(syntax_node, ast.ImportFrom):
				self.assertFalse((syntax_node.module or "").startswith("platform_core"))
			elif isinstance(syntax_node, ast.Import):
				for imported_alias in syntax_node.names:
					self.assertFalse(imported_alias.name.startswith("platform_core"))
			elif (
				isinstance(syntax_node, ast.Constant)
				and isinstance(syntax_node.value, str)
				and syntax_node.value.isupper()
			):
				self.assertNotEqual(len(syntax_node.value), 2)


if __name__ == "__main__":
	unittest.main()
