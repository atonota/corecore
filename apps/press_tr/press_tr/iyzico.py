"""AJA-1753: iyzico checkout and notifications make one charge (G-125, SA-6, SA-11).

The rules come from ``contracts/idempotency.md`` section 8.

- ``start_checkout`` opens one "PTR Iyzico Payment Record" per team and ``Idempotency-Key``. The
  record is committed before iyzico is called. The record name is the iyzico ``conversationId``.
  When the first answer was lost, the record has no ``token``: the form is asked again with the
  same ``conversationId``. Only one request at a time may ask iyzico for the form: it must first
  take the form claim of the record with one conditional UPDATE. Another request with the same key
  gets ``CheckoutInProgressError`` (409) and cannot replace the stored ``token``. A claim of a
  request that died expires after ``FORM_CLAIM_SECONDS``.
- ``handle_notification`` checks the ``X-IYZ-SIGNATURE-V3`` signature first. It then writes one
  "PTR Iyzico Webhook Log" per ``iyziReferenceCode``. A processed reference is answered without work.
- ``settle_payment`` asks iyzico for the payment itself. Only ``paymentStatus`` "SUCCESS" with
  the expected amount and currency makes the charge. The payment record is locked, so a second
  caller sees "SUCCESS" and does nothing. The charge, the SA-11 fields and the ``processed`` flag
  are written in one transaction. The receipt email is queued in the same transaction, so a charge
  is never committed without its "Email Queue" record.
- CC-17: a checkout may name a plan. The plan goes to iyzico as the only basket item. A plan
  payment does not add credit. It writes one "PTR Subscription Period" for the team, the plan and
  one period, in the same transaction as the charge. The period is unique per payment record and
  per iyzico ``paymentId``. The team, the amount, the currency and the plan in iyzico's own answer
  must match the payment record. Otherwise the payment goes to "Review" and gives nothing.
- CC-P174: after the period is written, ``entitlement.grant`` reads the team's right back. The
  "Your plan is active" email goes only after this step. When the step fails, the transaction is
  rolled back: the payment stays "Pending", the notification stays unprocessed and no email goes.
  The error goes to the "Error Log" and the call raises ``EntitlementError`` (503), so iyzico or
  reconciliation sends the payment again.
- After a "SUCCESS" credit charge, the Press job that settles the waiting "Unpaid" subscription
  invoices is queued to run after the commit (CC-38). The new credit closes the debt, and Press
  opens the next period. A plan payment adds no credit, so it queues no job. A failed payment
  queues nothing: its record turns "Failed", and the subscription and its paid periods stay as
  they are. The user tries again with a new ``Idempotency-Key``.

- CC-P205: an operator starts ``reconcile_payments``. No scheduled job runs it. It asks iyzico
  about every "Pending" record with a form that is older than the given minutes, and it settles
  the answer with ``settle_payment``. It then reads the notifications that named a payment but
  carried another form ``token``. When iyzico says that form was paid too, the second payment gets
  its own record in "Review" with ``duplicate_of``. It gives no credit and no plan period. Every
  "System Manager" gets a "Notification Log". The run returns the settled, pending and review
  records. A second run changes no record.

Only the iyzico sandbox and live API addresses are allowed. Tests use a fake server.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

import frappe
import requests

from press_tr import entitlement, plans, terms
from press_tr.billing_address import BillingAddress

PAYMENT_DOCTYPE = "PTR Iyzico Payment Record"
WEBHOOK_DOCTYPE = "PTR Iyzico Webhook Log"
PERIOD_DOCTYPE = "PTR Subscription Period"
STORED_CARD_DOCTYPE = "PTR Iyzico Stored Card"
# Press bills every press_tr plan monthly (plans._site_plan). One payment buys one month.
PERIOD_MONTHS = 1
SIGNATURE_HEADER = "X-IYZ-SIGNATURE-V3"
SANDBOX_BASE_URL = "https://sandbox-api.iyzipay.com"
ALLOWED_BASE_URLS = (SANDBOX_BASE_URL, "https://api.iyzipay.com")
INITIALIZE_PATH = "/payment/iyzipos/checkoutform/initialize/auth/ecom"
RETRIEVE_PATH = "/payment/iyzipos/checkoutform/auth/ecom/detail"
CARD_STORAGE_PATH = "/cardstorage/card"
INSTALLMENT_PATH = "/payment/iyzipos/installment"
# CC-P209: the first six digits of a card. iyzico calls them the BIN number.
CARD_PREFIX = re.compile(r"[0-9]{6}")
CARD_PAYMENT_MODE = "Card"
PAYMENT_PROVIDER = "iyzico"
TEAM_PROVIDER_FIELD = "custom_ptr_default_payment_provider"
STORED_CARD_LIMIT = 50
FORBIDDEN_CARD_FIELDS = frozenset(
	{"paymentCard", "card", "cardNumber", "cvc", "cvv", "expireMonth", "expireYear", "cardHolderName"}
)
# (connect, read) seconds.
TIMEOUT = (5, 15)
CURRENCY = "TRY"
CREDIT_SOURCE = "Prepaid Credits"
# CC-38: the Press job that finalizes every "Unpaid" "Subscription" invoice of a team. Press queues
# the same job after its own prepaid credit payments (press/press/doctype/team/team.py, 7a4384d).
FINALIZE_UNPAID_JOB = "press.press.doctype.team.team.enqueue_finalize_unpaid_for_team"
MONEY_PLACES = Decimal("0.01")
# SA-11: written once, by the transition that makes the charge.
SA11_FIELDS = ("transaction_amount", "transaction_net", "transaction_fee", "exchange_rate", "amount_paid")
SIGNED_FIELDS = ("iyziEventType", "iyziPaymentId", "token", "paymentConversationId", "status")
# A form request takes at most the connect and read timeouts. The claim outlives it with margin.
FORM_CLAIM_SECONDS = 60
# The claim time of a record that no request holds.
NO_CLAIM = datetime(2000, 1, 1)
# CC-P205: reconciliation asks only about records and notifications older than this. A younger
# payment may still get its notification.
RECONCILE_AFTER_MINUTES = 30
# One run reads at most this many records and this many notifications. The operator runs it again.
RECONCILE_BATCH = 200
OPERATOR_ROLE = "System Manager"
IDEMPOTENCY_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class IdempotencyKeyMissingError(frappe.ValidationError):
	http_status_code = 400


class IdempotencyKeyReusedError(frappe.ValidationError):
	http_status_code = 422


class CheckoutInProgressError(frappe.ValidationError):
	http_status_code = 409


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


def call_iyzico(path, body, method="POST"):
	"""Send one signed request to iyzico (IYZWSv2). Any failure is ``IyzicoUnavailableError``."""
	status_code, answer = send_iyzico(path, body, method)
	if status_code != 200 or not isinstance(answer, dict) or answer.get("status") != "success":
		raise IyzicoUnavailableError(
			frappe._("Card payment is not available. Try again.", context="press_tr")
		)
	return answer


def send_iyzico(path, body, method="POST"):
	"""Send one signed request and return ``(HTTP status, answer)``. Only a lost answer raises.

	CC-P204: the refund needs to tell a decline of iyzico from a lost answer.
	"""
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
		if method == "DELETE":
			response = requests.delete(
				base_url + path, data=raw, headers=headers, timeout=TIMEOUT, allow_redirects=False
			)
		else:
			response = requests.post(
				base_url + path, data=raw, headers=headers, timeout=TIMEOUT, allow_redirects=False
			)
		answer = response.json()
	except (requests.RequestException, ValueError) as error:
		raise IyzicoUnavailableError(
			frappe._("Card payment is not available. Try again.", context="press_tr")
		) from error
	return response.status_code, answer


class CardStorageGateway(Protocol):
	def delete_card(self, *, conversation_id: str, card_user_key: str, card_token: str) -> None:
		"""Remove one stored card from the payment provider."""


class IyzicoCardGateway:
	"""Calls iyzico's card storage service over IYZWSv2 without handling card numbers."""

	def __init__(self, caller=call_iyzico):
		self._call = caller

	def delete_card(self, *, conversation_id: str, card_user_key: str, card_token: str) -> None:
		answer = self._call(
			CARD_STORAGE_PATH,
			{
				"locale": "en",
				"conversationId": conversation_id,
				"cardUserKey": card_user_key,
				"cardToken": card_token,
			},
			method="DELETE",
		)
		if answer.get("conversationId") not in (None, conversation_id):
			raise PaymentMismatchError(
				frappe._("The card deletion answer does not match this request.", context="press_tr")
			)


