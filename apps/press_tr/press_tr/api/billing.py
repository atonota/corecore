"""Billing endpoints of press_tr (AJA-1753, CC-P173, contracts/idempotency.md section 8).

CC-P173: a team owner or admin starts a plan payment and reads its status.

- ``start_plan_checkout`` takes the price from the "Site Plan" record on the server. An amount in
  the request is ignored. The same ``Idempotency-Key`` returns the same iyzico form and keeps one
  payment record, also when the plan price changed after the first request.
- ``get_checkout_status`` returns the stored state of one payment of the caller's team. A payment
  of another team gets the same answer as a payment that does not exist.

CC-P290: the payment methods of a market.

- ``list_payment_methods`` returns the open methods of one market from
  ``config/payment_methods.json``. A market without open methods gets 422.
- ``start_plan_checkout`` takes the ``market`` and the ``method``. A closed method gets 422 with
  the code ``PaymentMethodClosed``. The provider of the method starts the payment. A request
  without both fields is an old panel request: it uses the ``TR`` market and the card method.

CC-P357: Paddle takes the payment in markets outside Turkey. Paddle is the merchant of record.

- ``start_plan_checkout`` takes the US dollar price of the "Site Plan" record for Paddle.
- The market must be the market of the team's country. A team without a country pays in ``TR``.
  An old panel request without market and method uses the team's market and the card method.
- ``paddle_webhook`` takes Paddle's signed notification without a session.

iyzico's or Paddle's own page asks for the card. The server never receives or stores card data.
"""

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import frappe
from frappe.rate_limiter import rate_limit

from press_tr import iyzico, paddle, plans
from press_tr.api import rate_limit_namespace
from press_tr.payment_providers import PaymentRequest, PaymentService, require_team_market, team_market

IDEMPOTENCY_HEADER = "Idempotency-Key"
SITE_PLAN = "Site Plan"
PANEL_SETTING = "platform_panel_url"
# The iyzico fields the panel may send. The server sets the price, the currency and the basket.
DETAIL_FIELDS = ("buyer", "shippingAddress", "billingAddress", "callbackUrl")
# The panel field "amount" is accepted and ignored, so an old panel gets the plan price, not 403.
CHECKOUT_FIELDS = {"plan", "details", "amount", "market", "method"}
# CC-P290: an old panel sends no market and no method. It always paid by card. CC-P357: the
# market of such a request is the market of the team's country.
DEFAULT_METHOD = "card"
METHODS_LIMIT = 600
METHODS_LIMIT_SECONDS = 3600
CHECKOUT_LIMIT = 30
CHECKOUT_LIMIT_SECONDS = 3600
# CC-P357: the price field of each provider currency on the "Site Plan" record.
PRICE_FIELDS = {iyzico.CURRENCY: "price_try", paddle.CURRENCY: "price_usd"}
# The panel asks for the status until the payment ends.
STATUS_LIMIT = 600
STATUS_LIMIT_SECONDS = 3600


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit_namespace("press_tr.api.billing.iyzico_webhook")
@rate_limit(limit=600, seconds=60)
def iyzico_webhook():
	"""iyzico calls this endpoint without a session. The signature over the raw body is the proof.

	``handle_notification`` checks the ``X-IYZ-SIGNATURE-V3`` header before it reads or writes a
	record. A wrong signature gets 401, a notification for another payment gets 422.
	"""
	return iyzico.handle_notification(
		frappe.request.get_data(cache=True, as_text=False),
		frappe.get_request_header(iyzico.SIGNATURE_HEADER),
	)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit_namespace("press_tr.api.billing.paddle_webhook")
@rate_limit(limit=600, seconds=60)
def paddle_webhook():
	"""CC-P357: Paddle calls this endpoint without a session. The signature over the raw body is the proof.

	``handle_notification`` checks the ``Paddle-Signature`` header before it reads or writes a
	record. A wrong or old signature gets 401, a notification for another payment gets 422.
	"""
	return paddle.handle_notification(
		frappe.request.get_data(cache=True, as_text=False),
		frappe.get_request_header(paddle.SIGNATURE_HEADER),
	)


