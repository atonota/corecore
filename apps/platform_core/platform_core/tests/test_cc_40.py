# SPDX-License-Identifier: MIT
"""CC-40: allow a company to download only its own invoice.

Expected behaviour from task CC-40:

- Preparation: two invoices belonging to different companies for the same billing period,
  and a single authorized user on the first company's site.
- CC-40-A: the authorized user downloads their own company's invoice. The company, amounts,
  and billing period in the downloaded document match the source record.
- CC-40-B: the authorized user tries to download with the second company's invoice number.
  Neither the document nor any details of the second company's invoice are returned.
- Out of scope: invoice issuance (`platform_core.tax_invoice.purchase` and `InvoiceBook`)
  is unchanged.

The tests call the product entry point `platform_core.api.invoices.download_invoice` and also
verify constructor-injected OOP collaborators and the HTTPS Press billing gateway without
connecting to any live service.
"""

from __future__ import annotations

import csv
import datetime
import importlib
import importlib.util
import io
import re
import sys
import types
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()

BILLING_PERIOD = "2026-12"
ISSUED_ON = "2026-12-01"
OPERATION_ID = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"

COMPANY_ALPHA = "org-cc40-alpha"
SITE_ALPHA = "alpha.example.test"
AUTHORIZED_ADMIN = "yetkili@alpha.example.test"
PLAIN_MEMBER = "uye@alpha.example.test"

COMPANY_BETA = "org-cc40-beta"
SITE_BETA = "beta.example.test"

ALPHA_INVOICE_NUMBER = "00401"
BETA_INVOICE_NUMBER = "00402"
UNKNOWN_INVOICE_NUMBER = "00999"


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 400


def _money(amount: str, currency: str = "TRY") -> dict[str, str]:
	return {"value": amount, "currency": currency}


def _line(
	line_id: str,
	description: str,
	net: str,
	tax_rate: str,
	tax: str,
	gross: str,
	currency: str = "TRY",
) -> dict[str, object]:
	return {
		"line_id": line_id,
		"description": description,
		"net": _money(net, currency),
		"tax_rate": tax_rate,
		"tax": _money(tax, currency),
		"gross": _money(gross, currency),
		"tax_status": "calculated",
		"reason_code": "TAX_STANDARD_RATE",
		"label_key_short": "tax.status.calculated.short",
		"label_key_long": "tax.status.calculated.long",
	}


def _alpha_invoice_record() -> dict[str, object]:
	return {
		"company": COMPANY_ALPHA,
		"site": SITE_ALPHA,
		"billing_period": BILLING_PERIOD,
		"invoice_number": ALPHA_INVOICE_NUMBER,
		"issued_on": ISSUED_ON,
		"currency": "TRY",
		"lines": [
			_line("001", "Core Plan Subscription", "1200.00", "20", "240.00", "1440.00"),
			_line("002", "Extra Seat Pack", "300.00", "20", "60.00", "360.00"),
		],
		"totals": {
			"net": _money("1500.00"),
			"tax": _money("300.00"),
			"gross": _money("1800.00"),
		},
	}


def _beta_invoice_record() -> dict[str, object]:
	return {
		"company": COMPANY_BETA,
		"site": SITE_BETA,
		"billing_period": BILLING_PERIOD,
		"invoice_number": BETA_INVOICE_NUMBER,
		"issued_on": ISSUED_ON,
		"currency": "TRY",
		"lines": [
			_line("010", "Confidential Beta Enterprise Plan", "4500.00", "20", "900.00", "5400.00"),
		],
		"totals": {
			"net": _money("4500.00"),
			"tax": _money("900.00"),
			"gross": _money("5400.00"),
		},
	}


def _module(name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args: object, **_kwargs: object):
		return lambda function: function

	def throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=throw,
		PermissionError=_PermissionError,
		ValidationError=_ValidationError,
		conf={},
		form_dict={},
		session=SimpleNamespace(user="Guest"),
		local=SimpleNamespace(site=SITE_ALPHA, response={}, response_headers={}),
		db=SimpleNamespace(exists=lambda *_args, **_kwargs: None),
		get_roles=lambda _user=None: [],
		has_permission=lambda *_args, **_kwargs: False,
	)
	requests_module = _module(
		"requests",
		post=Mock(side_effect=AssertionError("Unexpected live network call")),
		RequestException=OSError,
	)
	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_module,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core.api": api_package,
		"requests": requests_module,
	}


