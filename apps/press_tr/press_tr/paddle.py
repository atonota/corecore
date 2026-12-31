# SPDX-License-Identifier: AGPL-3.0
"""CC-P357: Paddle takes the payment in markets outside Turkey. Paddle is the merchant of record.

- ``PaddleProvider`` implements the CC-P290 ``PaymentProvider`` interface. It opens one "PTR Iyzico
  Payment Record" per team and ``Idempotency-Key`` with the provider name ``paddle``. The record is
  committed before Paddle is called. Then it asks Paddle for one transaction and returns the
  address of Paddle's own checkout page. The card goes to Paddle. The server never receives or
  stores card data.
- The price is the US dollar price of the "Site Plan" record. It is sent as a price without tax
  (``tax_mode`` "external"). Paddle is the merchant of record: Paddle works out the VAT, the GST
  and the US sales tax, adds it on top, pays it and writes the invoice. press_tr adds no tax of its
  own to a Paddle payment and writes no invoice for it.
- ``handle_notification`` checks the ``Paddle-Signature`` header before it reads or writes a
  record: HMAC-SHA256 with the notification secret over ``<ts>:<raw body>``. A wrong or old
  signature gets 401. A signed notification for another payment gets 422.
- A refund or a chargeback (``adjustment.*``) is logged and mailed to the operators once per
  ``event_id``. The plan right stays: an operator decides. A waiting payment is asked again and
  goes to "Review", because the transaction query also reads its adjustments.
- Paddle may send ``transaction.paid`` before it knows its fee. ``transaction.completed`` then
  fills the missing fee and net amount of the paid record.
- ``paddle_base_url`` has no default. Without it, or without a key, Paddle is not offered.
- After a valid notification the server asks Paddle for the transaction again and applies only
  that answer (``PaymentService.confirm``). The payment record is locked there, so a repeated
  notification opens no second period and sends no second email. The plan right opens with the
  CC-P174 rule (``PaymentService.open_right``).

Only the Paddle sandbox and live API addresses are allowed. Tests use a fake server.
"""

import hashlib
import hmac
import json
import re
import time
from decimal import Decimal, InvalidOperation

import frappe
import requests

from press_tr import exchange_rates, iyzico, terms
from press_tr.billing_address import BillingAddress
from press_tr.payment_providers import (
	FAILED,
	FINAL_STATES,
	PENDING,
	SUCCESS,
	PaymentProvider,
	PaymentRequest,
	PaymentService,
	PaymentState,
	key_reused,
)

PROVIDER = "paddle"
SANDBOX_BASE_URL = "https://sandbox-api.paddle.com"
ALLOWED_BASE_URLS = (SANDBOX_BASE_URL, "https://api.paddle.com")
TRANSACTIONS_PATH = "/transactions"
CURRENCY = "USD"
# US dollar amounts go to Paddle in cents.
MINOR_UNITS = Decimal(100)
SIGNATURE_HEADER = "Paddle-Signature"
# Paddle signs the time of sending. An older notification is refused, so a copy cannot be replayed later.
SIGNATURE_MAX_AGE_SECONDS = 300
# (connect, read) seconds.
TIMEOUT = (5, 15)
TRANSACTION_ID = re.compile(r"txn_[0-9a-z]{26}")
# Paddle's "paid" and "completed" both mean that the money was taken.
PAID_STATES = ("paid", "completed")
NOTICE_EVENTS = ("transaction.paid", "transaction.completed", "transaction.canceled")
ADJUSTMENT_EVENTS = ("adjustment.created", "adjustment.updated")
SIGNATURE_TIME = re.compile(r"[0-9]{1,12}")
SIGNATURE_HASH = re.compile(r"[0-9a-f]{64}")
# The tax category every Paddle account may use without approval.
TAX_CATEGORY = "standard"


class PaddleUnavailableError(frappe.ValidationError):
	http_status_code = 503


def unavailable(error=None):
	failure = PaddleUnavailableError(
		frappe._("Card payment is not available. Try again.", context="press_tr")
	)
	if error is not None:
		failure.__cause__ = error
	return failure


def settings():
	api_key = getattr(frappe.conf, "paddle_api_key", None)
	secret = getattr(frappe.conf, "paddle_webhook_secret", None)
	# No default: a live site without the address must not fall back to the sandbox.
	base_url = getattr(frappe.conf, "paddle_base_url", None)
	if not api_key or not secret or base_url not in ALLOWED_BASE_URLS:
		raise PaddleUnavailableError(frappe._("This payment method is not set up.", context="press_tr"))
	return api_key, secret, base_url


