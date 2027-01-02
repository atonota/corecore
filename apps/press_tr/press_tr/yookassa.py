# SPDX-License-Identifier: AGPL-3.0
"""CC-P344: YooKassa takes the payment of a team in Russia, in roubles. Mir cards are accepted.

- ``YooKassaProvider`` implements the CC-P290 ``PaymentProvider`` interface. It opens one "PTR
  Iyzico Payment Record" per team and ``Idempotency-Key`` with the provider name ``yookassa``. The
  record is committed before YooKassa is called. Then it asks YooKassa for one payment
  (``POST /v3/payments``, ``Idempotence-Key`` is the record name) and returns the address of
  YooKassa's own payment page. The card goes to YooKassa. The server never receives or stores it.
- The price is the ``RU`` / ``RUB`` regional price of the "Site Plan" record (``price_book``).
- Without a Russian bank account (``yookassa_legal_entity_account`` site setting) only individuals
  pay: the payment is opened for ``bank_card`` only, and a paid payment of another type goes to
  "Review". Mir, Visa and Mastercard cards are all ``bank_card`` in YooKassa.
- ``handle_notification`` checks the ``X-YooKassa-Signature`` header before it reads or writes a
  record: HMAC-SHA256 with the ``yookassa_webhook_secret`` over ``<ts>.<raw body>``. YooKassa does
  not sign its HTTP notices itself, so the notice relay of the site adds this signature. A wrong or
  old signature gets 401. A signed notice for another payment gets 422.
- After a valid notice the server asks YooKassa for the payment again and applies only that answer
  (``PaymentService.confirm``). The payment record is locked there, so a repeated notice opens no
  second period and sends no second email.

Tests use a fake YooKassa server. The product never falls back to a test shop.
"""

import hashlib
import hmac
import json
import re
import secrets
import time

import frappe
import requests

from press_tr import iyzico, terms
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

PROVIDER = "yookassa"
MARKET = "RU"
CURRENCY = "RUB"
BASE_URL = "https://api.yookassa.ru/v3"
PAYMENTS_PATH = "/payments"
SIGNATURE_HEADER = "X-YooKassa-Signature"
SIGNATURE_MAX_AGE_SECONDS = 300
SIGNATURE = re.compile(r"t=([0-9]{1,12}),v1=([0-9a-f]{64})")
# (connect, read) seconds.
TIMEOUT = (5, 15)
PAYMENT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NOTICE_EVENTS = ("payment.succeeded", "payment.canceled", "payment.waiting_for_capture")
PERSON_TYPES = ("bank_card",)
# Legal entities pay by B2B Sberbank. YooKassa needs a Russian bank account for it.
LEGAL_ENTITY_TYPES = ("b2b_sberbank",)


class YooKassaUnavailableError(frappe.ValidationError):
	http_status_code = 503


def unavailable():
	return YooKassaUnavailableError(frappe._("Card payment is not available. Try again.", context="press_tr"))


def settings():
	shop_id = getattr(frappe.conf, "yookassa_shop_id", None)
	secret_key = getattr(frappe.conf, "yookassa_secret_key", None)
	notice_secret = getattr(frappe.conf, "yookassa_webhook_secret", None)
	if not shop_id or not secret_key or not notice_secret:
		raise YooKassaUnavailableError(frappe._("This payment method is not set up.", context="press_tr"))
	return str(shop_id), secret_key, notice_secret


def payment_types() -> tuple[str, ...]:
	if getattr(frappe.conf, "yookassa_legal_entity_account", None):
		return PERSON_TYPES + LEGAL_ENTITY_TYPES
	return PERSON_TYPES