class StoredCards:
	"""Stores and deletes a team's iyzico card references (CC-P206). Card numbers never enter Press."""

	def __init__(self, gateway: CardStorageGateway | None = None):
		self._gateway = IyzicoCardGateway() if gateway is None else gateway

	def user_key(self, team: str) -> str | None:
		rows = frappe.get_all(
			STORED_CARD_DOCTYPE,
			filters={"team": team},
			fields=["card_user_key"],
			order_by="creation desc",
			limit=1,
		)
		return rows[0]["card_user_key"] if rows else None

	def store(self, team: str, card_user_key: str, card_token: str) -> str:
		existing = frappe.db.get_value(
			STORED_CARD_DOCTYPE,
			{"card_token": card_token},
			["name", "team"],
			as_dict=True,
		)
		if existing:
			if existing["team"] != team:
				raise PaymentMismatchError(
					frappe._("The payment answer does not match this payment.", context="press_tr")
				)
			card_name = existing["name"]
		else:
			# ignore-permissions: runs inside settle_payment after iyzico's verified answer returned cardUserKey and cardToken for this team's payment.
			record = frappe.get_doc(
				{
					"doctype": STORED_CARD_DOCTYPE,
					"team": team,
					"card_user_key": card_user_key,
					"card_token": card_token,
				}
			).insert(ignore_permissions=True)
			card_name = record.name
		frappe.db.set_value(
			"Team",
			team,
			{"payment_mode": CARD_PAYMENT_MODE, TEAM_PROVIDER_FIELD: PAYMENT_PROVIDER},
		)
		return card_name

	def list_for_team(self, team: str) -> list[dict]:
		rows = frappe.get_all(
			STORED_CARD_DOCTYPE,
			filters={"team": team},
			fields=["name"],
			order_by="creation desc",
			limit=STORED_CARD_LIMIT,
		)
		return [{"card": row["name"]} for row in rows]

	def delete(self, team: str, card: str) -> dict:
		row = None
		if isinstance(card, str) and card:
			row = frappe.db.get_value(
				STORED_CARD_DOCTYPE,
				{"name": card, "team": team},
				["name", "card_user_key", "card_token"],
				as_dict=True,
			)
		if not row:
			frappe.throw(
				frappe._("This stored card cannot be removed.", context="press_tr"),
				frappe.PermissionError,
			)
		self._gateway.delete_card(
			conversation_id=row["name"],
			card_user_key=row["card_user_key"],
			card_token=row["card_token"],
		)
		# ignore-permissions: team_admin verified the team owner or admin, and the lookup above matched row.team == team before iyzico deleted the card.
		frappe.delete_doc(
			STORED_CARD_DOCTYPE, row["name"], ignore_permissions=True, delete_permanently=True
		)
		frappe.db.commit()
		return {"card": row["name"], "deleted": True}