def call_paddle(path, body=None):
	"""Send one request to the Paddle API. Return the transaction in ``data``. Any failure is ``PaddleUnavailableError``."""
	api_key, _secret, base_url = settings()
	headers = {
		"Authorization": f"Bearer {api_key}",
		"Paddle-Version": "1",
		"Content-Type": "application/json",
		"Accept": "application/json",
	}
	try:
		if body is None:
			response = requests.get(base_url + path, headers=headers, timeout=TIMEOUT, allow_redirects=False)
		else:
			response = requests.post(
				base_url + path,
				data=json.dumps(body, separators=(",", ":")),
				headers=headers,
				timeout=TIMEOUT,
				allow_redirects=False,
			)
		answer = response.json()
	except (requests.RequestException, ValueError) as error:
		raise unavailable(error) from error
	if response.status_code not in (200, 201) or not isinstance(answer, dict):
		raise unavailable()
	transaction = answer.get("data")
	if not isinstance(transaction, dict):
		raise unavailable()
	return transaction


def cents(amount: Decimal) -> str:
	return str(int(iyzico.money(amount) * MINOR_UNITS))


def from_cents(cents_text) -> Decimal:
	if not isinstance(cents_text, str) or not cents_text.isdigit():
		raise mismatch()
	try:
		return iyzico.money(Decimal(cents_text) / MINOR_UNITS)
	except InvalidOperation as error:
		raise mismatch() from error


def mismatch():
	return iyzico.PaymentMismatchError(
		frappe._("The payment answer does not match this payment.", context="press_tr")
	)


def transaction_body(name, request: PaymentRequest) -> dict:
	"""One plan, one month, the price without tax. Paddle adds the tax of the buyer's country."""
	return {
		"items": [
			{
				"quantity": 1,
				"price": {
					"description": request.plan,
					"name": request.plan,
					"tax_mode": "external",
					"unit_price": {"amount": cents(request.amount), "currency_code": CURRENCY},
					"product": {"name": request.plan, "tax_category": TAX_CATEGORY},
				},
			}
		],
		"currency_code": CURRENCY,
		"collection_mode": "automatic",
		"custom_data": {"conversation_id": name, "team": request.team, "plan": request.plan},
	}


def checkout_address(transaction, name) -> tuple[str, str]:
	"""The transaction id and the address of Paddle's own checkout page."""
	transaction_id = transaction.get("id")
	checkout = transaction.get("checkout")
	address = checkout.get("url") if isinstance(checkout, dict) else None
	custom = transaction.get("custom_data")
	if (
		not isinstance(transaction_id, str)
		or not TRANSACTION_ID.fullmatch(transaction_id)
		or not isinstance(custom, dict)
		or custom.get("conversation_id") != name
		or not isinstance(address, str)
		or not address.startswith("https://")
	):
		raise mismatch()
	return transaction_id, address