@frappe.whitelist(methods=["POST"])
def start_plan_checkout(plan: str, details=None, amount=None, market=None, method=None) -> dict:
	"""CC-P173: open the payment form for one paid plan of the caller's own team.

	The team comes from the session. ``amount`` is ignored: the price is the "Site Plan" price.
	CC-P290: ``method`` must be open in ``market``. Its provider starts the payment.
	"""
	# The team check needs Press. A late import keeps the iyzico notification free of it.
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team = team_admin(CHECKOUT_FIELDS)
	limit_user_requests("press_tr.api.billing.start_plan_checkout", CHECKOUT_LIMIT, CHECKOUT_LIMIT_SECONDS)
	key = frappe.get_request_header(IDEMPOTENCY_HEADER)
	if not isinstance(key, str) or not iyzico.IDEMPOTENCY_KEY.fullmatch(key):
		raise iyzico.IdempotencyKeyMissingError(
			frappe._("Something went wrong. Reload the page.", context="press_tr")
		)
	if market is None and method is None:
		market, method = team_market(team.name), DEFAULT_METHOD
	service = PaymentService.default()
	# The method check comes before the price and the details, so a closed method writes nothing.
	provider = service.provider_for(market, method)
	# CC-P357: the team's country decides the market, so a team in Turkey cannot pick Paddle.
	require_team_market(team.name, market)
	price = plan_price(plan, provider.currency)
	existing = iyzico.find_payment({"team": team.name, "idempotency_key": key})
	if existing:
		# A repeated request keeps the first price, so a price change does not refuse the same key.
		price = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, existing, "amount")
	request = PaymentRequest(
		team=team.name,
		idempotency_key=key,
		amount=iyzico.money(price),
		plan=plan,
		method=method,
		details=checkout_details(details),
	)
	return service.start(market, request)


@frappe.whitelist(methods=["POST"])
def list_payment_methods(market: str) -> dict:
	"""CC-P290: the open payment methods of one market, in the order of the setting file."""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team_admin({"market"})
	limit_user_requests("press_tr.api.billing.list_payment_methods", METHODS_LIMIT, METHODS_LIMIT_SECONDS)
	return PaymentService.default().open_methods(market)


@frappe.whitelist(methods=["POST"])
def get_checkout_status(conversation_id: str) -> dict:
	"""CC-P173: the last stored state of one payment of the caller's own team."""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team = team_admin({"conversation_id"})
	limit_user_requests("press_tr.api.billing.get_checkout_status", STATUS_LIMIT, STATUS_LIMIT_SECONDS)
	name = None
	if isinstance(conversation_id, str) and conversation_id:
		name = iyzico.find_payment({"name": conversation_id, "team": team.name})
	if not name:
		frappe.throw(frappe._("The payment was not found.", context="press_tr"), frappe.DoesNotExistError)
	return {
		"conversation_id": name,
		"status": frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "status"),
		"plan": frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "plan") or None,
		"amount": str(iyzico.money(frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "amount"))),
		"currency": frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, name, "currency"),
	}


def plan_price(plan, currency=iyzico.CURRENCY) -> Decimal:
	"""The price of an open, paid self service plan, read from its "Site Plan" record.

	CC-P357: the price is in the currency of the provider: Turkish lira or US dollars.
	"""
	refused = iyzico.PaymentMismatchError(frappe._("This plan cannot be paid online.", context="press_tr"))
	if not isinstance(plan, str) or plan not in plans.plan_names(self_service=True, trial=False):
		raise refused
	if not frappe.db.get_value(SITE_PLAN, plan, "enabled") or currency not in PRICE_FIELDS:
		raise refused
	try:
		price = iyzico.money(frappe.db.get_value(SITE_PLAN, plan, PRICE_FIELDS[currency]))
	except (iyzico.PaymentMismatchError, InvalidOperation):
		raise refused from None
	if price <= 0:
		raise refused
	return price


def checkout_details(details) -> dict:
	"""Keep only the buyer, address and return fields. The return address must be on the panel."""
	if isinstance(details, str):
		try:
			details = json.loads(details)
		except ValueError:
			details = None
	if details is None:
		details = {}
	if not isinstance(details, dict):
		raise iyzico.PaymentMismatchError(frappe._("The payment details are not valid.", context="press_tr"))
	kept = {field: details[field] for field in DETAIL_FIELDS if details.get(field) is not None}
	panel = panel_address()
	callback = kept.get("callbackUrl", panel)
	parts = urlsplit(callback) if isinstance(callback, str) else None
	if (
		parts is None
		or parts.scheme != "https"
		or parts.username
		or parts.password
		or parts.netloc != urlsplit(panel).netloc
	):
		raise iyzico.PaymentMismatchError(
			frappe._("The return address must be on the panel.", context="press_tr")
		)
	kept["callbackUrl"] = callback
	return kept


def panel_address() -> str:
	panel = getattr(frappe.conf, PANEL_SETTING, None)
	if not isinstance(panel, str) or urlsplit(panel).scheme != "https" or not urlsplit(panel).hostname:
		raise iyzico.IyzicoUnavailableError(frappe._("Card payment is not set up.", context="press_tr"))
	return panel.rstrip("/")