class InstallmentOptions:
	"""CC-P209: asks iyzico for the installment terms of one price and one card prefix.

	Only the first six digits of the card leave Press. When iyzico fails or its answer cannot be
	read, the error goes to the "Error Log" and the single installment of the whole price returns.
	"""

	ERROR_TITLE = "iyzico installment lookup failed"

	def __init__(self, caller=call_iyzico):
		self._call = caller

	def for_price(self, card_prefix: str, price: Decimal) -> dict:
		if not isinstance(card_prefix, str) or not CARD_PREFIX.fullmatch(card_prefix):
			raise PaymentMismatchError(
				frappe._("Enter the first six digits of the card.", context="press_tr")
			)
		price = money(price)
		conversation_id = str(uuid.uuid4())
		try:
			answer = self._call(
				INSTALLMENT_PATH,
				{
					"locale": "en",
					"conversationId": conversation_id,
					"binNumber": card_prefix,
					"price": str(price),
				},
			)
			installments = self.read_answer(answer, conversation_id)
		except (IyzicoUnavailableError, PaymentMismatchError):
			frappe.log_error(title=self.ERROR_TITLE, message=conversation_id)
			return {"installments": [self.single(price)], "fallback": True}
		return {"installments": installments, "fallback": False}

	@staticmethod
	def single(price: Decimal) -> dict:
		return {"installment_count": 1, "total_amount": str(price), "monthly_amount": str(price)}

	@staticmethod
	def read_answer(answer: dict, conversation_id: str) -> list[dict]:
		"""The installment terms of iyzico's answer, one per count. A broken answer raises."""
		refused = PaymentMismatchError(
			frappe._("The installment answer does not match this request.", context="press_tr")
		)
		if answer.get("conversationId") not in (None, conversation_id):
			raise refused
		details = answer.get("installmentDetails")
		if not isinstance(details, list) or not details or not isinstance(details[0], dict):
			raise refused
		prices = details[0].get("installmentPrices")
		if not isinstance(prices, list) or not prices:
			raise refused
		installments = {}
		for row in prices:
			if not isinstance(row, dict):
				raise refused
			count = row.get("installmentNumber")
			if isinstance(count, bool) or not isinstance(count, int) or count < 1:
				raise refused
			total = money(row.get("totalPrice"))
			monthly = money(row.get("installmentPrice"))
			if total <= 0 or monthly <= 0:
				raise refused
			installments[count] = {
				"installment_count": count,
				"total_amount": str(total),
				"monthly_amount": str(monthly),
			}
		return [installments[count] for count in sorted(installments)]


