# SPDX-License-Identifier: AGPL-3.0
import re
from uuid import uuid4

RECORD_TRANSFER_ROUTE = "/api/method/press_tr.api.ops.record_bank_transfer?team=company-a"
ALLOCATE_CREDIT_ROUTE = "/api/method/press_tr.api.ops.allocate_credit?team=company-a"
REFUND_INVOICE_ROUTE = "/api/method/press_tr.api.ops.refund_invoice?invoice=INV-company-a"


class OpsAccessTests:
	def _customer_csrf_headers_for_ops(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		return {**session, "X-Frappe-CSRF-Token": csrf}

	def test_record_bank_transfer_guest_denied(self):
		self.assertEqual(self.exchange("POST", RECORD_TRANSFER_ROUTE)[0], 403)

	def test_record_bank_transfer_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", RECORD_TRANSFER_ROUTE, headers)[0], 403)

	def test_allocate_credit_guest_denied(self):
		self.assertEqual(self.exchange("POST", ALLOCATE_CREDIT_ROUTE)[0], 403)

	def test_allocate_credit_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", ALLOCATE_CREDIT_ROUTE, headers)[0], 403)

	def test_refund_invoice_guest_denied(self):
		self.assertEqual(self.exchange("POST", REFUND_INVOICE_ROUTE)[0], 403)

	def test_refund_invoice_foreign_data_denied(self):
		headers = {**self._customer_csrf_headers_for_ops(), "Idempotency-Key": str(uuid4())}
		self.assertEqual(self.exchange("POST", REFUND_INVOICE_ROUTE, headers)[0], 403)
