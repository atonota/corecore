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

CC-P344: YooKassa takes the payment of a team in Russia (``press_tr.yookassa``).

- ``start_plan_checkout`` takes the ``RU`` / ``RUB`` regional price of the "Site Plan" record.
- ``yookassa_webhook`` takes the signed YooKassa notice without a session.

iyzico's or Paddle's own page asks for the card. The server never receives or stores card data.

CC-P209: ``get_installment_options`` shows the installment terms of a plan for a card. It takes only
the first six digits of the card. The price comes from the "Site Plan" record. When iyzico fails,
the single installment of the whole price returns and the error goes to the "Error Log".

CC-P212: the e-invoice result of a Press invoice (``press_tr.e_invoice``).

- ``record_e_invoice_result`` is called by the operations site over the private network. The
  HMAC signature over the timestamp and the raw body is the only credential.
- ``download_e_invoice_pdf`` gives a team owner or admin the approved e-invoice PDF of an invoice
  of the own team.
"""

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import frappe
from frappe.rate_limiter import rate_limit

from press_tr import e_invoice, iyzico, paddle, plans, yookassa
from press_tr.api import rate_limit_namespace
from press_tr.payment_providers import PaymentRequest, PaymentService, require_team_market, team_market
from press_tr.price_book import PriceBook

IDEMPOTENCY_HEADER = "Idempotency-Key"
SITE_PLAN = "Site Plan"
PANEL_SETTING = "platform_panel_url"
# The iyzico fields the panel may send. The server sets the price, the currency and the basket.
DETAIL_FIELDS = ("buyer", "shippingAddress", "billingAddress", "callbackUrl")
# The panel field "amount" is accepted and ignored, so an old panel gets the plan price, not 403.
# CC-P214: the box of the three contract texts and the separate marketing box. CC-P206: the card storage choice.
# CC-P290: an old panel sends no market and no method. It always paid by card. CC-P357: the
# market of such a request is the market of the team's country.
CHECKOUT_FIELDS = {
	"plan",
	"details",
	"amount",
	"terms_accepted",
	"marketing_consent",
	"store_card",
	"market",
	"method",
}
DEFAULT_METHOD = "card"
METHODS_LIMIT = 600
METHODS_LIMIT_SECONDS = 3600
CHECKOUT_LIMIT = 30
CHECKOUT_LIMIT_SECONDS = 3600
# CC-P357: the price field of each provider currency on the "Site Plan" record.
PRICE_FIELDS = {iyzico.CURRENCY: "price_try", paddle.CURRENCY: "price_usd"}
# CC-P344: a currency without its own field takes the regional price of its market.
REGIONAL_MARKETS = {yookassa.CURRENCY: yookassa.MARKET}
# The panel asks for the status until the payment ends.
STATUS_LIMIT = 600
STATUS_LIMIT_SECONDS = 3600
INVOICE_PDF_FIELDS = {"invoice"}
PDF_LIMIT = 120
PDF_LIMIT_SECONDS = 3600
CARD_LIST_LIMIT = 120
CARD_DELETE_LIMIT = 30
CARD_LIMIT_SECONDS = 3600
# CC-P209: the panel asks again when the card prefix or the plan changes.
INSTALLMENT_FIELDS = {"plan", "card_prefix"}
INSTALLMENT_LIMIT = 120
INSTALLMENT_LIMIT_SECONDS = 3600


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


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit_namespace("press_tr.api.billing.yookassa_webhook")
@rate_limit(limit=600, seconds=60)
def yookassa_webhook():
	"""CC-P344: YooKassa's notice comes without a session. The signature over the raw body is the proof.

	``handle_notification`` checks the ``X-YooKassa-Signature`` header before it reads or writes a
	record. A wrong or old signature gets 401, a notice for another payment gets 422.
	"""
	return yookassa.handle_notification(
		frappe.request.get_data(cache=True, as_text=False),
		frappe.get_request_header(yookassa.SIGNATURE_HEADER),
	)


@frappe.whitelist(methods=["POST"])
def start_plan_checkout(
	plan: str,
	details=None,
	amount=None,
	terms_accepted=None,
	marketing_consent=None,
	store_card: bool = True,
	market=None,
	method=None,
) -> dict:
	"""CC-P173, CC-P206, CC-P290: open the payment form for one paid plan of the caller's own team.

	The team comes from the session. ``amount`` is ignored: the price is the "Site Plan" price.
	CC-P214: ``terms_accepted`` must be ``true``. Without it no payment record is written and the
	provider is not called. The team record keeps the version, the moment and the IP address of each
	text. ``marketing_consent`` is the separate marketing box. A missing box is kept as no.
	``store_card`` opens the form with card storage enabled by default.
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
	if not isinstance(store_card, bool):
		raise iyzico.PaymentMismatchError(
			frappe._("The payment details are not valid.", context="press_tr")
		)
	service = PaymentService.default()
	if market is None and method is None:
		market, method = team_market(team.name, service), DEFAULT_METHOD
	# The method check comes before the price and the details, so a closed method writes nothing.
	provider = service.provider_for(market, method)
	# CC-P357: the team's country decides the market, so a team in Turkey cannot pick Paddle.
	require_team_market(team.name, market, service)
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
		store_card=store_card,
		terms_accepted=terms_accepted,
		marketing_consent=marketing_consent,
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