def find_payment(filters):
	# list-limit: the filters name one payment. More than one row is not expected.
	names = frappe.get_all(PAYMENT_DOCTYPE, filters=filters, pluck="name")
	return names[0] if names else None


def checkout_form(name):
	return {
		"conversation_id": name,
		"token": frappe.db.get_value(PAYMENT_DOCTYPE, name, "token"),
		"payment_page_url": frappe.db.get_value(PAYMENT_DOCTYPE, name, "payment_page_url"),
		"status": frappe.db.get_value(PAYMENT_DOCTYPE, name, "status"),
	}


def start_checkout(
	team,
	idempotency_key,
	amount,
	details=None,
	plan=None,
	store_card=True,
	cards: StoredCards | None = None,
	*,
	terms_accepted=False,
	marketing_consent=None,
):
	"""Open or reuse the payment record of this team and key, then return its iyzico form.

	``details`` carries the iyzico buyer, address, basket and callback fields of the caller.
	``plan`` names the press_tr plan this payment buys. Only a paid self service plan is allowed.
	The caller gives the plan price in Turkish lira as ``amount``.

	CC-P214: ``terms_accepted`` must be ``True``: the person ticked the box of the distance sales
	contract, the preliminary information form and the privacy notice. ``marketing_consent`` is the
	separate marketing box. Without the acceptance no record is written and iyzico is not called.
	The acceptance is written to the team record in the same commit as the payment record.
	``store_card`` opens the form with iyzico's card storage option when True (CC-P206).
	"""
	if not isinstance(idempotency_key, str) or not IDEMPOTENCY_KEY.fullmatch(idempotency_key):
		raise IdempotencyKeyMissingError(
			frappe._("Something went wrong. Reload the page.", context="press_tr")
		)
	if not isinstance(store_card, bool):
		raise PaymentMismatchError(frappe._("The payment details are not valid.", context="press_tr"))
	if isinstance(details, dict) and FORBIDDEN_CARD_FIELDS.intersection(details):
		raise PaymentMismatchError(frappe._("The payment details are not valid.", context="press_tr"))
	amount = money(amount)
	if plan is not None and plan not in plans.plan_names(self_service=True, trial=False):
		raise PaymentMismatchError(frappe._("This plan cannot be paid online.", context="press_tr"))
	accepted = terms.acceptance(terms.PAYMENT_TEXTS, terms_accepted, marketing_consent)
	BillingAddress(frappe.db).require_for_checkout(team)
	filters = {"team": team, "idempotency_key": idempotency_key}
	name = find_payment(filters)
	inserted = None
	if name is None:
		try:
			terms.save(team, accepted)
			# ignore-permissions: server side caller gives the team and the amount; the user picks no document.
			record = frappe.get_doc(
				{
					"doctype": PAYMENT_DOCTYPE,
					"team": team,
					"idempotency_key": idempotency_key,
					"amount": amount,
					"currency": CURRENCY,
					"plan": plan,
					"store_card": int(store_card),
					"status": "Pending",
					"form_claim_until": NO_CLAIM,
				}
			).insert(ignore_permissions=True)
			name = inserted = record.name
			# The record and the acceptance are kept before iyzico is called. No transaction stays open over the call.
			frappe.db.commit()
		except frappe.DuplicateEntryError:
			# Another tab inserted the same key first. Use its record.
			frappe.db.rollback()
			name = find_payment(filters)
			# The rollback removed the acceptance too. It is written again below.
	if inserted is None:
		# A retry with the same key writes the acceptance of this request. A refused retry below is
		# rolled back by Frappe, a form request commits it with its claim.
		terms.save(team, accepted)
	stored_plan = frappe.db.get_value(PAYMENT_DOCTYPE, name, "plan") or None
	stored_flag = frappe.db.get_value(PAYMENT_DOCTYPE, name, "store_card")
	expected_store = True if stored_flag is None else bool(stored_flag)
	if (
		money(frappe.db.get_value(PAYMENT_DOCTYPE, name, "amount")) != amount
		or stored_plan != plan
		or expected_store != store_card
	):
		raise IdempotencyKeyReusedError(
			frappe._(
				"This action was sent with different details. Reload the page and try again.",
				context="press_tr",
			)
		)
	if frappe.db.get_value(PAYMENT_DOCTYPE, name, "token"):
		return checkout_form(name)
	card_store = StoredCards() if cards is None else cards
	existing_user_key = card_store.user_key(team) if store_card else None
	# No token: this is the first call or its answer was lost. Ask with the same conversationId,
	# but only with the form claim. Without it another request is asking iyzico right now.
	claim = take_form_claim(name)
	try:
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
				"registerCard": 1 if store_card else 0,
				**({"cardUserKey": existing_user_key} if existing_user_key else {}),
				**({"basketItems": plan_basket(plan, amount)} if plan else {}),
			},
		)
		if answer.get("conversationId") != name or not answer.get("token"):
			raise PaymentMismatchError(
				frappe._("The payment answer does not match this payment.", context="press_tr")
			)
	except Exception:
		release_form_claim(name, claim)
		raise
	# Only the claim holder writes, and only while the record has no token.
	frappe.db.set_value(
		PAYMENT_DOCTYPE,
		{"name": name, "form_claim": claim, "token": ["is", "not set"]},
		{"token": answer["token"], "payment_page_url": answer.get("paymentPageUrl")},
	)
	frappe.db.commit()
	return checkout_form(name)


