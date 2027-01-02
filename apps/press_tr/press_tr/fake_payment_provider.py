# SPDX-License-Identifier: AGPL-3.0
"""CC-P290: a fake payment provider for tests and test sites.

A test site writes this class into the ``payment_providers`` site setting, for example
``{"iyzico": "press_tr.fake_payment_provider.FakePaymentProvider"}``. The provider never calls a
payment company. It keeps the state that a test reports in the cache.

The fake provider gives a plan without money. It works only when the ``allow_tests`` site setting
is on. On any other site it refuses with ``PaymentProviderUnavailableError``.

``report_payment`` is the provider notice of a test: it stores the state and asks
``PaymentService.confirm`` to apply it, the same path a real notice takes. On a test site run it
with ``bench --site <site> execute press_tr.fake_payment_provider.report_payment``.
"""

import secrets

import frappe

from press_tr import iyzico, plans, terms, yookassa
from press_tr.billing_address import BillingAddress
from press_tr.payment_providers import (
	FAILED,
	PENDING,
	SUCCESS,
	PaymentProvider,
	PaymentProviderUnavailableError,
	PaymentRequest,
	PaymentService,
	PaymentState,
	key_reused,
)

CACHE_PREFIX = "press_tr:fake_payment:"
# One day. A test reports the state within minutes.
CACHE_SECONDS = 86400


def require_test_site():
	if not getattr(frappe.conf, "allow_tests", None):
		raise PaymentProviderUnavailableError(
			frappe._("This payment method is not set up.", context="press_tr")
		)


class FakePaymentProvider(PaymentProvider):
	methods = frozenset({"card", "installment"})

	@property
	def currency(self) -> str:
		"""CC-P344: in the YooKassa slot of a test site the fake takes roubles, as YooKassa does."""
		return yookassa.CURRENCY if self.name == yookassa.PROVIDER else iyzico.CURRENCY

	def start_payment(self, request: PaymentRequest) -> dict:
		require_test_site()
		if not isinstance(request.idempotency_key, str) or not iyzico.IDEMPOTENCY_KEY.fullmatch(
			request.idempotency_key
		):
			raise iyzico.IdempotencyKeyMissingError(
				frappe._("Something went wrong. Reload the page.", context="press_tr")
			)
		if not isinstance(request.store_card, bool):
			raise iyzico.PaymentMismatchError(
				frappe._("The payment details are not valid.", context="press_tr")
			)
		if isinstance(request.details, dict) and iyzico.FORBIDDEN_CARD_FIELDS.intersection(request.details):
			raise iyzico.PaymentMismatchError(
				frappe._("The payment details are not valid.", context="press_tr")
			)
		amount = iyzico.money(request.amount)
		if request.plan is not None and request.plan not in plans.plan_names(self_service=True, trial=False):
			raise iyzico.PaymentMismatchError(
				frappe._("This plan cannot be paid online.", context="press_tr")
			)
		accepted = self.accept_terms(request)
		BillingAddress(frappe.db).require_for_checkout(request.team)
		filters = {"team": request.team, "idempotency_key": request.idempotency_key}
		name = iyzico.find_payment(filters)
		inserted = False
		if name is None:
			name, inserted = self.insert_record(request, amount, accepted)
		stored_plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "plan") or None
		stored_amount = iyzico.money(frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "amount"))
		stored_flag = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "store_card")
		expected_store = True if stored_flag is None else bool(stored_flag)
		if stored_amount != amount or stored_plan != request.plan or expected_store != request.store_card:
			raise key_reused()
		if not inserted:
			terms.save(request.team, accepted)
			frappe.db.commit()
		return iyzico.checkout_form(name)

	def insert_record(self, request: PaymentRequest, amount, accepted: dict) -> tuple[str, bool]:
		try:
			terms.save(request.team, accepted)
			record = frappe.get_doc(
				{
					"doctype": iyzico.PAYMENT_DOCTYPE,
					"name": secrets.token_hex(5),
					"team": request.team,
					"idempotency_key": request.idempotency_key,
					"amount": amount,
					"currency": self.currency,
					"plan": request.plan,
					"store_card": int(request.store_card),
					"provider": self.name,
					"status": PENDING,
					"token": f"fake-{secrets.token_hex(16)}",
					"form_claim_until": iyzico.NO_CLAIM,
				}
			)
			record.db_insert()
			frappe.db.commit()
			return record.name, True
		except frappe.DuplicateEntryError:
			# Another tab inserted the same key first. Use its record.
			frappe.db.rollback()
			found = iyzico.find_payment({"team": request.team, "idempotency_key": request.idempotency_key})
			return found, False

	def payment_status(self, conversation_id: str) -> PaymentState:
		require_test_site()
		status = frappe.cache.get_value(CACHE_PREFIX + conversation_id)
		if status not in (SUCCESS, FAILED):
			return PaymentState(status=PENDING)
		return PaymentState(
			status=status,
			amount=iyzico.money(frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "amount")),
			currency=frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "currency"),
			payment_id=f"fake-pay-{conversation_id}",
		)


def report_payment(conversation_id: str, status: str = SUCCESS) -> str:
	"""The fake provider reports the state of one payment. Return the stored state after it."""
	require_test_site()
	if status not in (SUCCESS, FAILED):
		frappe.throw(frappe._("The payment state is not valid.", context="press_tr"))
	frappe.cache.set_value(CACHE_PREFIX + conversation_id, status, expires_in_sec=CACHE_SECONDS)
	return PaymentService.default().confirm(conversation_id)
