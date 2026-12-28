# SPDX-License-Identifier: AGPL-3.0
import re
from uuid import uuid4

RECORD_TRANSFER_ROUTE = "/api/method/press_tr.api.ops.record_bank_transfer?team=company-a"
ALLOCATE_CREDIT_ROUTE = "/api/method/press_tr.api.ops.allocate_credit?team=company-a"
# CC-P203: operator account actions. Each route is denied before any record is read.
EXTEND_PAYMENT_DUE_ROUTE = (
	"/api/method/press_tr.api.ops.extend_payment_due?invoice=inv-a&due_date=2099-01-01&reason=r"
)
SUSPEND_TEAM_ROUTE = "/api/method/press_tr.api.ops.suspend_team?team=company-a&reason=r"
UNSUSPEND_TEAM_ROUTE = "/api/method/press_tr.api.ops.unsuspend_team?team=company-a&reason=r"
MARK_AS_UNCOLLECTIBLE_ROUTE = "/api/method/press_tr.api.ops.mark_as_uncollectible?invoice=inv-a&reason=r"
REFUND_INVOICE_ROUTE = "/api/method/press_tr.api.ops.refund_invoice?invoice=INV-company-a"
# CC-P328: closing a short-paid invoice with a withholding certificate is denied before any read.
SETTLE_WITHHOLDING_ROUTE = (
	"/api/method/press_tr.api.ops.settle_withholding?bank_transfer=bt-a&bank_description=INV-a"
	"&certificate_number=c-1&certificate_amount=1&certificate_file=/private/files/c.pdf&reason=r"
)


SUPPORT_REQUEST_ROUTE = (
	"/api/method/press_tr.api.ops.create_support_access_on_behalf?site=foreign.example.test&reason=backup"
)
REFUND_CREDIT_ROUTE = "/api/method/press_tr.api.ops.refund_credit?team=company-a&amount=10.00&reason=r"
EXPORT_CREDIT_ACCOUNTING_ROUTE = "/api/method/press_tr.api.ops.export_credit_accounting?team=company-a"
# CW-P37, CW-P38, CW-P39: the operator reads are denied before any record is read.
SEARCH_CUSTOMERS_ROUTE = "/api/method/press_tr.api.ops.search_customers?query=company"
CUSTOMER_OVERVIEW_ROUTE = "/api/method/press_tr.api.ops.customer_overview?team=company-a"
CUSTOMER_BILLING_ROUTE = "/api/method/press_tr.api.ops.customer_billing?team=company-a"
LIST_PENDING_TRANSFERS_ROUTE = "/api/method/press_tr.api.ops.list_pending_transfers"


class OpsAccessTests:
	def test_create_support_access_on_behalf_guest_denied(self):
		self.assertEqual(self.exchange("POST", SUPPORT_REQUEST_ROUTE)[0], 403)

	def test_create_support_access_on_behalf_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", SUPPORT_REQUEST_ROUTE, headers)[0], 403)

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

	def test_extend_payment_due_guest_denied(self):
		self.assertEqual(self.exchange("POST", EXTEND_PAYMENT_DUE_ROUTE)[0], 403)

	def test_extend_payment_due_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", EXTEND_PAYMENT_DUE_ROUTE, headers)[0], 403)

	def test_suspend_team_guest_denied(self):
		self.assertEqual(self.exchange("POST", SUSPEND_TEAM_ROUTE)[0], 403)

	def test_suspend_team_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", SUSPEND_TEAM_ROUTE, headers)[0], 403)

	def test_unsuspend_team_guest_denied(self):
		self.assertEqual(self.exchange("POST", UNSUSPEND_TEAM_ROUTE)[0], 403)

	def test_unsuspend_team_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", UNSUSPEND_TEAM_ROUTE, headers)[0], 403)

	def test_mark_as_uncollectible_guest_denied(self):
		self.assertEqual(self.exchange("POST", MARK_AS_UNCOLLECTIBLE_ROUTE)[0], 403)

	def test_mark_as_uncollectible_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", MARK_AS_UNCOLLECTIBLE_ROUTE, headers)[0], 403)

	def test_refund_invoice_guest_denied(self):
		self.assertEqual(self.exchange("POST", REFUND_INVOICE_ROUTE)[0], 403)

	def test_refund_invoice_foreign_data_denied(self):
		headers = {**self._customer_csrf_headers_for_ops(), "Idempotency-Key": str(uuid4())}
		self.assertEqual(self.exchange("POST", REFUND_INVOICE_ROUTE, headers)[0], 403)

	def test_settle_withholding_guest_denied(self):
		self.assertEqual(self.exchange("POST", SETTLE_WITHHOLDING_ROUTE)[0], 403)

	def test_settle_withholding_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", SETTLE_WITHHOLDING_ROUTE, headers)[0], 403)

	def test_refund_credit_guest_denied(self):
		self.assertEqual(self.exchange("POST", REFUND_CREDIT_ROUTE)[0], 403)

	def test_refund_credit_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", REFUND_CREDIT_ROUTE, headers)[0], 403)

	def test_export_credit_accounting_guest_denied(self):
		self.assertEqual(self.exchange("POST", EXPORT_CREDIT_ACCOUNTING_ROUTE)[0], 403)

	def test_export_credit_accounting_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", EXPORT_CREDIT_ACCOUNTING_ROUTE, headers)[0], 403)

	def test_search_customers_guest_denied(self):
		self.assertEqual(self.exchange("POST", SEARCH_CUSTOMERS_ROUTE)[0], 403)

	def test_search_customers_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", SEARCH_CUSTOMERS_ROUTE, headers)[0], 403)

	def test_customer_overview_guest_denied(self):
		self.assertEqual(self.exchange("POST", CUSTOMER_OVERVIEW_ROUTE)[0], 403)

	def test_customer_overview_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", CUSTOMER_OVERVIEW_ROUTE, headers)[0], 403)

	def test_customer_billing_guest_denied(self):
		self.assertEqual(self.exchange("POST", CUSTOMER_BILLING_ROUTE)[0], 403)

	def test_customer_billing_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", CUSTOMER_BILLING_ROUTE, headers)[0], 403)

	def test_list_pending_transfers_guest_denied(self):
		self.assertEqual(self.exchange("POST", LIST_PENDING_TRANSFERS_ROUTE)[0], 403)

	def test_list_pending_transfers_foreign_data_denied(self):
		headers = self._customer_csrf_headers_for_ops()
		self.assertEqual(self.exchange("POST", LIST_PENDING_TRANSFERS_ROUTE, headers)[0], 403)
