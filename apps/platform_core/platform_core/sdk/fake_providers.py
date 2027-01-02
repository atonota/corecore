# SPDX-License-Identifier: MIT
"""Sample providers for every locale provider kind (CC-P274).

They stand in for real services in tests and on trial sites. They never call the network and
never hold a secret. Each provider records its calls in `calls` and answers with a fixed receipt.
No app registers them in production. A trial site lists them in its own app's
`locale_providers` hook.
"""

from __future__ import annotations

from platform_core.sdk import locale_providers as base


class _Recorder:
	def __init__(self, entry, region):
		super().__init__(entry, region)
		self.calls: list[tuple] = []

	def _record(self, action: str, *args) -> dict:
		self.calls.append((action, *args))
		return {
			"provider": self.name,
			"region": self.region,
			"status": "accepted",
			"reference": f"sample-{self.name}-{len(self.calls)}",
		}


class FakeESignature(_Recorder, base.ESignatureProvider):
	def sign(self, document: bytes, signer: str) -> dict:
		return self._record("sign", len(document), signer)


class FakeShipping(_Recorder, base.ShippingProvider):
	def create_shipment(self, reference: str, address: str) -> dict:
		return self._record("create_shipment", reference, address)


class FakeAccounting(_Recorder, base.AccountingProvider):
	def post_entry(self, entry: dict) -> dict:
		return self._record("post_entry", dict(entry))


class FakeMessaging(_Recorder, base.MessagingProvider):
	@property
	def sent(self) -> list[tuple[str, str]]:
		return [(recipient, text) for action, recipient, text in self.calls if action == "send"]

	def send(self, recipient: str, text: str) -> dict:
		return self._record("send", recipient, text)


class FakeNationalIdentity(_Recorder, base.NationalIdentityProvider):
	def verify(self, identifier: str, full_name: str) -> dict:
		return self._record("verify", identifier, full_name)


class FakeMaps(_Recorder, base.MapsProvider):
	def geocode(self, address: str) -> dict:
		return {**self._record("geocode", address), "latitude": 0.0, "longitude": 0.0}


class _PaymentLedger(dict):
	"""Payments of every sample payment provider, by payment id, and the calls that reached them."""

	def __init__(self):
		super().__init__()
		self.calls: list[tuple] = []

	def clear(self) -> None:
		super().clear()
		self.calls.clear()


class FakePayment(base.PaymentProvider):
	"""Sample payment provider (CC-P419). It keeps its payments in one shared ledger.

	A new provider object is built for every call, so the ledger lives on the class. It opens one
	payment per provider and idempotency key, like a real provider does. The payment address points
	at a reserved `.invalid` host, so nothing can follow it.
	"""

	ledger = _PaymentLedger()
	# Extra fields put into every `start_payment` answer. Tests use it to play a provider that
	# answers more than it should.
	extra_answer: dict = {}

	def __init__(self, entry, region):
		super().__init__(entry, region)
		self.calls = self.ledger.calls

	@classmethod
	def ledger_calls(cls) -> list[tuple]:
		return list(cls.ledger.calls)

	def _find(self, idempotency_key: str):
		for payment_id, payment in self.ledger.items():
			if payment["provider"] == self.name and payment["idempotency_key"] == idempotency_key:
				return payment_id, payment
		return None, None

	def start_payment(self, *, idempotency_key, amount, currency, reference, return_url, metadata) -> dict:
		payment_id, payment = self._find(idempotency_key)
		if payment is None:
			self.ledger.calls.append(("start_payment", self.name, idempotency_key, amount, currency))
			payment_id = f"sample-{self.name}-{len(self.ledger) + 1}"
			payment = {
				"provider": self.name,
				"idempotency_key": idempotency_key,
				"amount": amount,
				"currency": currency,
				"reference": reference,
				"return_url": return_url,
				"status": "pending",
				"refunds": {},
			}
			self.ledger[payment_id] = payment
		return {
			**self.extra_answer,
			"payment_id": payment_id,
			"payment_url": f"https://payments.example.invalid/{self.name}/{payment_id}",
			"status": payment["status"],
		}

	def payment_status(self, payment_id: str) -> dict:
		self.ledger.calls.append(("payment_status", self.name, payment_id))
		return {"payment_id": payment_id, "status": self.ledger[payment_id]["status"]}

	def refund(self, payment_id, *, amount, currency, idempotency_key) -> dict:
		from decimal import Decimal

		payment = self.ledger[payment_id]
		if idempotency_key not in payment["refunds"]:
			self.ledger.calls.append(("refund", self.name, payment_id, amount, idempotency_key))
			if payment["status"] not in ("paid", "partially_refunded") or currency != payment["currency"]:
				return {"payment_id": payment_id, "status": "failed"}
			payment["refunds"][idempotency_key] = amount
			returned = sum(Decimal(refunded) for refunded in payment["refunds"].values())
			payment["status"] = "refunded" if returned >= Decimal(payment["amount"]) else "partially_refunded"
		return {"payment_id": payment_id, "status": payment["status"]}