def plan_basket(plan, amount):
	"""The iyzico basket of a plan payment: the plan is the only item and carries the whole price."""
	return [
		{
			"id": plan,
			"name": plan,
			"category1": "Subscription",
			"itemType": "VIRTUAL",
			"price": str(amount),
		}
	]


def answer_matches_plan(payment_answer, name, plan):
	"""True when iyzico's answer is for this basket and holds only this plan."""
	items = payment_answer.get("itemTransactions")
	if payment_answer.get("basketId") != name or not isinstance(items, list):
		return False
	return [line.get("itemId") if isinstance(line, dict) else None for line in items] == [plan]


def activate_period(payment, payment_id):
	"""Write the one plan period of this payment and open the team's right to the plan.

	The caller holds the payment lock and commits. Returns the right that the tenant now sees.
	"""
	start = frappe.utils.getdate()
	end = frappe.utils.add_days(frappe.utils.add_months(start, PERIOD_MONTHS), -1)
	# ignore-permissions: runs in settle_payment or PaymentService.apply after the provider's own answer matched amount, currency and plan.
	frappe.get_doc(
		{
			"doctype": PERIOD_DOCTYPE,
			"team": payment.team,
			"plan": payment.plan,
			"payment_record": payment.name,
			"payment_id": payment_id,
			"period_start": start,
			"period_end": end,
		}
	).insert(ignore_permissions=True)
	return entitlement.grant(payment.team, payment.plan, end)


