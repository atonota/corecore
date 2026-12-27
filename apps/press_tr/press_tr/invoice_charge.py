# SPDX-License-Identifier: AGPL-3.0
"""CC-P207 (G-20): Press collects a "Card" invoice of an iyzico team from the team's stored card.

Press's ``Invoice.finalize_invoice`` calls ``create_stripe_invoice`` for every "Card" invoice with
an amount due. ``InvoiceCardCharge`` extends the "Invoice" class through ``extend_doctype_class``.
For a team whose provider is "iyzico" it charges the stored card instead. Other teams keep the
Stripe step of Press.

- One "PTR Iyzico Payment Record" is committed before iyzico is called. Its key is the invoice
  name and the attempt number, unique per team, so two runs of the same attempt charge once.
- iyzico accepts: the record turns "SUCCESS" and is committed at once. The invoice gets "Paid" and
  its payment fields. Press then submits it in the same ``finalize_invoice`` call.
- iyzico declines: the record turns "Failed" and the team gets a warning e-mail. The invoice stays
  "Unpaid". Press's own daily ``finalize_unpaid_card_invoices`` job tries again with a new attempt.
- The answer is lost: the record stays "Pending" and no new attempt starts. Reconciliation decides.
"""

from decimal import Decimal

import frappe
from frappe import _

from press_tr import iyzico

PROVIDER = "iyzico"
CHARGE_PATH = "/payment/auth"
INVOICE_KEY_PREFIX = "invoice"
# iyzico requires a buyer identity number. Press keeps none, so the documented placeholder goes.
UNKNOWN_IDENTITY_NUMBER = "11111111111"
SERVER_IP = "127.0.0.1"


def uses_iyzico(team) -> bool:
	return frappe.db.get_value("Team", team, iyzico.TEAM_PROVIDER_FIELD) == PROVIDER


class StoredCardCharge:
	"""Charges one invoice from the team's newest stored iyzico card, once per attempt."""

	def __init__(self, cards: iyzico.StoredCards | None = None, sender=None):
		self._cards = iyzico.StoredCards() if cards is None else cards
		self._send = iyzico.send_iyzico if sender is None else sender

	def collect(self, invoice) -> str:
		settled = self.settled_record(invoice.name)
		if settled:
			mark_paid(invoice, settled)
			return "paid"
		if self.open_attempt(invoice.name):
			frappe.log_error(title=_("iyzico invoice charge has no answer", context="press_tr"), message=invoice.name)
			return "pending"
		card = self.card(invoice.team)
		if card is None or invoice.currency != iyzico.CURRENCY:
			frappe.log_error(title=_("iyzico invoice cannot be charged", context="press_tr"), message=invoice.name)
			return "not-charged"
		record = self.open_record(invoice)
		if record is None:
			return "pending"
		return self.charge(invoice, record, card)

	def settled_record(self, invoice_name):
		return frappe.db.get_value(
			iyzico.PAYMENT_DOCTYPE,
			{"invoice": invoice_name, "status": "SUCCESS"},
			["name", "payment_id", *iyzico.SA11_FIELDS],
			as_dict=True,
		)

	def open_attempt(self, invoice_name) -> bool:
		return bool(
			frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, {"invoice": invoice_name, "status": "Pending"}, "name")
		)

	def card(self, team):
		rows = frappe.get_all(
			iyzico.STORED_CARD_DOCTYPE,
			filters={"team": team},
			fields=["card_user_key", "card_token"],
			order_by="creation desc",
			limit=1,
		)
		return rows[0] if rows else None

	def open_record(self, invoice):
		# list-limit: one row per charge attempt of one invoice. Press retries a few times at most.
		attempts = frappe.get_all(iyzico.PAYMENT_DOCTYPE, filters={"invoice": invoice.name}, pluck="name")
		key = f"{INVOICE_KEY_PREFIX}:{invoice.name}:{len(attempts) + 1}"
		try:
			# ignore-permissions: Press's finalize_invoice runs this for the invoice's own team and amount.
			record = frappe.get_doc(
				{
					"doctype": iyzico.PAYMENT_DOCTYPE,
					"team": invoice.team,
					"idempotency_key": key,
					"invoice": invoice.name,
					"amount": iyzico.money(invoice.amount_due_with_tax),
					"currency": iyzico.CURRENCY,
					"store_card": 0,
					"status": "Pending",
					"form_claim_until": iyzico.NO_CLAIM,
				}
			).insert(ignore_permissions=True)
		except frappe.DuplicateEntryError:
			# Another run opened the same attempt first. That run makes the charge.
			frappe.db.rollback()
			return None
		# The attempt is kept before iyzico is called. No transaction stays open over the call.
		frappe.db.commit()
		return record

	def charge(self, invoice, record, card) -> str:
		amount = iyzico.money(record.amount)
		status_code, answer = self._send(CHARGE_PATH, charge_body(invoice, record.name, amount, card))
		if status_code == 200 and isinstance(answer, dict) and answer.get("status") == "failure":
			self.decline(invoice, record)
			return "declined"
		if (
			status_code != 200
			or not isinstance(answer, dict)
			or answer.get("status") != "success"
			or answer.get("conversationId") != record.name
			or iyzico.money(answer.get("paidPrice")) != amount
			or answer.get("currency") != iyzico.CURRENCY
		):
			frappe.log_error(title=_("iyzico invoice charge answer is not clear", context="press_tr"), message=record.name)
			return "pending"
		mark_paid(invoice, self.settle(record, answer, amount))
		return "paid"

	def settle(self, record, answer, amount):
		fee = iyzico.money(answer.get("iyziCommissionRateAmount") or 0) + iyzico.money(
			answer.get("iyziCommissionFee") or 0
		)
		values = {
			"transaction_amount": amount,
			"transaction_fee": fee,
			"transaction_net": amount - fee,
			"exchange_rate": Decimal(1),
			"amount_paid": amount,
			"payment_id": answer.get("paymentId"),
			"status": "SUCCESS",
		}
		frappe.db.set_value(iyzico.PAYMENT_DOCTYPE, record.name, values)
		# The charge is kept even if a later Press step fails. The next run then only marks it paid.
		frappe.db.commit()
		return values

	def decline(self, invoice, record):
		frappe.db.set_value(iyzico.PAYMENT_DOCTYPE, record.name, "status", "Failed")
		invoice.payment_attempt_count = (invoice.get("payment_attempt_count") or 0) + 1
		invoice.payment_attempt_date = frappe.utils.today()
		# ignore-permissions: Press's finalize_invoice saves its own invoice the same way.
		invoice.save(ignore_permissions=True)
		# The decline is kept first, so a failing e-mail cannot block Press's next attempt.
		frappe.db.commit()
		send_decline_email(invoice)
		frappe.db.commit()