@frappe.whitelist(methods=["POST"])
def list_stored_cards() -> dict:
	"""CC-P206: list the stored card identifiers of the caller's own team without exposing keys."""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team = team_admin(set())
	limit_user_requests("press_tr.api.billing.list_stored_cards", CARD_LIST_LIMIT, CARD_LIMIT_SECONDS)
	return {"cards": iyzico.StoredCards().list_for_team(team.name)}


@frappe.whitelist(methods=["POST"])
def delete_stored_card(card: str) -> dict:
	"""CC-P206: remove one stored card of the caller's own team at iyzico and in Press."""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team = team_admin({"card"})
	limit_user_requests("press_tr.api.billing.delete_stored_card", CARD_DELETE_LIMIT, CARD_LIMIT_SECONDS)
	return iyzico.StoredCards().delete(team.name, card)


@frappe.whitelist(methods=["POST"])
def get_installment_options(plan: str, card_prefix: str) -> dict:
	"""CC-P209: the installment terms of one paid plan for the first six digits of a card.

	The team owner or a team admin asks. The price is the "Site Plan" price, never a client number.
	Each option has the installment count, the total amount and the monthly amount.
	"""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team_admin(INSTALLMENT_FIELDS)
	limit_user_requests(
		"press_tr.api.billing.get_installment_options", INSTALLMENT_LIMIT, INSTALLMENT_LIMIT_SECONDS
	)
	if not isinstance(card_prefix, str) or not iyzico.CARD_PREFIX.fullmatch(card_prefix):
		raise iyzico.PaymentMismatchError(
			frappe._("Enter the first six digits of the card.", context="press_tr")
		)
	price = plan_price(plan)
	options = iyzico.InstallmentOptions().for_price(card_prefix, price)
	return {"plan": plan, "price": str(price), "currency": iyzico.CURRENCY, **options}


def plan_price(plan, currency=iyzico.CURRENCY) -> Decimal:
	"""The price of an open, paid self service plan, read from its "Site Plan" record.

	CC-P357: the price is in the currency of the provider: Turkish lira or US dollars.
	CC-P344: roubles come from the ``RU`` regional price of the plan.
	"""
	refused = iyzico.PaymentMismatchError(frappe._("This plan cannot be paid online.", context="press_tr"))
	if not isinstance(plan, str) or plan not in plans.plan_names(self_service=True, trial=False):
		raise refused
	if not frappe.db.get_value(SITE_PLAN, plan, "enabled") or currency not in {*PRICE_FIELDS, *REGIONAL_MARKETS}:
		raise refused
	try:
		if currency in REGIONAL_MARKETS:
			row = {"name": plan, "price_usd": frappe.db.get_value(SITE_PLAN, plan, "price_usd")}
			(row,) = PriceBook(frappe.get_all).apply([row], REGIONAL_MARKETS[currency], currency)
			if row["currency"] != currency:
				raise refused
			price = iyzico.money(row["price"])
		else:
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


@frappe.whitelist(methods=["POST"])
def reconcile_payments(older_than_minutes: int = iyzico.RECONCILE_AFTER_MINUTES) -> dict:
	"""CC-P205: an operator compares the waiting iyzico payments with iyzico. No schedule runs it.

	Only a "System Manager" may start it. The answer lists the settled, failed, pending and review
	payment records of this run.
	"""
	frappe.only_for(iyzico.OPERATOR_ROLE)
	try:
		minutes = int(older_than_minutes)
	except (TypeError, ValueError):
		minutes = 0
	if minutes < 1:
		frappe.throw(frappe._("Enter the age of the payments in whole minutes.", context="press_tr"))
	return iyzico.reconcile_payments(minutes)


# CC-P212: the operations site calls this over the private network. It carries no Press session.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=120, seconds=60)
def record_e_invoice_result() -> dict:
	"""Write the signed e-invoice result of one invoice. A wrong or missing signature gets 401."""
	return e_invoice.record_result(
		frappe.request.get_data(cache=True, as_text=False),
		frappe.get_request_header(e_invoice.TIMESTAMP_HEADER),
		frappe.get_request_header(e_invoice.SIGNATURE_HEADER),
	)


@frappe.whitelist(methods=["POST"])
def download_e_invoice_pdf(invoice: str) -> None:
	"""CC-P212: send the approved e-invoice PDF of one invoice of the caller's own team."""
	from press_tr.press_identity.customer import limit_user_requests, team_admin

	team = team_admin(INVOICE_PDF_FIELDS)
	limit_user_requests("press_tr.api.billing.download_e_invoice_pdf", PDF_LIMIT, PDF_LIMIT_SECONDS)
	content = e_invoice.approved_pdf(invoice, team.name)
	frappe.local.response["filename"] = f"{invoice}.pdf"
	frappe.local.response["filecontent"] = content
	frappe.local.response["type"] = "download"


# CC-P352: the verified `press-metrics` service token authorizes the scrape. A browser session has no such token.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def pending_payment_metrics():
	"""Return the number of payments that wait longer than the set age as Prometheus text."""
	from werkzeug.wrappers import Response

	from press_tr.payment_metrics import CONTENT_TYPE, PendingPaymentMetrics
	from press_tr.press_identity.service import require_metrics_client

	require_metrics_client()
	headers = {"Content-Type": CONTENT_TYPE, "Cache-Control": "no-store"}
	return Response(PendingPaymentMetrics().render(), status=200, headers=headers)