def take_form_claim(name):
	"""Give the right to ask iyzico for the form to one request. One UPDATE statement decides.

	The row lock of the UPDATE makes a second request wait for the first commit. The second
	request then sees the new claim time and updates nothing.
	"""
	claim = secrets.token_hex(16)
	now = frappe.utils.now_datetime()
	frappe.db.set_value(
		PAYMENT_DOCTYPE,
		{"name": name, "token": ["is", "not set"], "form_claim_until": ["<", now]},
		{"form_claim": claim, "form_claim_until": now + timedelta(seconds=FORM_CLAIM_SECONDS)},
		update_modified=False,
	)
	taken = frappe.db.get_value(PAYMENT_DOCTYPE, name, "form_claim") == claim
	frappe.db.commit()
	if not taken:
		raise CheckoutInProgressError(
			frappe._("The payment form is opening. Try again in a moment.", context="press_tr")
		)
	return claim


def release_form_claim(name, claim):
	"""Free the claim after a failed form request, so the next request may try at once."""
	frappe.db.rollback()
	frappe.db.set_value(
		PAYMENT_DOCTYPE,
		{"name": name, "form_claim": claim},
		{"form_claim": None, "form_claim_until": NO_CLAIM},
		update_modified=False,
	)
	frappe.db.commit()


def expected_signature(body, secret_key):
	message = secret_key + "".join(body[field] for field in SIGNED_FIELDS)
	return hmac.new(secret_key.encode(), message.encode(), hashlib.sha256).hexdigest()


def read_notification(raw, signature):
	"""Return the notification body only when its signature is right."""
	_api_key, secret_key, _base_url = settings()
	try:
		body = json.loads(raw)
	except (ValueError, TypeError):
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
		# ignore-permissions: runs only after read_notification verified the iyzico signature; the caller has no session.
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


def send_receipt(user, amount, plan=None, currency=CURRENCY):
	"""Queue the receipt. A plan payment calls it only after its right is open (CC-P174).

	CC-P357: a Paddle payment is in US dollars. Paddle sends its own invoice with the tax.
	"""
	if plan and currency != CURRENCY:
		subject = frappe._("Your plan is active", context="press_tr")
		message = frappe._(
			"We received your payment of {0} {1}. Your plan is active for one month.", context="press_tr"
		).format(amount, currency)
	elif plan:
		subject = frappe._("Your plan is active", context="press_tr")
		message = frappe._(
			"We received your payment of {0} TRY. Your plan is active for one month.", context="press_tr"
		).format(amount)
	else:
		subject = frappe._("Payment received", context="press_tr")
		message = frappe._(
			"We received your payment of {0} TRY. The credit is in your account.", context="press_tr"
		).format(amount)
	frappe.sendmail(recipients=[user], subject=subject, message=message)