def mark_paid(invoice, values):
	invoice.status = "Paid"
	invoice.payment_date = frappe.utils.today()
	for field in iyzico.SA11_FIELDS:
		setattr(invoice, field, values[field])


def send_decline_email(invoice):
	user = frappe.db.get_value("Team", invoice.team, "user")
	frappe.sendmail(
		recipients=[user],
		subject=_("Your card payment did not go through", context="press_tr"),
		message=_(
			"We could not take {0} TRY from your saved card for invoice {1}. We will try again. You can also pay from the billing page.",
			context="press_tr",
		).format(iyzico.money(invoice.amount_due_with_tax), invoice.name),
	)


def charge_body(invoice, conversation_id, amount, card) -> dict:
	buyer = invoice_buyer(invoice.team)
	return {
		"locale": "en",
		"conversationId": conversation_id,
		"price": str(amount),
		"paidPrice": str(amount),
		"currency": iyzico.CURRENCY,
		"installment": 1,
		"basketId": invoice.name,
		"paymentChannel": "WEB",
		"paymentGroup": "SUBSCRIPTION",
		"paymentCard": {"cardUserKey": card["card_user_key"], "cardToken": card["card_token"]},
		"buyer": buyer,
		"billingAddress": {
			"contactName": f"{buyer['name']} {buyer['surname']}",
			"city": buyer["city"],
			"country": buyer["country"],
			"address": buyer["registrationAddress"],
		},
		"basketItems": [
			{
				"id": invoice.name,
				"name": invoice.name,
				"category1": "Subscription",
				"itemType": "VIRTUAL",
				"price": str(amount),
			}
		],
	}


def invoice_buyer(team) -> dict:
	row = frappe.db.get_value("Team", team, ["user", "billing_name", "billing_address", "country"], as_dict=True)
	address = {}
	if row.get("billing_address"):
		address = (
			frappe.db.get_value(
				"Address", row["billing_address"], ["address_line1", "city", "country"], as_dict=True
			)
			or {}
		)
	name, _space, surname = (row.get("billing_name") or row["user"]).partition(" ")
	return {
		"id": team,
		"name": name,
		"surname": surname or name,
		"identityNumber": UNKNOWN_IDENTITY_NUMBER,
		"email": row["user"],
		"registrationAddress": address.get("address_line1") or "-",
		"city": address.get("city") or "-",
		"country": address.get("country") or row.get("country") or "Turkey",
		"ip": SERVER_IP,
	}


class InvoiceCardCharge:
	def finalize_invoice(self):
		# A paid and submitted iyzico invoice is never finalized or charged again.
		if self.status == "Paid" and self.docstatus == 1 and uses_iyzico(self.team):
			return
		super().finalize_invoice()

	def create_stripe_invoice(self):
		if not uses_iyzico(self.team):
			return super().create_stripe_invoice()
		if self.amount_due_with_tax <= 0:
			return None
		return StoredCardCharge().collect(self)
