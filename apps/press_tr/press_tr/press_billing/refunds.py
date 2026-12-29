# SPDX-License-Identifier: AGPL-3.0
"""CC-P204 (G-20, G-19, SA-23): a billing operator refunds a paid invoice through iyzico.

- The operator sends an ``Idempotency-Key``. One "PTR Iyzico Refund" is kept per key. The record
  is committed before iyzico is called, so the same key never sends a second refund request.
- The invoice must be "Paid" or already partly "Refunded". Its iyzico payment is the
  "PTR Iyzico Payment Record" with this ``invoice`` and the status "SUCCESS".
- A refund may be full or partial. The sum of accepted and open refunds never passes the paid
  amount. Without an amount, the rest of the paid amount is refunded.
- iyzico's refund service takes the ``paymentTransactionId`` of the paid basket item. The service
  reads it first from iyzico's payment detail with the stored ``paymentId``.
- iyzico accepts: the refund turns "SUCCESS", the invoice turns "Refunded" and one submitted
  negative "Adjustment" Balance Transaction records the money that left the team. The operator
  and the reason go to the invoice comment. All of this is one transaction.
- iyzico declines: the refund turns "Failed" and the "Error Log" gets the iyzico error. The invoice
  and the balance stay as they are. A new try needs a new key.
- The answer is lost: the refund stays "Pending" and the "Error Log" gets an entry. The same key
  then answers 409. Nobody sends a second request, because iyzico may already have refunded.
"""

from decimal import Decimal

import frappe
from frappe import _

from press_tr import iyzico
from press_tr.press_billing.ops import (
	BALANCE_TRANSACTION_DOCTYPE,
	format_operator_comment,
	parse_positive_amount,
	require_reason,
	stored_money,
)

REFUND_DOCTYPE = "PTR Iyzico Refund"
INVOICE_DOCTYPE = "Invoice"
REFUNDABLE_STATUSES = ("Paid", "Refunded")
OPEN_REFUND_STATUSES = ("Pending", "SUCCESS")
DETAIL_PATH = "/payment/detail"
REFUND_PATH = "/payment/refund"
# iyzico asks for the IP address of the refund request. The request starts on the server.
SERVER_IP = "127.0.0.1"
ZERO = Decimal("0.00")


class InvoiceNotRefundableError(frappe.ValidationError):
	http_status_code = 422


class RefundExceedsPaidError(frappe.ValidationError):
	http_status_code = 422


class RefundDeclinedError(frappe.ValidationError):
	http_status_code = 422


class IdempotencyInProgressError(frappe.ValidationError):
	http_status_code = 409


def require_idempotency_key(raw_key) -> str:
	if not isinstance(raw_key, str) or not iyzico.IDEMPOTENCY_KEY.fullmatch(raw_key):
		raise iyzico.IdempotencyKeyMissingError(
			_("Something went wrong. Reload the page.", context="press_tr")
		)
	return raw_key


def require_invoice_name(raw_invoice) -> str:
	if not isinstance(raw_invoice, str) or not raw_invoice.strip():
		frappe.throw(_("Choose the invoice to refund.", context="press_tr"), frappe.ValidationError)
	return raw_invoice.strip()


class IyzicoRefundGateway:
	"""Asks iyzico for the paid basket item and sends one refund request (IYZWSv2)."""

	def __init__(self, sender=None):
		self._send = iyzico.send_iyzico if sender is None else sender

	def payment_transaction_id(self, conversation_id: str, payment_id: str) -> str:
		status_code, answer = self._send(
			DETAIL_PATH,
			{"locale": "en", "conversationId": conversation_id, "paymentId": payment_id},
		)
		if status_code != 200 or not isinstance(answer, dict) or answer.get("status") != "success":
			raise iyzico.IyzicoUnavailableError(
				_("Card payment is not available. Try again.", context="press_tr")
			)
		items = answer.get("itemTransactions")
		# press_tr sends one basket item per payment: the plan, the credit or the invoice.
		if (
			answer.get("paymentId") != payment_id
			or not isinstance(items, list)
			or len(items) != 1
			or not isinstance(items[0], dict)
			or not isinstance(items[0].get("paymentTransactionId"), str)
			or not items[0]["paymentTransactionId"]
		):
			raise iyzico.PaymentMismatchError(
				_("The payment answer does not match this payment.", context="press_tr")
			)
		return items[0]["paymentTransactionId"]

	def refund(self, conversation_id: str, transaction_id: str, amount: Decimal, currency: str):
		"""Return ``("accepted" | "declined" | "unclear", answer)``. A lost answer raises."""
		status_code, answer = self._send(
			REFUND_PATH,
			{
				"locale": "en",
				"conversationId": conversation_id,
				"paymentTransactionId": transaction_id,
				"price": f"{amount:.2f}",
				"currency": currency,
				"ip": SERVER_IP,
			},
		)
		if status_code == 200 and isinstance(answer, dict) and answer.get("status") == "failure":
			return "declined", answer
		if (
			status_code == 200
			and isinstance(answer, dict)
			and answer.get("status") == "success"
			and answer.get("conversationId") == conversation_id
			and stored_money(answer.get("price")) == amount
		):
			return "accepted", answer
		return "unclear", answer if isinstance(answer, dict) else {}