def call_yookassa(path, body=None, idempotence_key=None) -> dict:
	"""Send one request to the YooKassa API. Any failure is ``YooKassaUnavailableError``."""
	shop_id, secret_key, _notice_secret = settings()
	auth = (shop_id, secret_key)
	try:
		if body is None:
			response = requests.get(BASE_URL + path, auth=auth, timeout=TIMEOUT, allow_redirects=False)
		else:
			response = requests.post(
				BASE_URL + path,
				data=json.dumps(body),
				headers={"Idempotence-Key": idempotence_key, "Content-Type": "application/json"},
				auth=auth,
				timeout=TIMEOUT,
				allow_redirects=False,
			)
		answer = response.json()
	except (requests.RequestException, ValueError) as error:
		raise unavailable() from error
	if response.status_code != 200 or not isinstance(answer, dict):
		raise unavailable()
	return answer


def mismatch():
	return iyzico.PaymentMismatchError(
		frappe._("The payment answer does not match this payment.", context="press_tr")
	)


def payment_body(name, request: PaymentRequest) -> dict:
	body = {
		"amount": {"value": str(iyzico.money(request.amount)), "currency": CURRENCY},
		"capture": True,
		"confirmation": {"type": "redirect", "return_url": request.details.get("callbackUrl")},
		"description": request.plan,
		"metadata": {"conversation_id": name, "team": request.team, "plan": request.plan},
	}
	if payment_types() == PERSON_TYPES:
		body["payment_method_data"] = {"type": "bank_card"}
	return body


def own_payment(answer, name, payment_id=None) -> dict:
	"""Refuse an answer for another payment."""
	metadata = answer.get("metadata")
	if (
		not isinstance(answer.get("id"), str)
		or not PAYMENT_ID.fullmatch(answer["id"])
		or (payment_id is not None and answer["id"] != payment_id)
		or not isinstance(metadata, dict)
		or metadata.get("conversation_id") != name
	):
		raise mismatch()
	return answer


class YooKassaProvider(PaymentProvider):
	"""YooKassa's own payment page takes the card, Mir cards included."""

	methods = frozenset({"card"})
	currency = CURRENCY

	def ready(self) -> bool:
		try:
			settings()
		except YooKassaUnavailableError:
			return False
		return True

	def start_payment(self, request: PaymentRequest) -> dict:
		settings()
		accepted = self.accept_terms(request)
		BillingAddress(frappe.db).require_for_checkout(request.team)
		filters = {"team": request.team, "idempotency_key": request.idempotency_key}
		name = iyzico.find_payment(filters)
		if name is None:
			name = self.insert_record(request, accepted)
		else:
			terms.save(request.team, accepted)
			frappe.db.commit()
		stored = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "amount")
		stored_plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "plan") or None
		if iyzico.money(stored) != iyzico.money(request.amount) or stored_plan != request.plan:
			raise key_reused()
		if frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "token"):
			return iyzico.checkout_form(name)
		claim = iyzico.take_form_claim(name)
		try:
			# The record name is the Idempotence-Key, so a lost answer gives the same payment again.
			answer = own_payment(call_yookassa(PAYMENTS_PATH, payment_body(name, request), name), name)
			confirmation = answer.get("confirmation")
			address = confirmation.get("confirmation_url") if isinstance(confirmation, dict) else None
			if not isinstance(address, str) or not address.startswith("https://"):
				raise mismatch()
		except Exception:
			iyzico.release_form_claim(name, claim)
			raise
		frappe.db.set_value(
			iyzico.PAYMENT_DOCTYPE,
			{"name": name, "form_claim": claim, "token": ["is", "not set"]},
			{"token": answer["id"], "payment_page_url": address},
		)
		frappe.db.commit()
		return iyzico.checkout_form(name)

	def insert_record(self, request: PaymentRequest, accepted: dict) -> str:
		try:
			terms.save(request.team, accepted)
			# The caller takes the team from the session and the amount from the plan. The server names
			# the record, as the fake provider does (CC-P290), so no permission check is skipped by an option.
			record = frappe.get_doc(
				{
					"doctype": iyzico.PAYMENT_DOCTYPE,
					"name": secrets.token_hex(5),
					"team": request.team,
					"idempotency_key": request.idempotency_key,
					"amount": iyzico.money(request.amount),
					"currency": CURRENCY,
					"plan": request.plan,
					"provider": self.name,
					"status": PENDING,
					"form_claim_until": iyzico.NO_CLAIM,
				}
			)
			record.db_insert()
			frappe.db.commit()
			return record.name
		except frappe.DuplicateEntryError:
			frappe.db.rollback()
			terms.save(request.team, accepted)
			frappe.db.commit()
			return iyzico.find_payment({"team": request.team, "idempotency_key": request.idempotency_key})

	def payment_status(self, conversation_id: str) -> PaymentState:
		"""Ask YooKassa for the payment. Only YooKassa's own answer decides."""
		payment_id = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "token")
		if not payment_id:
			return PaymentState(status=PENDING)
		answer = own_payment(call_yookassa(f"{PAYMENTS_PATH}/{payment_id}"), conversation_id, payment_id)
		if answer.get("status") == "canceled":
			return PaymentState(status=FAILED)
		if answer.get("status") != "succeeded" or answer.get("paid") is not True:
			return PaymentState(status=PENDING)
		amount, income = answer.get("amount"), answer.get("income_amount")
		method = answer.get("payment_method")
		paid = iyzico.money(amount.get("value")) if isinstance(amount, dict) else None
		fee = paid - iyzico.money(income["value"]) if paid is not None and isinstance(income, dict) else None
		plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "plan")
		allowed = isinstance(method, dict) and method.get("type") in payment_types()
		return PaymentState(
			status=SUCCESS,
			amount=paid,
			currency=amount.get("currency") if isinstance(amount, dict) else None,
			fee=fee,
			# SA-11: no rouble to lira rate source yet. The missing rate is logged, never 1.
			exchange_rate=None,
			# Another plan or a legal entity without the bank account gives no id: "Review".
			payment_id=payment_id if answer["metadata"].get("plan") == plan and allowed else None,
		)


