"""AJA-1753: iyzico checkout and notifications make one charge (G-125, SA-6, SA-11).

The rules come from ``contracts/idempotency.md`` section 8.

- ``start_checkout`` opens one "PTR Iyzico Payment Record" per team and ``Idempotency-Key``. The
  record is committed before iyzico is called. The record name is the iyzico ``conversationId``.
  When the first answer was lost, the record has no ``token``: the form is asked again with the
  same ``conversationId``.
- ``handle_notification`` checks the ``X-IYZ-SIGNATURE-V3`` signature first. It then writes one
  "PTR Iyzico Webhook Log" per ``iyziReferenceCode``. A processed reference is answered without work.
- ``settle_payment`` asks iyzico for the payment itself. Only ``paymentStatus`` "SUCCESS" with
  the expected amount and currency makes the charge. The payment record is locked, so a second
  caller sees "SUCCESS" and does nothing. The charge, the SA-11 fields and the ``processed`` flag
  are written in one transaction. The receipt email is sent only after that commit.

Only the iyzico sandbox and live API addresses are allowed. Tests use a fake server.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from decimal import Decimal, InvalidOperation

import frappe
import requests

PAYMENT_DOCTYPE = "PTR Iyzico Payment Record"
WEBHOOK_DOCTYPE = "PTR Iyzico Webhook Log"
SIGNATURE_HEADER = "X-IYZ-SIGNATURE-V3"
SANDBOX_BASE_URL = "https://sandbox-api.iyzipay.com"
ALLOWED_BASE_URLS = (SANDBOX_BASE_URL, "https://api.iyzipay.com")
INITIALIZE_PATH = "/payment/iyzipos/checkoutform/initialize/auth/ecom"
RETRIEVE_PATH = "/payment/iyzipos/checkoutform/auth/ecom/detail"
# (connect, read) seconds.
TIMEOUT = (5, 15)
CURRENCY = "TRY"
CREDIT_SOURCE = "Prepaid Credits"
MONEY_PLACES = Decimal("0.01")
# SA-11: written once, by the transition that makes the charge.
SA11_FIELDS = ("transaction_amount", "transaction_net", "transaction_fee", "exchange_rate", "amount_paid")
SIGNED_FIELDS = ("iyziEventType", "iyziPaymentId", "token", "paymentConversationId", "status")
IDEMPOTENCY_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class IdempotencyKeyMissingError(frappe.ValidationError):
	http_status_code = 400


class IdempotencyKeyReusedError(frappe.ValidationError):
	http_status_code = 422


class InvalidSignatureError(frappe.PermissionError):
	http_status_code = 401


class PaymentMismatchError(frappe.ValidationError):
	http_status_code = 422


class IyzicoUnavailableError(frappe.ValidationError):
	http_status_code = 503


def money(amount) -> Decimal:
	try:
		return Decimal(str(amount)).quantize(MONEY_PLACES)
	except (InvalidOperation, ValueError, TypeError) as error:
		raise PaymentMismatchError(
			frappe._("The payment amount is not valid.", context="press_tr")
		) from error


def settings():
	api_key = getattr(frappe.conf, "iyzico_api_key", None)
	secret_key = getattr(frappe.conf, "iyzico_secret_key", None)
	base_url = getattr(frappe.conf, "iyzico_base_url", None) or SANDBOX_BASE_URL
	if not api_key or not secret_key or base_url not in ALLOWED_BASE_URLS:
		raise IyzicoUnavailableError(frappe._("Card payment is not set up.", context="press_tr"))
	return api_key, secret_key, base_url


def call_iyzico(path, body):
	"""Send one signed request to iyzico (IYZWSv2). Any failure is ``IyzicoUnavailableError``."""
	api_key, secret_key, base_url = settings()
	raw = json.dumps(body, separators=(",", ":"))
	random_key = f"{int(time.time() * 1000)}{secrets.token_hex(4)}"
	signature = hmac.new(secret_key.encode(), (random_key + path + raw).encode(), hashlib.sha256).hexdigest()
	credentials = f"apiKey:{api_key}&randomKey:{random_key}&signature:{signature}"
	headers = {
		"Authorization": "IYZWSv2 " + base64.b64encode(credentials.encode()).decode(),
		"x-iyzi-rnd": random_key,
		"Content-Type": "application/json",
		"Accept": "application/json",
	}
	try:
		response = requests.post(
			base_url + path, data=raw, headers=headers, timeout=TIMEOUT, allow_redirects=False
		)
		answer = response.json()
	except (requests.RequestException, ValueError) as error:
		raise IyzicoUnavailableError(
			frappe._("Card payment is not available. Try again.", context="press_tr")
		) from error
	if response.status_code != 200 or not isinstance(answer, dict) or answer.get("status") != "success":
		raise IyzicoUnavailableError(
			frappe._("Card payment is not available. Try again.", context="press_tr")
		)
	return answer


def find_payment(filters):
	names = frappe.get_all(PAYMENT_DOCTYPE, filters=filters, pluck="name")
	return names[0] if names else None


def checkout_form(name):
	return {
		"conversation_id": name,
		"token": frappe.db.get_value(PAYMENT_DOCTYPE, name, "token"),
		"payment_page_url": frappe.db.get_value(PAYMENT_DOCTYPE, name, "payment_page_url"),
		"status": frappe.db.get_value(PAYMENT_DOCTYPE, name, "status"),
	}


def start_checkout(team, idempotency_key, amount, details=None):
	"""Open or reuse the payment record of this team and key, then return its iyzico form.

	``details`` carries the iyzico buyer, address, basket and callback fields of the caller.
	"""
	if not isinstance(idempotency_key, str) or not IDEMPOTENCY_KEY.fullmatch(idempotency_key):
		raise IdempotencyKeyMissingError(
			frappe._("Something went wrong. Reload the page.", context="press_tr")
		)
	amount = money(amount)
	filters = {"team": team, "idempotency_key": idempotency_key}
	name = find_payment(filters)
	if name is None:
		try:
			record = frappe.get_doc(
				{
					"doctype": PAYMENT_DOCTYPE,
					"team": team,
					"idempotency_key": idempotency_key,
					"amount": amount,
					"currency": CURRENCY,
					"status": "Pending",
				}
			).insert(ignore_permissions=True)
			name = record.name
			# The record is kept before iyzico is called. No transaction stays open over the call.
			frappe.db.commit()
		except frappe.DuplicateEntryError:
			# Another tab inserted the same key first. Use its record.
			frappe.db.rollback()
			name = find_payment(filters)
	if money(frappe.db.get_value(PAYMENT_DOCTYPE, name, "amount")) != amount:
		raise IdempotencyKeyReusedError(
			frappe._(
				"This action was sent with different details. Reload the page and try again.",
				context="press_tr",
			)
		)
	if frappe.db.get_value(PAYMENT_DOCTYPE, name, "token"):
		return checkout_form(name)
	# No token: this is the first call or its answer was lost. Ask with the same conversationId.
	answer = call_iyzico(
		INITIALIZE_PATH,
		{
			**(details or {}),
			"locale": "en",
			"conversationId": name,
			"price": str(amount),
			"paidPrice": str(amount),
			"currency": CURRENCY,
			"basketId": name,
			"paymentGroup": "PRODUCT",
		},
	)
	if answer.get("conversationId") != name or not answer.get("token"):
		raise PaymentMismatchError(
			frappe._("The payment answer does not match this payment.", context="press_tr")
		)
	frappe.db.set_value(PAYMENT_DOCTYPE, name, "token", answer["token"])
	frappe.db.set_value(PAYMENT_DOCTYPE, name, "payment_page_url", answer.get("paymentPageUrl"))
	frappe.db.commit()
	return checkout_form(name)


def expected_signature(body, secret_key):
	message = secret_key + "".join(body[field] for field in SIGNED_FIELDS)
	return hmac.new(secret_key.encode(), message.encode(), hashlib.sha256).hexdigest()


def read_notification(raw, signature):
	"""Return the notification body only when its signature is right."""
	_api_key, secret_key, _base_url = settings()
	try:
		body = json.loads(raw)
	except ValueError, TypeError:
		body = None
	fields = (*SIGNED_FIELDS, "iyziReferenceCode")
	if not isinstance(body, dict) or not all(isinstance(body.get(field), str) for field in fields):
		raise InvalidSignatureError(frappe._("The notification is not valid.", context="press_tr"))
	if not isinstance(signature, str) or not hmac.compare_digest(
		expected_signature(body, secret_key), signature
	):
		raise InvalidSignatureError(frappe._("The notification is not valid.", context="press_tr"))
	return body


def handle_notification(raw, signature):
	"""Process one iyzico notification. The same ``iyziReferenceCode`` is processed once."""
	body = read_notification(raw, signature)
	reference = body["iyziReferenceCode"]
	replayed = False
	try:
		frappe.get_doc(
			{
				"doctype": WEBHOOK_DOCTYPE,
				"name": reference,
				"iyzi_reference_code": reference,
				"event_type": body["iyziEventType"],
				"token": body["token"],
				"conversation_id": body["paymentConversationId"],
				"status": body["status"],
				"processed": 0,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
	except frappe.DuplicateEntryError:
		frappe.db.rollback()
		replayed = True
		# No lock here: the payment lock in settle_payment guards the charge, and no transaction
		# may stay open over the iyzico query.
		if frappe.db.get_value(WEBHOOK_DOCTYPE, reference, "processed"):
			return {"processed": True, "replayed": True}
	settle_payment(body["token"], body["paymentConversationId"], reference)
	return {"processed": True, "replayed": replayed}


def mark_processed(reference):
	if reference:
		frappe.db.set_value(WEBHOOK_DOCTYPE, reference, "processed", 1)


def send_receipt(user, amount):
	frappe.sendmail(
		recipients=[user],
		subject=frappe._("Payment received", context="press_tr"),
		message=frappe._(
			"We received your payment of {0} TRY. The credit is in your account.", context="press_tr"
		).format(amount),
	)


def settle_payment(token, conversation_id, reference=None):
	"""The single transition of a payment. The notification, the return page and reconciliation
	all call it. It charges only after iyzico's own answer says "SUCCESS"."""
	name = find_payment({"token": token})
	if name is None or name != conversation_id:
		raise PaymentMismatchError(frappe._("The notification does not match a payment.", context="press_tr"))
	# The query runs before the lock. No transaction stays open over the call.
	payment_answer = call_iyzico(RETRIEVE_PATH, {"locale": "en", "conversationId": name, "token": token})
	try:
		payment = frappe.get_doc(PAYMENT_DOCTYPE, name, for_update=True)
		if payment.status == "SUCCESS":
			mark_processed(reference)
			frappe.db.commit()
			return "settled"
		if payment_answer.get("token") != token or payment_answer.get("conversationId") != name:
			raise PaymentMismatchError(
				frappe._("The payment answer does not match this payment.", context="press_tr")
			)
		if payment_answer.get("paymentStatus") != "SUCCESS":
			if payment_answer.get("paymentStatus") == "FAILURE":
				payment.status = "Failed"
				payment.save(ignore_permissions=True)
			mark_processed(reference)
			frappe.db.commit()
			return "not-paid"
		paid = money(payment_answer.get("paidPrice"))
		if paid != money(payment.amount) or payment_answer.get("currency") != CURRENCY:
			frappe.log_error(title="iyzico payment amount mismatch", message=name)
			payment.status = "Review"
			payment.save(ignore_permissions=True)
			mark_processed(reference)
			frappe.db.commit()
			return "review"
		fee = money(payment_answer.get("iyziCommissionRateAmount") or 0) + money(
			payment_answer.get("iyziCommissionFee") or 0
		)
		values = {
			"transaction_amount": paid,
			"transaction_fee": fee,
			"transaction_net": paid - fee,
			"exchange_rate": Decimal(1),
			"amount_paid": paid,
			"payment_id": payment_answer.get("paymentId"),
			"status": "SUCCESS",
		}
		for field, field_value in values.items():
			setattr(payment, field, field_value)
		payment.save(ignore_permissions=True)
		frappe.get_doc("Team", payment.team).allocate_credit_amount(
			paid, source=CREDIT_SOURCE, remark=f"iyzico {name}"
		)
		mark_processed(reference)
		user = frappe.db.get_value("Team", payment.team, "user")
		frappe.db.after_commit.add(lambda: send_receipt(user, paid))
		frappe.db.commit()
		return "charged"
	except Exception:
		frappe.db.rollback()
		raise