class FrappeRefundLedger:
	"""Persistence adapter for refunds, invoices, Balance Transactions and the "Error Log"."""

	def __init__(self, framework):
		self._framework = framework

	def find_refund(self, idempotency_key: str):
		return self._framework.db.get_value(
			REFUND_DOCTYPE,
			{"idempotency_key": idempotency_key},
			["name", "invoice", "amount", "currency", "status", "balance_transaction", "remaining_after"],
			as_dict=True,
		)

	def lock_invoice(self, invoice_name: str):
		return self._framework.get_doc(INVOICE_DOCTYPE, invoice_name, for_update=True)

	def paid_payment(self, invoice_name: str):
		return self._framework.db.get_value(
			iyzico.PAYMENT_DOCTYPE,
			{"invoice": invoice_name, "status": "SUCCESS"},
			["name", "team", "payment_id", "amount_paid", "currency"],
			as_dict=True,
		)

	def refunded_so_far(self, invoice_name: str) -> Decimal:
		# list-limit: one row per refund of one invoice. The paid amount bounds their number.
		rows = self._framework.get_all(
			REFUND_DOCTYPE, filters={"invoice": invoice_name}, fields=["amount", "status"]
		)
		return sum(
			(stored_money(row["amount"]) for row in rows if row["status"] in OPEN_REFUND_STATUSES),
			ZERO,
		)

	def insert_refund(self, values: dict):
		refund_doc = self._framework.get_doc({"doctype": REFUND_DOCTYPE, "status": "Pending", **values})
		try:
			refund_doc.insert()
		except self._framework.DuplicateEntryError:
			self._framework.db.rollback()
			return None
		# The refund is kept before iyzico is called. No transaction stays open over the call.
		self._framework.db.commit()
		return refund_doc

	def record_accepted(
		self, refund_doc, invoice_doc, answer: dict, operator_user: str, reason: str, remaining_after: Decimal
	):
		from press_tr.press_billing.credit_accounting import classify_balance_transaction_with_framework

		amount = stored_money(refund_doc.amount)
		transaction = self._framework.get_doc(
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": invoice_doc.team,
				"type": "Adjustment",
				"currency": refund_doc.currency,
				"amount": float(-amount),
				"description": f"iyzico refund {refund_doc.name} for invoice {invoice_doc.name}",
			}
		)
		classify_balance_transaction_with_framework(self._framework, transaction)
		transaction.insert()
		transaction.submit()
		self._framework.db.set_value(
			REFUND_DOCTYPE,
			refund_doc.name,
			{
				"status": "SUCCESS",
				"refund_payment_id": answer.get("paymentId"),
				"balance_transaction": transaction.name,
				"remaining_after": float(remaining_after),
			},
		)
		self._framework.db.set_value(INVOICE_DOCTYPE, invoice_doc.name, "status", "Refunded")
		invoice_doc.add_comment(
			"Comment",
			text=refund_comment(operator_user, reason, amount, refund_doc.currency),
			comment_email=operator_user,
		)
		self._framework.db.commit()
		return transaction.name

	def record_declined(self, refund_doc, invoice_name: str, answer: dict) -> None:
		message = f"{refund_doc.name}: {answer.get('errorCode')} {answer.get('errorMessage')}"
		self._framework.db.set_value(
			REFUND_DOCTYPE, refund_doc.name, {"status": "Failed", "error_message": message}
		)
		self.log(title="iyzico refund declined", message=message, invoice_name=invoice_name)

	def log(self, title: str, message: str, invoice_name: str) -> None:
		self._framework.log_error(
			title=title,
			message=message,
			reference_doctype=INVOICE_DOCTYPE,
			reference_name=invoice_name,
		)
		self._framework.db.commit()

	def rollback(self) -> None:
		self._framework.db.rollback()

	def mark_replayed(self) -> None:
		headers = getattr(getattr(self._framework, "local", None), "response_headers", None)
		if headers is not None:
			headers["Idempotent-Replayed"] = "true"


def refund_comment(operator_user: str, reason: str, amount: Decimal, currency: str) -> str:
	return f"{format_operator_comment(operator_user, reason)}\nRefund: {amount:.2f} {currency}"


