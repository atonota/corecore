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

from press_tr import iyzico
from press_tr.payment_providers import (
	FAILED,
	PENDING,
	SUCCESS,
	PaymentProvider,
	PaymentProviderUnavailableError,
	PaymentRequest,
	PaymentService,
	PaymentState,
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

	def start_payment(self, request: PaymentRequest) -> dict:
		require_test_site()
		filters = {"team": request.team, "idempotency_key": request.idempotency_key}
		name = iyzico.find_payment(filters)
		if name is None:
			name = self.insert_record(request)
		stored_plan = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "plan") or None
		stored_amount = iyzico.money(frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "amount"))
		if stored_amount != iyzico.money(request.amount) or stored_plan != request.plan:
			raise iyzico.IdempotencyKeyReusedError(
				frappe._(
					"This action was sent with different details. Reload the page and try again.",
					context="press_tr",
				)
			)
		return iyzico.checkout_form(name)

	def insert_record(self, request: PaymentRequest) -> str:
		try:
			# ignore-permissions: test site only; the caller takes the team from the session and the amount from the plan.
			record = frappe.get_doc(
				{
					"doctype": iyzico.PAYMENT_DOCTYPE,
					"team": request.team,
					"idempotency_key": request.idempotency_key,
					"amount": iyzico.money(request.amount),
					"currency": iyzico.CURRENCY,
					"plan": request.plan,
					"provider": self.name,
					"status": PENDING,
					"token": f"fake-{secrets.token_hex(16)}",
					"form_claim_until": iyzico.NO_CLAIM,
				}
			).insert(ignore_permissions=True)
			frappe.db.commit()
			return record.name
		except frappe.DuplicateEntryError:
			# Another tab inserted the same key first. Use its record.
			frappe.db.rollback()
			return iyzico.find_payment({"team": request.team, "idempotency_key": request.idempotency_key})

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