def invalid_signature():
	return iyzico.InvalidSignatureError(frappe._("The notification is not valid.", context="press_tr"))


def read_notification(raw, header) -> dict:
	"""Return the notice body only when the signature over the raw body is right."""
	_shop_id, _secret_key, notice_secret = settings()
	found = SIGNATURE.fullmatch(header) if isinstance(header, str) else None
	if not found or not isinstance(raw, bytes):
		raise invalid_signature()
	timestamp, signature = int(found[1]), found[2]
	expected = hmac.new(notice_secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
	if abs(time.time() - timestamp) > SIGNATURE_MAX_AGE_SECONDS or not hmac.compare_digest(expected, signature):
		raise invalid_signature()
	try:
		body = json.loads(raw)
	except ValueError:
		body = None
	if not isinstance(body, dict) or not isinstance(body.get("object"), dict):
		raise invalid_signature()
	return body


def handle_notification(raw, header) -> dict:
	"""Process one YooKassa notice. A payment that already ended is not processed again."""
	body = read_notification(raw, header)
	if body.get("type") != "notification" or body.get("event") not in NOTICE_EVENTS:
		return {"processed": False, "replayed": False}
	payment = body["object"]
	metadata = payment.get("metadata")
	conversation_id = metadata.get("conversation_id") if isinstance(metadata, dict) else None
	name = None
	if isinstance(conversation_id, str) and isinstance(payment.get("id"), str):
		name = iyzico.find_payment({"name": conversation_id, "token": payment["id"], "provider": PROVIDER})
	if not name:
		raise iyzico.PaymentMismatchError(
			frappe._("The notification does not match a payment.", context="press_tr")
		)
	if frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "status") in FINAL_STATES:
		return {"processed": True, "replayed": True}
	return {"processed": True, "replayed": False, "status": PaymentService.default().confirm(name)}