class IyzicoRefundService:
	"""Domain service for operator refunds of iyzico invoices."""

	def __init__(self, ledger: FrappeRefundLedger, gateway: IyzicoRefundGateway):
		self._ledger = ledger
		self._gateway = gateway

	def refund_invoice(self, *, operator_user, invoice_document, amount, reason, idempotency_key) -> dict:
		key = require_idempotency_key(idempotency_key)
		normalized_reason = require_reason(reason)
		requested = None if amount in (None, "") else parse_positive_amount(amount)

		existing = self._ledger.find_refund(key)
		if existing is not None:
			return self._replay(existing, invoice_document.name, requested)

		payment = self._refundable_payment(invoice_document)
		# The detail query runs before the invoice lock. No transaction stays open over the call.
		transaction_id = self._gateway.payment_transaction_id(payment.name, payment.payment_id)
		invoice_doc = self._ledger.lock_invoice(invoice_document.name)
		payment = self._refundable_payment(invoice_doc)
		paid = stored_money(payment.amount_paid)
		remaining = paid - self._ledger.refunded_so_far(invoice_doc.name)
		refund_amount = remaining if requested is None else requested
		if refund_amount <= ZERO or refund_amount > remaining:
			raise RefundExceedsPaidError(
				_("The refund cannot be larger than the paid amount that is left.", context="press_tr")
			)
		refund_doc = self._ledger.insert_refund(
			{
				"idempotency_key": key,
				"team": invoice_doc.team,
				"invoice": invoice_doc.name,
				"payment_record": payment.name,
				"payment_transaction_id": transaction_id,
				"amount": float(refund_amount),
				"currency": payment.currency or iyzico.CURRENCY,
				"reason": normalized_reason,
			}
		)
		if refund_doc is None:
			concurrent = self._ledger.find_refund(key)
			if concurrent is None:
				raise IdempotencyInProgressError(_("Processing", context="press_tr"))
			return self._replay(concurrent, invoice_document.name, requested)

		try:
			outcome, answer = self._gateway.refund(
				refund_doc.name, transaction_id, refund_amount, refund_doc.currency
			)
		except iyzico.IyzicoUnavailableError:
			# iyzico may have refunded already. The refund stays "Pending" for the operator to check.
			self._ledger.log(
				title="iyzico refund answer was lost", message=refund_doc.name, invoice_name=invoice_doc.name
			)
			raise
		if outcome == "declined":
			self._ledger.record_declined(refund_doc, invoice_doc.name, answer)
			raise RefundDeclinedError(_("iyzico declined the refund.", context="press_tr"))
		if outcome == "unclear":
			self._ledger.log(
				title="iyzico refund answer is not clear",
				message=refund_doc.name,
				invoice_name=invoice_doc.name,
			)
			raise iyzico.IyzicoUnavailableError(
				_("Card payment is not available. Try again.", context="press_tr")
			)
		try:
			invoice_doc = self._ledger.lock_invoice(invoice_doc.name)
			balance_transaction = self._ledger.record_accepted(
				refund_doc, invoice_doc, answer, operator_user, normalized_reason, remaining - refund_amount
			)
		except Exception:
			# iyzico refunded, but the books could not be written. The refund stays "Pending".
			self._ledger.rollback()
			self._ledger.log(
				title="iyzico refund accepted but not recorded",
				message=refund_doc.name,
				invoice_name=invoice_doc.name,
			)
			raise
		return {
			"name": refund_doc.name,
			"invoice": invoice_doc.name,
			"amount": f"{refund_amount:.2f}",
			"currency": refund_doc.currency,
			"status": "SUCCESS",
			"balance_transaction": balance_transaction,
			"remaining": f"{remaining - refund_amount:.2f}",
		}

	def _refundable_payment(self, invoice_doc):
		if invoice_doc.get("status") not in REFUNDABLE_STATUSES or invoice_doc.get("docstatus") != 1:
			raise InvoiceNotRefundableError(_("Only a paid invoice can be refunded.", context="press_tr"))
		payment = self._ledger.paid_payment(invoice_doc.name)
		if payment is None or not payment.payment_id or payment.team != invoice_doc.team:
			raise InvoiceNotRefundableError(
				_("This invoice has no card payment to refund.", context="press_tr")
			)
		return payment

	def _replay(self, existing, invoice_name: str, requested) -> dict:
		stored_amount = stored_money(existing.amount)
		if existing.invoice != invoice_name or (requested is not None and requested != stored_amount):
			raise iyzico.IdempotencyKeyReusedError(
				_(
					"This action was sent with different details. Reload the page and try again.",
					context="press_tr",
				)
			)
		if existing.status == "Pending":
			raise IdempotencyInProgressError(_("Processing", context="press_tr"))
		if existing.status != "SUCCESS":
			raise RefundDeclinedError(_("iyzico declined the refund.", context="press_tr"))
		self._ledger.mark_replayed()
		return {
			"name": existing.name,
			"invoice": existing.invoice,
			"amount": f"{stored_amount:.2f}",
			"currency": existing.currency,
			"status": "SUCCESS",
			"balance_transaction": existing.balance_transaction,
			"remaining": f"{stored_money(existing.remaining_after):.2f}",
		}