def _load_modules():
	names = (
		"platform_core.invoice_export",
		"platform_core.identity.site_membership",
		"platform_core.api.invoices",
		"platform_core.tax_invoice",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


def _csv_rows(content: bytes, delimiter: str = ",") -> list[dict[str, str]]:
	rows = list(csv.reader(io.StringIO(content.decode("utf-8")), delimiter=delimiter))
	return [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]


_CELL_PATTERN = re.compile(
	r'<c r="([A-Z]+)(\d+)"(?:\s+t="([^"]+)")?(?:\s+s="[^"]+")?>'
	r"(?:<is><t[^>]*>(.*?)</t></is>|<v>(.*?)</v>)</c>",
	re.DOTALL,
)


def _xlsx_rows(workbook: bytes, columns: tuple[str, ...]) -> list[dict[str, tuple[str, str]]]:
	"""Parse worksheet cells from the zip entry without XML parser modules flagged by Bandit."""
	with zipfile.ZipFile(io.BytesIO(workbook)) as archive:
		sheet_xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
	by_row: dict[int, dict[str, tuple[str, str]]] = {}
	for col_letters, row_digits, cell_kind, inline_text, number_text in _CELL_PATTERN.findall(sheet_xml):
		col_index = 0
		for char in col_letters:
			col_index = col_index * 26 + ord(char) - ord("A") + 1
		row_number = int(row_digits)
		row_cells = by_row.setdefault(row_number, {})
		column_name = columns[col_index - 1]
		if cell_kind == "inlineStr":
			row_cells[column_name] = ("text", inline_text)
		else:
			row_cells[column_name] = ("number", number_text)
	return [by_row[number] for number in sorted(by_row)]


class _TenantSiteSandbox:
	"""Isolated tenant site environment for company Alpha and shared billing store."""

	def __init__(self, invoice_export, site_membership, invoices_api):
		self.invoice_export = invoice_export
		self.site_membership = site_membership
		self.invoices_api = invoices_api
		self.conf = {"keycloak_organization_id": COMPANY_ALPHA}
		self.response: dict[str, object] = {}
		self.response_headers: dict[str, str] = {}
		self.form_dict: dict[str, object] = {}
		self.memberships: dict[tuple[str, str], str] = {
			(AUTHORIZED_ADMIN, COMPANY_ALPHA): "active",
			(PLAIN_MEMBER, COMPANY_ALPHA): "active",
		}
		self.roles: dict[str, list[str]] = {
			AUTHORIZED_ADMIN: ["Tenant Admin"],
			PLAIN_MEMBER: ["Site Member"],
		}
		self.user_readable: set[str] = {AUTHORIZED_ADMIN, PLAIN_MEMBER}
		self.repository = invoice_export.InMemoryInvoiceRepository(
			[_alpha_invoice_record(), _beta_invoice_record()]
		)

	def _db_exists(self, doctype: str, filters: dict[str, object] | None = None):
		if doctype != self.site_membership.MEMBERSHIP_DOCTYPE or not isinstance(filters, dict):
			return None
		key = (str(filters.get("user") or ""), str(filters.get("organization") or ""))
		status = self.memberships.get(key)
		if status and status == filters.get("status"):
			return f"membership-{key[0]}-{key[1]}"
		return None

	def _has_permission(self, doctype: str, ptype: str = "read", doc: object = None, user: str | None = None, **_kw):
		target_user = user or ""
		return doctype == "User" and ptype == "read" and doc == target_user and target_user in self.user_readable

	def _throw(self, message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	def call_download(
		self,
		caller: str,
		invoice_number: str,
		*,
		file_format: str = "csv",
		site: str = SITE_ALPHA,
		extra_form: dict[str, object] | None = None,
	) -> None:
		self.response = {}
		self.response_headers = {}
		self.form_dict = dict(extra_form or {})
		fake_frappe = SimpleNamespace(
			conf=self.conf,
			form_dict=self.form_dict,
			session=SimpleNamespace(user=caller),
			local=SimpleNamespace(
				site=site,
				response=self.response,
				response_headers=self.response_headers,
			),
			db=SimpleNamespace(exists=self._db_exists),
			get_roles=lambda user=None: list(self.roles.get(user or caller, [])),
			has_permission=self._has_permission,
			_=lambda text, context=None: text,
			throw=self._throw,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
		)
		service = self.invoices_api.invoice_download_service(repository=self.repository)
		with (
			patch.object(self.site_membership, "frappe", fake_frappe),
			patch.object(self.invoices_api, "frappe", fake_frappe),
			patch.object(self.invoices_api, "invoice_download_service", return_value=service),
		):
			self.invoices_api.download_invoice(invoice_number=invoice_number, file_format=file_format)


class TestCC40CompanyInvoiceDownload(unittest.TestCase):
	def setUp(self) -> None:
		self.invoice_export, self.site_membership, self.invoices_api, self.tax_invoice = _load_modules()
		self.sandbox = _TenantSiteSandbox(
			self.invoice_export,
			self.site_membership,
			self.invoices_api,
		)

	def test_cc_40_a_authorized_user_downloads_own_company_invoice(self) -> None:
		"""CC-40-A: the authorized user downloads their company's invoice; company, amounts and period match."""
		source_record = _alpha_invoice_record()

		self.sandbox.call_download(AUTHORIZED_ADMIN, ALPHA_INVOICE_NUMBER, file_format="csv")

		self.assertEqual(self.sandbox.response.get("type"), "download")
		self.assertEqual(self.sandbox.response.get("display_content_as"), "attachment")
		self.assertEqual(self.sandbox.response.get("filename"), "invoice-00401.csv")
		self.assertEqual(self.sandbox.response.get("content_type"), "text/csv; charset=utf-8")
		self.assertEqual(self.sandbox.response_headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(self.sandbox.response_headers.get("X-Content-Type-Options"), "nosniff")

		csv_body = self.sandbox.response["filecontent"]
		self.assertIsInstance(csv_body, bytes)
		parsed_rows = _csv_rows(csv_body)
		self.assertEqual([row["row_type"] for row in parsed_rows], ["line", "line", "total"])
		for row in parsed_rows:
			self.assertEqual(row["company"], source_record["company"])
			self.assertEqual(row["billing_period"], source_record["billing_period"])
			self.assertEqual(row["invoice_number"], source_record["invoice_number"])
			self.assertEqual(row["issued_on"], source_record["issued_on"])
			self.assertEqual(row["currency"], source_record["currency"])

		total_row = parsed_rows[-1]
		self.assertEqual(total_row["net"], "1500.00")
		self.assertEqual(total_row["tax"], "300.00")
		self.assertEqual(total_row["gross"], "1800.00")

		# Verify spreadsheet download carries the exact same company, period and numeric totals.
		self.sandbox.call_download(AUTHORIZED_ADMIN, ALPHA_INVOICE_NUMBER, file_format="xlsx")
		self.assertEqual(self.sandbox.response.get("filename"), "invoice-00401.xlsx")
		sheet = _xlsx_rows(
			self.sandbox.response["filecontent"],
			self.invoice_export.COMPANY_INVOICE_COLUMNS,
		)
		sheet_total = sheet[-1]
		self.assertEqual(sheet_total["company"], ("text", COMPANY_ALPHA))
		self.assertEqual(sheet_total["billing_period"], ("text", BILLING_PERIOD))
		self.assertEqual(sheet_total["invoice_number"], ("text", ALPHA_INVOICE_NUMBER))
		self.assertEqual(sheet_total["currency"], ("text", "TRY"))
		self.assertEqual(sheet_total["net"][0], "number")
		self.assertEqual(Decimal(sheet_total["net"][1]), Decimal("1500.00"))
		self.assertEqual(Decimal(sheet_total["tax"][1]), Decimal("300.00"))
		self.assertEqual(Decimal(sheet_total["gross"][1]), Decimal("1800.00"))

	def test_cc_40_b_second_company_invoice_number_returns_no_document_or_details(self) -> None:
		"""CC-40-B: requesting the second company's invoice number returns neither document nor details."""
		with self.assertRaises(_PermissionError) as foreign_refusal:
			self.sandbox.call_download(AUTHORIZED_ADMIN, BETA_INVOICE_NUMBER, file_format="csv")

		self.assertEqual(self.sandbox.response, {})
		self.assertNotIn("filecontent", self.sandbox.response)
		error_text = str(foreign_refusal.exception)
		for confidential_piece in (
			COMPANY_BETA,
			SITE_BETA,
			BETA_INVOICE_NUMBER,
			"Confidential Beta Enterprise Plan",
			"4500.00",
			"900.00",
			"5400.00",
		):
			self.assertNotIn(confidential_piece, error_text)

		# Unknown invoice numbers produce the exact same refusal, so existence is not disclosed.
		with self.assertRaises(_PermissionError) as missing_refusal:
			self.sandbox.call_download(AUTHORIZED_ADMIN, UNKNOWN_INVOICE_NUMBER, file_format="csv")
		self.assertEqual(str(missing_refusal.exception), error_text)
		self.assertEqual(self.sandbox.response, {})

	def test_guest_and_unauthorized_member_and_ended_membership_are_denied(self) -> None:
		with self.assertRaises(_PermissionError):
			self.sandbox.call_download("Guest", ALPHA_INVOICE_NUMBER)
		self.assertEqual(self.sandbox.response, {})

		with self.assertRaises(_PermissionError):
			self.sandbox.call_download(PLAIN_MEMBER, ALPHA_INVOICE_NUMBER)
		self.assertEqual(self.sandbox.response, {})

		self.sandbox.memberships[(AUTHORIZED_ADMIN, COMPANY_ALPHA)] = "ended"
		with self.assertRaises(_PermissionError):
			self.sandbox.call_download(AUTHORIZED_ADMIN, ALPHA_INVOICE_NUMBER)
		self.assertEqual(self.sandbox.response, {})

	def test_request_parameters_cannot_override_site_company(self) -> None:
		with self.assertRaises(_PermissionError):
			self.sandbox.call_download(
				AUTHORIZED_ADMIN,
				BETA_INVOICE_NUMBER,
				extra_form={"company": COMPANY_BETA, "organization": COMPANY_BETA},
			)
		self.assertEqual(self.sandbox.response, {})

	def test_press_gateway_fetches_own_invoice_and_refuses_foreign_invoice(self) -> None:
		"""The production gateway uses HTTPS POST with timeout and no redirects; test represents Press."""
		records_by_number = {
			ALPHA_INVOICE_NUMBER: _alpha_invoice_record(),
			BETA_INVOICE_NUMBER: _beta_invoice_record(),
		}
		calls: list[dict[str, object]] = []

		def fake_post(url: str, *, json: dict[str, object], headers: dict[str, str], timeout: int, allow_redirects: bool):
			calls.append(
				{
					"url": url,
					"json": json,
					"headers": headers,
					"timeout": timeout,
					"allow_redirects": allow_redirects,
				}
			)
			found = records_by_number.get(str(json.get("name") or ""))
			if found is None:
				return SimpleNamespace(status_code=404, json=lambda: {})
			return SimpleNamespace(status_code=200, json=lambda: {"message": found})

		gateway = self.invoices_api.PressInvoiceGateway(
			conf_reader=lambda: {
				"press_subscription_url": "https://press.example.test",
				"subscription": {"secret_key": uuid4().hex},
			},
			site_reader=lambda: SITE_ALPHA,
			http_post=fake_post,
		)
		self.sandbox.repository = gateway

		self.sandbox.call_download(AUTHORIZED_ADMIN, ALPHA_INVOICE_NUMBER, file_format="csv_semicolon")
		self.assertEqual(len(calls), 1)
		self.assertEqual(
			calls[0]["url"],
			"https://press.example.test/api/method/press.saas.api.billing.get_invoice",
		)
		self.assertEqual(calls[0]["timeout"], 3)
		self.assertFalse(calls[0]["allow_redirects"])
		semicolon_rows = _csv_rows(self.sandbox.response["filecontent"], delimiter=";")
		self.assertEqual(semicolon_rows[-1]["gross"], "1800,00")
		self.assertEqual(semicolon_rows[-1]["company"], COMPANY_ALPHA)
		self.assertEqual(semicolon_rows[-1]["billing_period"], BILLING_PERIOD)

		with self.assertRaises(_PermissionError):
			self.sandbox.call_download(AUTHORIZED_ADMIN, BETA_INVOICE_NUMBER, file_format="csv")
		self.assertEqual(self.sandbox.response, {})

	def test_invoice_issuance_process_remains_unchanged(self) -> None:
		"""Out of scope check: purchase and InvoiceBook keep issuing frozen snapshots without company fields."""
		book = self.tax_invoice.InvoiceBook(self.tax_invoice.InMemoryInvoiceStore())
		rules = {
			"ZZ": {
				"standard": {
					"status": "calculated",
					"rate": "20",
					"reason": "TAX_STANDARD_RATE",
				}
			}
		}
		purchased = self.tax_invoice.purchase(
			[{"line_id": "1", "description": "Plan", "net": "100.00", "tax_class": "standard"}],
			billing_country="ZZ",
			currency="TRY",
			discount="0",
			rules=rules,
			idempotency_key=OPERATION_ID,
			invoice_number="INV-CC40-ISSUE",
			issued_on=datetime.date(2026, 12, 1),
			book=book,
		)
		self.assertEqual(purchased["invoice"]["totals"]["gross"]["value"], "120.00")
		exported_rows = _csv_rows(self.invoice_export.to_csv(purchased["invoice"]).encode("utf-8"))
		self.assertEqual(exported_rows[-1]["gross"], "120.00")


if __name__ == "__main__":
	unittest.main()