class PaddleProvider(PaymentProvider):
	"""Paddle's own checkout page takes the card. Paddle is the merchant of record."""

	methods = frozenset({"card"})
	currency = CURRENCY

	def ready(self) -> bool:
		try:
			settings()
		except PaddleUnavailableError:
			return False
		return True

	def start_payment(self, request: PaymentRequest) -> dict:
		settings()
		# CC-P214: without the contract acceptance no record is written and Paddle is not called.
		accepted = self.accept_terms(request)
		BillingAddress(frappe.db).require_for_checkout(request.team)
		filters = {"team": request.team, "idempotency_key": request.idempotency_key}
		name = iyzico.find_payment(filters)
		inserted = name is None
		if inserted:
			name = self.insert_record(request, accepted)
		stored = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "amount")
		stored_plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "plan") or None
		if iyzico.money(stored) != iyzico.money(request.amount) or stored_plan != request.plan:
			raise key_reused()
		if not inserted:
			# A retry with the same key keeps the acceptance of this request too.
			terms.save(request.team, accepted)
			frappe.db.commit()
		if frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "token"):
			return iyzico.checkout_form(name)
		# No transaction yet, or its answer was lost. Only the claim holder asks Paddle.
		claim = iyzico.take_form_claim(name)
		try:
			transaction_id, address = checkout_address(
				call_paddle(TRANSACTIONS_PATH, transaction_body(name, request)), name
			)
		except Exception:
			iyzico.release_form_claim(name, claim)
			raise
		frappe.db.set_value(
			iyzico.PAYMENT_DOCTYPE,
			{"name": name, "form_claim": claim, "token": ["is", "not set"]},
			{"token": transaction_id, "payment_page_url": address},
		)
		frappe.db.commit()
		return iyzico.checkout_form(name)

	def insert_record(self, request: PaymentRequest, accepted: dict) -> str:
		try:
			terms.save(request.team, accepted)
			# ignore-permissions: the caller takes the team from the session and the amount from the plan.
			record = frappe.get_doc(
				{
					"doctype": iyzico.PAYMENT_DOCTYPE,
					"team": request.team,
					"idempotency_key": request.idempotency_key,
					"amount": iyzico.money(request.amount),
					"currency": CURRENCY,
					"plan": request.plan,
					"provider": self.name,
					"status": PENDING,
					"form_claim_until": iyzico.NO_CLAIM,
				}
			).insert(ignore_permissions=True)
			# The record and the acceptance are kept before Paddle is called. No transaction stays open over the call.
			frappe.db.commit()
			return record.name
		except frappe.DuplicateEntryError:
			# Another tab inserted the same key first. Use its record.
			# The rollback removed the acceptance too, so it is written again.
			frappe.db.rollback()
			terms.save(request.team, accepted)
			frappe.db.commit()
			return iyzico.find_payment({"team": request.team, "idempotency_key": request.idempotency_key})

	def payment_status(self, conversation_id: str) -> PaymentState:
		"""Ask Paddle for the transaction. Only Paddle's own answer decides."""
		transaction_id = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "token")
		if not transaction_id:
			return PaymentState(status=PENDING)
		transaction = call_paddle(f"{TRANSACTIONS_PATH}/{transaction_id}?include=adjustments")
		custom = transaction.get("custom_data")
		if (
			transaction.get("id") != transaction_id
			or not isinstance(custom, dict)
			or custom.get("conversation_id") != conversation_id
		):
			raise mismatch()
		status = transaction.get("status")
		if status == "canceled":
			return PaymentState(status=FAILED)
		if status not in PAID_STATES:
			return PaymentState(status=PENDING)
		details = transaction.get("details")
		totals = details.get("totals") if isinstance(details, dict) else None
		# The subtotal less a discount from Paddle's page is the price without Paddle's tax.
		# It must equal the price we asked for, so a discounted payment goes to "Review".
		subtotal = fee = None
		if isinstance(totals, dict):
			subtotal = from_cents(totals.get("subtotal")) - from_cents(totals.get("discount") or "0")
			fee = from_cents(totals["fee"]) if totals.get("fee") is not None else None
		plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "plan")
		# A refund or a chargeback that Paddle did not reject: an operator decides, no right opens.
		# Paddle's get-transaction reference says of include=adjustments: "Include an array of
		# adjustments related to this transaction. Only included where a transaction has
		# adjustments." (https://developer.paddle.com/api-reference/transactions/get-transaction)
		# So a missing or null field means no adjustment. Any other non-list value goes to "Review".
		adjustments = transaction.get("adjustments")
		if adjustments is None:
			adjustments = []
		adjusted = not isinstance(adjustments, list) or any(
			not isinstance(row, dict) or row.get("status") != "rejected" for row in adjustments
		)
		# SA-11: the US dollar to lira rate of the day. Unknown stays empty, never 1.
		rate = exchange_rates.current_rate()
		return PaymentState(
			status=SUCCESS,
			amount=subtotal,
			currency=transaction.get("currency_code"),
			fee=fee,
			exchange_rate=rate["rate"] if rate else None,
			# A plan from another payment gives no payment id, so the payment goes to "Review".
			payment_id=transaction_id if custom.get("plan") == plan and not adjusted else None,
		)


def read_signature(header) -> tuple[int, list[str]]:
	"""Split ``ts=<seconds>;h1=<hex>`` into the time and the signatures."""
	timestamp, signatures = None, []
	for part in header.split(";") if isinstance(header, str) else ():
		key, _sep, part_text = part.strip().partition("=")
		if key == "ts" and SIGNATURE_TIME.fullmatch(part_text):
			timestamp = int(part_text)
		elif key == "h1" and SIGNATURE_HASH.fullmatch(part_text):
			signatures.append(part_text)
	if timestamp is None or not signatures:
		raise invalid_signature()
	return timestamp, signatures