def settle_payment(token, conversation_id, reference=None, cards: StoredCards | None = None):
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
				# ignore-permissions: the locked record is marked Failed only after iyzico's own server side answer said FAILURE.
				payment.save(ignore_permissions=True)
			mark_processed(reference)
			frappe.db.commit()
			return "not-paid"
		paid = money(payment_answer.get("paidPrice"))
		plan = payment.get("plan")
		if (
			paid != money(payment.amount)
			or payment_answer.get("currency") != CURRENCY
			or (plan and not answer_matches_plan(payment_answer, name, plan))
		):
			frappe.log_error(title=frappe._("iyzico payment amount mismatch", context="press_tr"), message=name)
			payment.status = "Review"
			# ignore-permissions: the locked record moves to Review after iyzico's server side answer had another amount or currency.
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
		# ignore-permissions: the locked record is settled only after iyzico's server side answer said SUCCESS with the expected amount.
		payment.save(ignore_permissions=True)
		if plan:
			try:
				activate_period(payment, payment_answer.get("paymentId"))
			except Exception as error:
				# CC-P174: no right, no charge. The payment stays open for the next notice.
				frappe.db.rollback()
				frappe.log_error(
					title=frappe._("Plan right could not be opened", context="press_tr"),
					message=name,
					reference_doctype=PAYMENT_DOCTYPE,
					reference_name=name,
				)
				frappe.db.commit()
				if isinstance(error, entitlement.EntitlementError):
					raise
				raise entitlement.EntitlementError(
					frappe._("The plan could not be opened. Try again in a moment.", context="press_tr")
				) from error
		else:
			frappe.get_doc("Team", payment.team).allocate_credit_amount(
				paid, source=CREDIT_SOURCE, remark=f"iyzico {name}"
			)
		card_user_key = payment_answer.get("cardUserKey")
		card_token = payment_answer.get("cardToken")
		if (
			payment.get("store_card") != 0
			and isinstance(card_user_key, str)
			and card_user_key.strip()
			and isinstance(card_token, str)
			and card_token.strip()
		):
			card_store = StoredCards() if cards is None else cards
			card_store.store(payment.team, card_user_key.strip(), card_token.strip())
		mark_processed(reference)
		# The Email Queue record is part of this transaction. A rollback removes it with the charge.
		send_receipt(frappe.db.get_value("Team", payment.team, "user"), paid, plan)
		if not plan:
			# CC-38: the credit settles the waiting period only after the charge is committed.
			frappe.enqueue(FINALIZE_UNPAID_JOB, team=payment.team, enqueue_after_commit=True)
		frappe.db.commit()
		return "charged"
	except Exception:
		frappe.db.rollback()
		raise


def reconcile_payments(older_than_minutes=RECONCILE_AFTER_MINUTES):
	"""CC-P205: compare the waiting payments with iyzico and settle them. An operator starts it.

	The return value lists the record names: ``settled`` became or already were "SUCCESS",
	``failed`` turned "Failed", ``pending`` still wait and ``review`` need an operator.
	CC-P357: a payment of another provider, for example Paddle, is never sent to iyzico. Its own
	provider answers through ``PaymentService.confirm``.
	"""
	cutoff = frappe.utils.now_datetime() - timedelta(minutes=older_than_minutes)
	report = {"settled": [], "failed": [], "pending": [], "review": []}
	# list-limit: one run reads one batch. The operator runs it again for the rest.
	waiting = frappe.get_all(
		PAYMENT_DOCTYPE,
		filters={"status": "Pending", "token": ["is", "set"], "creation": ["<", cutoff]},
		fields=["name", "token", "provider"],
		order_by="creation asc",
		limit=RECONCILE_BATCH,
	)
	for row in waiting:
		if row.get("provider") not in (None, "", "iyzico"):
			report[confirm_with_provider(row["name"])].append(row["name"])
			continue
		try:
			transition = settle_payment(row["token"], row["name"])
		except frappe.ValidationError:
			# iyzico did not answer, answered for another form or the plan right did not open
			# (settle_payment logged it). The record waits for the next run.
			report["pending"].append(row["name"])
			continue
		except Exception:
			# One broken record must not stop the run. settle_payment rolled it back.
			frappe.log_error(
				title=frappe._("Payment reconciliation failed", context="press_tr"),
				reference_doctype=PAYMENT_DOCTYPE,
				reference_name=row["name"],
			)
			report["review"].append(row["name"])
			continue
		if transition in ("charged", "settled"):
			report["settled"].append(row["name"])
		elif transition == "review":
			report["review"].append(row["name"])
		elif frappe.db.get_value(PAYMENT_DOCTYPE, row["name"], "status") == "Failed":
			report["failed"].append(row["name"])
		else:
			report["pending"].append(row["name"])
	report["review"].extend(review_second_payments(cutoff))
	return report


