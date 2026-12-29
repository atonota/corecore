# SPDX-License-Identifier: AGPL-3.0
"""CC-P204: a billing operator refunds a paid invoice with an iyzico refund request.

Exercises ``press_tr.api.ops.refund_invoice`` from the endpoint. The in-memory site of CC-P202
gives operator registration, identity links and role permissions. This file adds the invoice, the
iyzico payment record, the refund record, ``commit`` and ``rollback`` and the "Error Log". A fake
iyzico server answers ``requests.post``. No real iyzico account is reached. Only synthetic sample
identifiers are used.
"""

import copy
import importlib
import json
import secrets
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from test_cc_p202 import (
	APP_ROOT,
	BALANCE_TRANSACTION_DOCTYPE,
	BILLING_OPERATOR,
	CUSTOMER_USER,
	PACKAGE_ROOT,
	SUPPORT_OPERATOR,
	FakePermissionError,
	FakePressBillingSite,
	FakeValidationError,
)

INVOICE_DOCTYPE = "Invoice"
PAYMENT_DOCTYPE = "PTR Iyzico Payment Record"
REFUND_DOCTYPE = "PTR Iyzico Refund"
ERROR_LOG_DOCTYPE = "Error Log"
BASE_URL = "https://sandbox-api.iyzipay.com"
DETAIL_PATH = "/payment/detail"
REFUND_PATH = "/payment/refund"
# Random fake keys, made for each run. They are not iyzico keys. The fake server checks no signature.
IYZICO_CONF = dict(
	iyzico_api_key=secrets.token_hex(8),
	iyzico_secret_key=secrets.token_hex(16),
	iyzico_base_url=BASE_URL,
)
FIRST_REQUEST_ID = "3f2b8c1e-6d4a-4f0b-9a7e-2c5d8e1f0a3b"
SECOND_REQUEST_ID = "7c9d2e4f-1a3b-4c5d-8e6f-0a1b2c3d4e5f"
THIRD_REQUEST_ID = "0d1e2f3a-4b5c-4d6e-9f0a-1b2c3d4e5f6a"


class FakeRequestException(Exception):
	pass


class FakeResponse:
	def __init__(self, payload, status_code=200):
		self.payload, self.status_code = payload, status_code

	def json(self):
		return self.payload


class FakeIyzicoRefunds:
	"""A fake iyzico API for payment detail and refund requests."""

	def __init__(self):
		self.calls: list[tuple[str, dict]] = []
		self.decline = False
		self.lose_refund_answer = False
		self.payments = {"pay-0001": [{"itemId": "INV-0001", "paymentTransactionId": "ptx-0001"}]}

	def post(self, url, **options):
		path = url.removeprefix(BASE_URL)
		body = json.loads(options["data"])
		self.calls.append((path, body))
		if path == DETAIL_PATH:
			return FakeResponse(
				{
					"status": "success",
					"conversationId": body["conversationId"],
					"paymentId": body["paymentId"],
					"itemTransactions": self.payments[body["paymentId"]],
				}
			)
		if path == REFUND_PATH:
			if self.lose_refund_answer:
				raise FakeRequestException("read timed out")
			if self.decline:
				return FakeResponse(
					{
						"status": "failure",
						"errorCode": "5092",
						"errorMessage": "Refund is not allowed for this transaction.",
						"conversationId": body["conversationId"],
					}
				)
			return FakeResponse(
				{
					"status": "success",
					"conversationId": body["conversationId"],
					"paymentId": "pay-0001",
					"paymentTransactionId": body["paymentTransactionId"],
					"price": body["price"],
					"currency": body["currency"],
				}
			)
		return FakeResponse({"status": "failure", "errorMessage": "unknown path"}, 404)

	def count(self, path):
		return sum(1 for called, _body in self.calls if called == path)


class AttributeDict(dict):
	"""``frappe.conf`` answers both ``conf.get(key)`` and ``conf.key``."""

	def __getattr__(self, key):
		return self.get(key)