def invalid_signature():
	return iyzico.InvalidSignatureError(frappe._("The notification is not valid.", context="press_tr"))


def read_notification(raw, header) -> dict:
	"""Return the notification body only when Paddle's signature over the raw body is right."""
	_api_key, secret, _base_url = settings()
	timestamp, signatures = read_signature(header)
	if abs(time.time() - timestamp) > SIGNATURE_MAX_AGE_SECONDS or not isinstance(raw, bytes):
		raise invalid_signature()
	expected = hmac.new(secret.encode(), f"{timestamp}:".encode() + raw, hashlib.sha256).hexdigest()
	if not any(hmac.compare_digest(expected, signature) for signature in signatures):
		raise invalid_signature()
	try:
		body = json.loads(raw)
	except ValueError:
		body = None
	if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
		raise invalid_signature()
	return body


def handle_notification(raw, header) -> dict:
	"""Process one Paddle notification. A payment that already ended is not processed again."""
	body = read_notification(raw, header)
	if body.get("event_type") in ADJUSTMENT_EVENTS:
		return alert_adjustment(body["data"], str(body.get("event_id")))
	if body.get("event_type") not in NOTICE_EVENTS:
		return {"processed": False, "replayed": False}
	transaction = body["data"]
	custom = transaction.get("custom_data")
	conversation_id = custom.get("conversation_id") if isinstance(custom, dict) else None
	transaction_id = transaction.get("id")
	name = None
	if isinstance(conversation_id, str) and isinstance(transaction_id, str):
		name = iyzico.find_payment({"name": conversation_id, "token": transaction_id, "provider": PROVIDER})
	if not name:
		raise iyzico.PaymentMismatchError(
			frappe._("The notification does not match a payment.", context="press_tr")
		)
	status = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "status")
	if status in FINAL_STATES:
		if status == SUCCESS and body.get("event_type") == "transaction.completed" and complete_fee(name):
			return {"processed": True, "replayed": False, "status": SUCCESS}
		return {"processed": True, "replayed": True}
	status = PaymentService.default().confirm(name)
	return {"processed": True, "replayed": False, "status": status}


def complete_fee(name) -> bool:
	"""Write the fee and the net amount that the paid record lacks. Return whether it wrote them."""
	if frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "transaction_fee"):
		return False
	state = PaddleProvider(PROVIDER).payment_status(name)
	if state.status != SUCCESS or state.fee is None:
		return False
	try:
		payment = frappe.get_doc(iyzico.PAYMENT_DOCTYPE, name, for_update=True)
		if payment.status != SUCCESS or payment.get("transaction_fee"):
			frappe.db.commit()
			return False
		fee = iyzico.money(state.fee)
		net = iyzico.money(payment.transaction_amount) - fee
		frappe.db.set_value(iyzico.PAYMENT_DOCTYPE, name, {"transaction_fee": fee, "transaction_net": net})
		frappe.db.commit()
		return True
	except Exception:
		frappe.db.rollback()
		raise


def alert_adjustment(adjustment, event_id=None) -> dict:
	"""A refund or a chargeback of a Paddle payment. The operators get an error log and an email.

	The error log keeps the ``event_id``, so a repeated notice mails nobody again.
	"""
	transaction_id = adjustment.get("transaction_id")
	name = None
	if isinstance(transaction_id, str):
		name = iyzico.find_payment({"token": transaction_id, "provider": PROVIDER})
	title = frappe._("Paddle refund or chargeback", context="press_tr")
	message = frappe._(
		"Paddle reported {0} for payment {1}. Check the plan right of the team.", context="press_tr"
	).format(str(adjustment.get("action")), name or str(transaction_id))
	message = f"{message} ({event_id})"
	if frappe.db.get_value("Error Log", {"method": title, "error": message}, "name"):
		return {"processed": True, "replayed": True}
	if name and frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "status") == PENDING:
		# The query reads the adjustment, so the waiting payment goes to "Review" without a right.
		try:
			PaymentService.default().confirm(name)
		except frappe.ValidationError:
			# Paddle did not answer. The reconciliation asks again; the alert still goes out.
			pass
	frappe.log_error(
		title=title, message=message, reference_doctype=iyzico.PAYMENT_DOCTYPE, reference_name=name
	)
	exchange_rates._mail_admins(title, message)
	frappe.db.commit()
	return {"processed": True, "replayed": False, "alerted": True}