def confirm_with_provider(name) -> str:
	"""Settle one payment of another provider. Return the report list of its result."""
	from press_tr.payment_providers import PaymentService

	try:
		status = PaymentService.default().confirm(name)
	except frappe.ValidationError:
		# The provider did not answer, answered for another payment or is not set up. It waits.
		return "pending"
	except Exception:
		# One broken record must not stop the run. confirm rolled it back; an operator checks it.
		frappe.log_error(
			title=frappe._("Payment reconciliation failed", context="press_tr"),
			reference_doctype=PAYMENT_DOCTYPE,
			reference_name=name,
		)
		return "review"
	return {"SUCCESS": "settled", "Failed": "failed", "Review": "review"}.get(status, "pending")


def review_second_payments(cutoff):
	"""Find paid forms of a conversationId whose record holds another form, and put them in Review."""
	found = []
	# list-limit: one run reads one batch of open notifications. The operator runs it again.
	notices = frappe.get_all(
		WEBHOOK_DOCTYPE,
		filters={"processed": 0, "creation": ["<", cutoff]},
		fields=["name", "token", "conversation_id"],
		order_by="creation asc",
		limit=RECONCILE_BATCH,
	)
	for notice in notices:
		name, token = notice.get("conversation_id"), notice.get("token")
		stored_token = frappe.db.get_value(PAYMENT_DOCTYPE, name, "token") if name else None
		if not token or not stored_token or token == stored_token or find_payment({"token": token}):
			# A notification of the stored form settles with the record. Others name no payment.
			continue
		try:
			answer = call_iyzico(RETRIEVE_PATH, {"locale": "en", "conversationId": name, "token": token})
		except IyzicoUnavailableError:
			continue
		if answer.get("token") != token or answer.get("conversationId") != name:
			continue
		if answer.get("paymentStatus") != "SUCCESS":
			if answer.get("paymentStatus") == "FAILURE":
				mark_processed(notice["name"])
				frappe.db.commit()
			continue
		found.append(open_second_payment(name, token, answer, notice["name"]))
	return [record for record in found if record]


def open_second_payment(name, token, answer, reference):
	"""Write the "Review" record of a second paid form, tell the operators and commit once."""
	first = frappe.get_doc(PAYMENT_DOCTYPE, name)
	try:
		# ignore-permissions: runs only after iyzico's own server side answer said this other form of the conversationId was paid.
		record = frappe.get_doc(
			{
				"doctype": PAYMENT_DOCTYPE,
				"team": first.team,
				# The key is unique with the team. One form token always gives the same key.
				"idempotency_key": str(uuid.uuid5(uuid.NAMESPACE_URL, f"iyzico-second-payment:{token}")),
				"amount": money(answer.get("paidPrice")),
				"currency": answer.get("currency") or CURRENCY,
				"plan": first.get("plan"),
				"status": "Review",
				"token": token,
				"payment_id": answer.get("paymentId"),
				"duplicate_of": name,
				"form_claim_until": NO_CLAIM,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# Another run wrote the same form first.
		frappe.db.rollback()
		return None
	mark_processed(reference)
	frappe.log_error(title=frappe._("iyzico second successful payment", context="press_tr"), message=f"{record.name} {name}")
	notify_operators(record.name, name)
	frappe.db.commit()
	return record.name


def notify_operators(record, first):
	"""Write one "Notification Log" for every operator. The caller commits."""
	subject = frappe._(
		"A second card payment came for payment {0}. Check payment {1} and refund it.", context="press_tr"
	).format(first, record)
	# list-limit: the operators of one Press site are a few people.
	users = frappe.get_all(
		"Has Role", filters={"role": OPERATOR_ROLE, "parenttype": "User"}, pluck="parent"
	)
	for user in sorted(set(users) - {"Guest"}):
		# ignore-permissions: a server side alert to the operators about a payment they must refund.
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"subject": subject,
				"document_type": PAYMENT_DOCTYPE,
				"document_name": record,
			}
		).insert(ignore_permissions=True)