class FakeRefundSite(FakePressBillingSite):
	"""The CC-P202 site with invoices, iyzico payments, refunds and transactions."""

	def __init__(self):
		super().__init__()
		self.conf = AttributeDict({**self.conf, **IYZICO_CONF})
		self.request_headers: dict[str, str] = {}
		self.records[INVOICE_DOCTYPE] = {
			"INV-0001": {
				"team": "team-alpha",
				"status": "Paid",
				"docstatus": 1,
				"currency": "TRY",
				"amount_paid": 1500.0,
				"total": 1500.0,
			},
			"INV-0002": {
				"team": "team-alpha",
				"status": "Unpaid",
				"docstatus": 1,
				"currency": "TRY",
				"amount_paid": 0,
				"total": 900.0,
			},
		}
		self.records[PAYMENT_DOCTYPE] = {
			"conv-0001": {
				"team": "team-alpha",
				"invoice": "INV-0001",
				"status": "SUCCESS",
				"payment_id": "pay-0001",
				"amount_paid": Decimal("1500.00"),
				"currency": "TRY",
			}
		}
		self.records[REFUND_DOCTYPE] = {}
		self.records[ERROR_LOG_DOCTYPE] = {}
		self.doctype_permissions[INVOICE_DOCTYPE] = {"Press Ops Billing": {"read", "write"}}
		self.doctype_permissions[REFUND_DOCTYPE] = {"Press Ops Billing": {"read", "create", "write"}}
		self.committed = copy.deepcopy(self.records)
		self.hide_first_refund_lookup = False

	def insert_document(self, document) -> None:
		payload = document.snapshot()
		if payload["doctype"] == REFUND_DOCTYPE:
			# The real DocType declares idempotency_key unique.
			for existing in self.records[REFUND_DOCTYPE].values():
				if existing["idempotency_key"] == payload["idempotency_key"]:
					raise self.duplicate_error(payload["idempotency_key"])
			if not payload.get("name"):
				self.counter += 1
				document.name = f"ptr-rf-{self.counter:04d}"
		super().insert_document(document)

	def duplicate_error(self, message):
		from test_cc_p202 import FakeDuplicateEntryError

		return FakeDuplicateEntryError(message)

	def db_get_value(self, doctype, filters, fieldname="name", as_dict=False, for_update=False):
		if doctype == REFUND_DOCTYPE and self.hide_first_refund_lookup:
			self.hide_first_refund_lookup = False
			return None
		return super().db_get_value(doctype, filters, fieldname, as_dict=as_dict, for_update=for_update)

	def get_all(self, doctype, filters=None, fields=None, pluck=None, **_kwargs):
		rows = []
		for row_name, row in self.records.get(doctype, {}).items():
			if self._matches(row_name, row, filters):
				merged = {"name": row_name, **row}
				rows.append(merged)
		if pluck:
			return [row[pluck] for row in rows]
		if fields:
			return [{field: row.get(field) for field in fields} for row in rows]
		return rows

	def commit(self):
		self.committed = copy.deepcopy(self.records)

	def rollback(self, save_point=None, **_kwargs):
		if save_point is None:
			self.records = copy.deepcopy(self.committed)

	def log_error(self, title=None, message=None, reference_doctype=None, reference_name=None, **_kwargs):
		self.counter += 1
		self.records[ERROR_LOG_DOCTYPE][f"err-{self.counter:04d}"] = {
			"method": title,
			"error": message,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
		}

	def build_frappe_module(self) -> ModuleType:
		framework = super().build_frappe_module()
		framework.get_all = self.get_all
		framework.log_error = self.log_error
		framework.get_request_header = lambda name, default=None: self.request_headers.get(name, default)
		framework.db.commit = self.commit
		framework.db.rollback = self.rollback
		framework.utils = SimpleNamespace(
			now_datetime=lambda: None,
			getdate=lambda day=None: day,
			add_months=lambda day, months: day,
			add_days=lambda day, days: day,
		)
		return framework