class FakeTax(base.TaxProvider):
	"""Sample tax provider (CC-P421). It holds no rate: the trial site's own config lists fictional
	rules under `sample_tax_rules`. A site without that setting gets no rule table at all."""

	def rules(self) -> dict | None:
		import frappe

		rules = frappe.conf.get("sample_tax_rules")
		return rules if isinstance(rules, dict) and rules else None


class FakeEInvoice(base.EInvoiceProvider):
	"""Sample e-invoice provider (CC-P420). It offers neither cancel nor return.

	A new provider object is built for every call, so the issued documents live on the class.
	"""

	documents: dict[str, dict] = {}

	def find_invoice(self, invoice_key: str) -> dict | None:
		for tracking_id, issued in self.documents.items():
			if issued["provider"] == self.name and issued["invoice_key"] == invoice_key:
				return {"tracking_id": tracking_id, "status": issued["status"]}
		return None

	def issue_invoice(self, *, invoice_key: str, document: dict) -> dict:
		import json

		tracking_id = f"sample-{self.name}-{len(self.documents) + 1}"
		body = json.dumps(document, sort_keys=True)
		self.documents[tracking_id] = {"provider": self.name, "invoice_key": invoice_key, "status": "sent", "body": body}
		return {"tracking_id": tracking_id, "status": "sent"}

	def invoice_status(self, tracking_id: str) -> dict:
		return {"tracking_id": tracking_id, "status": self.documents[tracking_id]["status"]}

	def download_invoice(self, tracking_id: str) -> dict:
		from html import escape

		content = f"<SampleInvoice>{escape(self.documents[tracking_id]['body'])}</SampleInvoice>"
		return {"tracking_id": tracking_id, "content_type": "application/xml", "content": content.encode()}


class FakeCancellingEInvoice(FakeEInvoice):
	"""Sample e-invoice provider of a country whose provider can cancel a sent invoice."""

	OPTIONAL_ACTIONS = frozenset({"cancel"})

	def cancel(self, tracking_id: str, *, reason: str) -> dict:
		self.documents[tracking_id]["status"] = "cancelled"
		return self.invoice_status(tracking_id)


class FakeCart:
	"""Sample webshop cart provider (CC-P785). It prices every line at a fixed server price.

	A new provider object is built for every call, so carts and orders live on the class.
	"""

	PRICE = "10.00"
	customers: dict[str, str] = {}
	carts: dict[str, dict] = {}
	orders: dict[str, dict] = {}
	calls: list[tuple] = []

	@classmethod
	def reset(cls) -> None:
		for store in (cls.customers, cls.carts, cls.orders, cls.calls):
			store.clear()

	def customer_for_user(self, user: str) -> str | None:
		return self.customers.get(user)

	def get_cart(self, cart_id: str):
		from platform_core.sdk.cart import Cart, CartLine

		cart = self.carts.get(cart_id)
		if cart is None:
			return None
		lines = tuple(CartLine(code, qty, self.PRICE) for code, qty in sorted(cart["lines"].items()))
		return Cart(cart_id, cart["customer"], lines)

	def update_line(self, cart_id: str, item_code: str, qty: str):
		self.calls.append(("update_line", cart_id, item_code, qty))
		self.carts[cart_id]["lines"][item_code] = qty
		return self.get_cart(cart_id)

	def place_order(self, cart_id: str, idempotency_key: str):
		from platform_core.sdk.cart import OrderReceipt

		order = self.orders.get(idempotency_key)
		if order is None:
			self.calls.append(("place_order", cart_id, idempotency_key))
			order = {"name": f"sample-order-{len(self.orders) + 1}", "cart_id": cart_id}
			self.orders[idempotency_key] = order
			return OrderReceipt(order["name"], cart_id, idempotency_key)
		return OrderReceipt(order["name"], order["cart_id"], idempotency_key, replayed=True)