class OperatorRefundTests(unittest.TestCase):
	def load_modules(self, site: FakeRefundSite, iyzico_server: FakeIyzicoRefunds):
		framework = site.build_frappe_module()
		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(PACKAGE_ROOT / "api")]
		requests_module = ModuleType("requests")
		requests_module.post = iyzico_server.post
		requests_module.RequestException = FakeRequestException
		module_overrides = {
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"press_tr.api": api_package,
			"requests": requests_module,
		}
		# The package keeps its loaded submodules as attributes. A fresh package imports them again.
		cleared = (
			"press_tr",
			"press_tr.press_billing",
			"press_tr.press_identity",
			"press_tr.press_identity.operators",
			"press_tr.press_billing.ops",
			"press_tr.press_billing.refunds",
			"press_tr.iyzico",
			"press_tr.entitlement",
			"press_tr.plans",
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
		return importlib.import_module("press_tr.api.ops")

	def refund(self, site, ops_endpoint, key, **arguments):
		site.request_headers["Idempotency-Key"] = key
		site.response_headers.clear()
		return ops_endpoint.refund_invoice(**arguments)

	def balance_rows(self, site):
		return list(site.records[BALANCE_TRANSACTION_DOCTYPE].values())

	def test_cc_p204_a_operator_refunds_paid_invoice_through_iyzico(self):
		"""CC-P204-A: the fake iyzico gets one refund request and the invoice turns "Refunded"."""
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		ops_endpoint = self.load_modules(site, iyzico_server)

		reply = self.refund(
			site,
			ops_endpoint,
			FIRST_REQUEST_ID,
			invoice="INV-0001",
			reason="Customer cancelled within the trial",
		)

		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)
		_path, refund_body = next(call for call in iyzico_server.calls if call[0] == REFUND_PATH)
		self.assertEqual(refund_body["paymentTransactionId"], "ptx-0001")
		self.assertEqual(refund_body["price"], "1500.00")
		self.assertEqual(refund_body["currency"], "TRY")
		self.assertEqual(refund_body["conversationId"], reply["name"])
		self.assertEqual(site.committed[INVOICE_DOCTYPE]["INV-0001"]["status"], "Refunded")
		self.assertEqual(reply["invoice"], "INV-0001")
		self.assertEqual(reply["amount"], "1500.00")
		self.assertEqual(reply["status"], "SUCCESS")
		self.assertEqual(reply["remaining"], "0.00")

		transactions = self.balance_rows(site)
		self.assertEqual(len(transactions), 1)
		self.assertEqual(transactions[0]["team"], "team-alpha")
		self.assertEqual(transactions[0]["type"], "Adjustment")
		self.assertEqual(Decimal(str(transactions[0]["amount"])), Decimal("-1500.00"))
		self.assertEqual(transactions[0]["docstatus"], 1)
		self.assertEqual(reply["balance_transaction"], transactions[0]["name"])
		stored_refund = site.committed[REFUND_DOCTYPE][reply["name"]]
		self.assertEqual(stored_refund["status"], "SUCCESS")
		self.assertEqual(stored_refund["payment_transaction_id"], "ptx-0001")
		comments = site.comments_for(INVOICE_DOCTYPE, "INV-0001")
		self.assertEqual(len(comments), 1)
		self.assertIn(BILLING_OPERATOR, comments[0]["content"])
		self.assertIn("Customer cancelled within the trial", comments[0]["content"])

	def test_cc_p204_partial_refunds_cannot_exceed_the_paid_amount(self):
		"""Partial refunds are allowed until their sum reaches the paid amount."""
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		ops_endpoint = self.load_modules(site, iyzico_server)

		first = self.refund(
			site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", amount="400.00", reason="Unused days"
		)
		self.assertEqual(first["amount"], "400.00")
		self.assertEqual(first["remaining"], "1100.00")
		self.assertEqual(site.committed[INVOICE_DOCTYPE]["INV-0001"]["status"], "Refunded")

		with self.assertRaises(FakeValidationError) as raised:
			self.refund(
				site, ops_endpoint, SECOND_REQUEST_ID, invoice="INV-0001", amount="1100.01", reason="Too much"
			)
		self.assertEqual(type(raised.exception).__name__, "RefundExceedsPaidError")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)

		rest = self.refund(
			site, ops_endpoint, THIRD_REQUEST_ID, invoice="INV-0001", reason="Rest of the payment"
		)
		self.assertEqual(rest["amount"], "1100.00")
		self.assertEqual(rest["remaining"], "0.00")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 2)
		self.assertEqual(
			sorted(Decimal(str(row["amount"])) for row in self.balance_rows(site)),
			[Decimal("-1100.00"), Decimal("-400.00")],
		)

	def test_cc_p204_b_same_key_sends_one_refund_request(self):
		"""CC-P204-B: two refund requests with one key send one request to iyzico."""
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		ops_endpoint = self.load_modules(site, iyzico_server)

		first = self.refund(
			site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", amount="500.00", reason="Unused days"
		)
		second = self.refund(
			site,
			ops_endpoint,
			FIRST_REQUEST_ID,
			invoice="INV-0001",
			amount="500",
			reason="Retry after timeout",
		)

		self.assertEqual(second, first)
		self.assertEqual(site.response_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)
		self.assertEqual(len(site.records[REFUND_DOCTYPE]), 1)
		self.assertEqual(len(self.balance_rows(site)), 1)

		# A second tab inserts the same key between the lookup and the insert.
		site.hide_first_refund_lookup = True
		concurrent = self.refund(
			site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", amount="500.00", reason="Second tab"
		)
		self.assertEqual(concurrent, first)
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)

		with self.assertRaises(FakeValidationError) as raised:
			self.refund(
				site,
				ops_endpoint,
				FIRST_REQUEST_ID,
				invoice="INV-0001",
				amount="600.00",
				reason="Other amount",
			)
		self.assertEqual(type(raised.exception).__name__, "IdempotencyKeyReusedError")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)

	def test_cc_p204_c_declined_refund_changes_nothing_and_logs_error(self):
		"""CC-P204-C: iyzico declines. The invoice and the balance stay, the "Error Log" has the error."""
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		iyzico_server.decline = True
		ops_endpoint = self.load_modules(site, iyzico_server)

		with self.assertRaises(FakeValidationError) as raised:
			self.refund(site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", reason="Customer request")
		self.assertEqual(type(raised.exception).__name__, "RefundDeclinedError")

		self.assertEqual(site.committed[INVOICE_DOCTYPE]["INV-0001"]["status"], "Paid")
		self.assertEqual(self.balance_rows(site), [])
		self.assertEqual(site.committed[BALANCE_TRANSACTION_DOCTYPE], {})
		errors = list(site.committed[ERROR_LOG_DOCTYPE].values())
		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0]["reference_doctype"], INVOICE_DOCTYPE)
		self.assertEqual(errors[0]["reference_name"], "INV-0001")
		self.assertIn("5092", errors[0]["error"])
		refunds = list(site.committed[REFUND_DOCTYPE].values())
		self.assertEqual([row["status"] for row in refunds], ["Failed"])

		# The same key does not ask iyzico again. The operator uses a new key for a new try.
		with self.assertRaises(FakeValidationError):
			self.refund(site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", reason="Customer request")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)

	def test_cc_p204_lost_refund_answer_keeps_pending_and_sends_no_second_request(self):
		"""A lost iyzico answer keeps the refund "Pending". The same key gets 409 and sends nothing."""
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		iyzico_server.lose_refund_answer = True
		ops_endpoint = self.load_modules(site, iyzico_server)

		with self.assertRaises(FakeValidationError) as raised:
			self.refund(site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", reason="Customer request")
		self.assertEqual(type(raised.exception).__name__, "IyzicoUnavailableError")
		self.assertEqual([row["status"] for row in site.committed[REFUND_DOCTYPE].values()], ["Pending"])
		self.assertEqual(len(site.committed[ERROR_LOG_DOCTYPE]), 1)
		self.assertEqual(site.committed[INVOICE_DOCTYPE]["INV-0001"]["status"], "Paid")

		iyzico_server.lose_refund_answer = False
		with self.assertRaises(FakeValidationError) as raised:
			self.refund(site, ops_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", reason="Customer request")
		self.assertEqual(type(raised.exception).__name__, "IdempotencyInProgressError")
		self.assertEqual(iyzico_server.count(REFUND_PATH), 1)
		self.assertEqual(self.balance_rows(site), [])

	def test_cc_p204_rejects_unpaid_invoice_missing_key_and_non_operators(self):
		site = FakeRefundSite()
		iyzico_server = FakeIyzicoRefunds()
		ops_endpoint = self.load_modules(site, iyzico_server)

		with self.assertRaises(FakeValidationError) as raised:
			self.refund(site, ops_endpoint, SECOND_REQUEST_ID, invoice="INV-0002", reason="Not paid")
		self.assertEqual(type(raised.exception).__name__, "InvoiceNotRefundableError")
		with self.assertRaises(FakeValidationError) as raised:
			self.refund(site, ops_endpoint, "not-a-key", invoice="INV-0001", reason="Bad key")
		self.assertEqual(type(raised.exception).__name__, "IdempotencyKeyMissingError")
		with self.assertRaises(FakeValidationError):
			self.refund(site, ops_endpoint, THIRD_REQUEST_ID, invoice="INV-0001", reason="   ")

		for caller in (SUPPORT_OPERATOR, CUSTOMER_USER, "Administrator", "Guest"):
			other_site = FakeRefundSite()
			other_site.user = caller
			other_server = FakeIyzicoRefunds()
			other_endpoint = self.load_modules(other_site, other_server)
			with self.assertRaises(FakePermissionError):
				self.refund(
					other_site, other_endpoint, FIRST_REQUEST_ID, invoice="INV-0001", reason="Not allowed"
				)
			self.assertEqual(other_server.calls, [])
			self.assertEqual(other_site.records[INVOICE_DOCTYPE]["INV-0001"]["status"], "Paid")

		self.assertEqual(iyzico_server.calls, [])

	def test_cc_p204_refund_doctype_declares_unique_key_and_closed_ai_writes(self):
		doctype_path = PACKAGE_ROOT / "press_billing/doctype/ptr_iyzico_refund/ptr_iyzico_refund.json"
		definition = json.loads(doctype_path.read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in definition["fields"]}
		self.assertEqual(fields["idempotency_key"].get("unique"), 1)
		self.assertTrue(all(field.get("description") for field in definition["fields"]))
		payment_path = (
			PACKAGE_ROOT / "press_billing/doctype/ptr_iyzico_payment_record/ptr_iyzico_payment_record.json"
		)
		payment_fields = {
			field["fieldname"] for field in json.loads(payment_path.read_text(encoding="utf-8"))["fields"]
		}
		self.assertIn("invoice", payment_fields)
		hooks_text = (PACKAGE_ROOT / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"PTR Iyzico Refund"', hooks_text)


if __name__ == "__main__":
	unittest.main()
