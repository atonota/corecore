# SPDX-License-Identifier: AGPL-3.0
"""CC-P290: payment providers and the open payment methods of each market.

- ``PaymentProvider`` is the interface of a payment company. It starts a payment and reads the
  state of a payment. iyzico is its first implementation (``IyzicoProvider``).
- ``MethodCatalog`` reads the open methods of each market from ``config/payment_methods.json``.
  The product owner changes only that file. Each method names the provider that serves it.
- ``ProviderRegistry`` maps a provider name to its class. The ``payment_providers`` site setting
  may replace a class, for example with the fake provider on a test site. Only ``press_tr``
  classes that implement ``PaymentProvider`` are accepted.
- ``PaymentService`` gets the catalog and the registry through its constructor. It refuses a
  closed market or a closed method with HTTP 422. ``frappe.local.response["payment_error"]``
  carries the machine-readable ``code``. ``confirm`` asks the provider for the state of a payment
  and gives the plan right once.

CC-P357: ``MethodCatalog`` also reads ``other_markets``: the methods of every other two letter
market code. Paddle serves them as the merchant of record (``press_tr.paddle``). A market listed
by name, for example ``TR`` (iyzico) or ``RU``, never falls into ``other_markets``. CC-P344: ``RU``
is the market of YooKassa (``press_tr.yookassa``). It is closed while YooKassa is not set up.
Each provider names the ``currency`` of its price. Paddle takes the US dollar price.
The market of a payment is the ISO code of the team's "Country" (``team_market``). A team without
a country pays only in ``TR``. A request with another market gets 422 ``PaymentMarketMismatch``, so
a team in Turkey or Russia cannot move its payment to Paddle.
A provider that is not set up (``PaymentProvider.ready``) is not offered in ``other_markets``. A
country without a ready provider pays in ``TR`` with iyzico, as before CC-P357.

iyzico keeps its own signed notification and its own settlement (``press_tr.iyzico``). For an
iyzico payment ``confirm`` uses that settlement, so the right is written in one place only.
"""

import importlib
import inspect
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import frappe

from press_tr import entitlement, iyzico, terms

METHODS_FILE = Path(__file__).parent / "config" / "payment_methods.json"
SETTING = "payment_providers"
DEFAULT_PROVIDER = "iyzico"
# CC-P357: a team without a known country pays in Turkey, as before Paddle.
DEFAULT_MARKET = "TR"
DEFAULT_PROVIDERS = {
	DEFAULT_PROVIDER: "press_tr.payment_providers.IyzicoProvider",
	# CC-P357: Paddle is the merchant of record outside Turkey.
	"paddle": "press_tr.paddle.PaddleProvider",
	# CC-P344: YooKassa takes roubles and Mir cards in Russia.
	"yookassa": "press_tr.yookassa.YooKassaProvider",
}
# A market code is the two letter ISO 3166 country code, for example DE.
MARKET_CODE = re.compile(r"[A-Z]{2}")
# A provider class must live in this app. A site setting cannot load another module.
ALLOWED_PREFIX = "press_tr."
PENDING, SUCCESS, FAILED, REVIEW = "Pending", "SUCCESS", "Failed", "Review"
FINAL_STATES = (SUCCESS, FAILED, REVIEW)


class PaymentMarketClosedError(frappe.ValidationError):
	"""The market has no open payment method."""

	http_status_code = 422


class PaymentMethodClosedError(frappe.ValidationError):
	"""The method is not open in the market."""

	http_status_code = 422


class PaymentMarketMismatchError(frappe.ValidationError):
	"""The market is not the market of the team's country."""

	http_status_code = 422


class PaymentProviderUnavailableError(frappe.ValidationError):
	"""The provider of the method is not set up on this site."""

	http_status_code = 503


@dataclass(frozen=True)
class PaymentRequest:
	"""One payment start. The caller takes the team from the session and the amount from the plan."""

	team: str
	idempotency_key: str
	amount: Decimal
	plan: str | None
	method: str
	details: dict = field(default_factory=dict)
	store_card: bool = True
	terms_accepted: object = False
	marketing_consent: object = None


@dataclass(frozen=True)
class PaymentState:
	"""The state of one payment as the provider reports it."""

	status: str
	amount: Decimal | None = None
	currency: str | None = None
	payment_id: str | None = None
	# SA-11: the provider's fee and the rate to TRY. A provider in lira keeps 0 and 1.
	fee: Decimal | None = Decimal("0.00")
	exchange_rate: Decimal | None = Decimal(1)


def settled_values(conversation_id: str, paid: Decimal, state: PaymentState) -> dict:
	"""The SA-11 fields of a paid record. An unknown fee or rate is left out and logged.

	Frappe makes Currency and Float columns NOT NULL (frappe/database/schema.py, NOT_NULL_TYPES),
	so writing None would make the database refuse the paid record.
	"""
	values = {"transaction_amount": paid, "amount_paid": paid, "payment_id": state.payment_id, "status": SUCCESS}
	if state.fee is not None:
		fee = iyzico.money(state.fee)
		values.update(transaction_fee=fee, transaction_net=paid - fee)
	if state.exchange_rate is not None:
		values["exchange_rate"] = state.exchange_rate
	missing = [key for key in ("transaction_fee", "exchange_rate") if key not in values]
	if missing:
		frappe.log_error(
			title=frappe._("Payment details missing", context="press_tr"),
			message=f"{conversation_id}: {', '.join(missing)}",
			reference_doctype=iyzico.PAYMENT_DOCTYPE,
			reference_name=conversation_id,
		)
	return values


class PaymentProvider(ABC):
	"""The interface of a payment company."""

	# The methods this provider can serve, for example "card".
	methods: frozenset[str] = frozenset()
	# CC-P357: the currency of the plan price this provider takes.
	currency: str = iyzico.CURRENCY

	def ready(self) -> bool:
		"""Whether the site has the settings of this provider. Paddle needs its keys and address."""
		return True

	def __init__(self, name: str):
		# The name in the method catalog. The payment record keeps it.
		self.name = name

	def accept_terms(self, request: PaymentRequest) -> dict:
		"""Require the main-branch contract acceptance before any provider opens a payment."""
		return terms.acceptance(terms.PAYMENT_TEXTS, request.terms_accepted, request.marketing_consent)

	@abstractmethod
	def start_payment(self, request: PaymentRequest) -> dict:
		"""Open or reuse the payment of this team and key. Return its form."""

	@abstractmethod
	def payment_status(self, conversation_id: str) -> PaymentState:
		"""Ask the provider for the state of one payment."""


class IyzicoProvider(PaymentProvider):
	"""The iyzico checkout form. iyzico's own page shows the card and the installment choices."""

	methods = frozenset({"card", "installment"})

	def start_payment(self, request: PaymentRequest) -> dict:
		return iyzico.start_checkout(
			request.team,
			request.idempotency_key,
			request.amount,
			details=request.details,
			plan=request.plan,
			store_card=request.store_card,
			terms_accepted=request.terms_accepted,
			marketing_consent=request.marketing_consent,
		)

	def payment_status(self, conversation_id: str) -> PaymentState:
		token = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "token")
		status = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "status")
		if status == PENDING and token:
			# iyzico's own answer decides. The settlement writes the right once.
			iyzico.settle_payment(token, conversation_id)
			status = frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "status")
		return PaymentState(status=status)


def refuse(error: type[frappe.ValidationError], details: dict, message: str):
	frappe.local.response["payment_error"] = {"code": error.__name__.removesuffix("Error"), **details}
	frappe.throw(message, error)


def market_code(market) -> str:
	return market.strip().upper() if isinstance(market, str) else ""


def team_market(team: str, service: PaymentService | None = None) -> str:
	"""CC-P357: the market of the team, from the ISO code of its "Country".

	``TR`` when the country is unknown or no provider of its market is ready.
	"""
	country = frappe.db.get_value("Team", team, "country")
	code = market_code(frappe.db.get_value("Country", country, "code")) if country else ""
	if code != DEFAULT_MARKET and not (service or PaymentService.default()).market_ready(code):
		return DEFAULT_MARKET
	return code


def require_team_market(team: str, market, service: PaymentService | None = None) -> str:
	"""Refuse a market that is not the team's market. The team's country decides the provider."""
	expected = team_market(team, service)
	if market_code(market) != expected:
		refuse(
			PaymentMarketMismatchError,
			{"market": market_code(market) or None, "team_market": expected},
			frappe._("This market does not match the country of your team.", context="press_tr"),
		)
	return expected


class MethodCatalog:
	"""The open payment methods of each market, in the order of the setting."""

	def __init__(self, markets: dict[str, list[dict]], other_markets: list[dict] | None = None):
		self.markets = {
			market_code(code): [(row["method"], row["provider"]) for row in rows]
			for code, rows in markets.items()
		}
		# CC-P357: the methods of every two letter market code that is not listed by name.
		self.other_markets = [(row["method"], row["provider"]) for row in other_markets or ()]

	@classmethod
	def from_file(cls, path: Path = METHODS_FILE) -> MethodCatalog:
		setting = json.loads(path.read_text(encoding="utf-8"))
		return cls(setting["markets"], setting.get("other_markets"))

	def open_markets(self, ready=None) -> list[str]:
		"""The named markets with at least one ready method. ``RU`` without YooKassa is not one."""
		return sorted(
			code
			for code, rows in self.markets.items()
			if any(ready is None or ready(provider) for _method, provider in rows)
		)

	def methods(self, market, ready=None, named_ready=None) -> tuple[str, list[tuple[str, str]]]:
		"""``ready`` tells whether a provider is set up. Only ready providers serve ``other_markets``.

		CC-P344: ``named_ready`` filters a named market, so ``RU`` stays closed without YooKassa.
		"""
		code = market_code(market)
		rows = self.markets.get(code)
		if rows is not None:
			rows = [row for row in rows if named_ready is None or named_ready(row[1])]
		elif MARKET_CODE.fullmatch(code):
			rows = [row for row in self.other_markets if ready is None or ready(row[1])]
		if not rows:
			refuse(
				PaymentMarketClosedError,
				{"market": code or None, "open_markets": self.open_markets(ready)},
				frappe._("Payments are not open in this market.", context="press_tr"),
			)
		return code, rows


class ProviderRegistry:
	"""Provider classes by name. The site setting may replace the class of a name."""

	def __init__(self, paths: dict[str, str]):
		self.paths = dict(paths)

	@classmethod
	def from_conf(cls) -> ProviderRegistry:
		"""A broken setting opens no provider. It never falls back to iyzico without notice."""
		setting = getattr(frappe.conf, SETTING, None)
		if isinstance(setting, str):
			try:
				setting = json.loads(setting)
			except ValueError:
				setting = False
		if setting is None:
			setting = {}
		if not isinstance(setting, dict):
			frappe.log_error(
				title=frappe._("Payment provider setting is not valid", context="press_tr"), message=SETTING
			)
			return cls({})
		return cls({**DEFAULT_PROVIDERS, **setting})

	def get(self, name: str) -> PaymentProvider:
		unavailable = PaymentProviderUnavailableError(
			frappe._("This payment method is not set up.", context="press_tr")
		)
		path = self.paths.get(name)
		if not isinstance(path, str) or not path.startswith(ALLOWED_PREFIX) or "." not in path:
			raise unavailable
		module_name, _dot, class_name = path.rpartition(".")
		try:
			provider_class = getattr(importlib.import_module(module_name), class_name)
		except (ImportError, AttributeError):
			raise unavailable from None
		if (
			not isinstance(provider_class, type)
			or not issubclass(provider_class, PaymentProvider)
			or inspect.isabstract(provider_class)
		):
			raise unavailable
		return provider_class(name)


class PaymentService:
	"""Starts a payment with the provider of an open method and applies the provider's answer."""

	def __init__(self, catalog: MethodCatalog, registry: ProviderRegistry):
		self.catalog = catalog
		self.registry = registry

	@classmethod
	def default(cls) -> PaymentService:
		return cls(MethodCatalog.from_file(), ProviderRegistry.from_conf())

	def methods(self, market) -> tuple[str, list[tuple[str, str]]]:
		return self.catalog.methods(market, self.provider_ready, self.provider_not_disabled)

	def provider_ready(self, name: str) -> bool:
		try:
			return self.registry.get(name).ready()
		except PaymentProviderUnavailableError:
			return False

	def provider_not_disabled(self, name: str) -> bool:
		"""False only for a provider that loads and lacks its settings. A broken setting still gets 503."""
		try:
			return self.registry.get(name).ready()
		except PaymentProviderUnavailableError:
			return True

	def market_ready(self, market) -> bool:
		"""Whether a ready provider serves the market. A closed market is not ready."""
		code = market_code(market)
		if not MARKET_CODE.fullmatch(code):
			return False
		rows = self.catalog.markets.get(code, self.catalog.other_markets)
		return any(self.provider_ready(provider) for _method, provider in rows)

	def open_methods(self, market) -> dict:
		code, rows = self.methods(market)
		return {
			"market": code,
			"methods": [{"method": method, "provider": provider} for method, provider in rows],
		}

	def provider_for(self, market, method) -> PaymentProvider:
		code, rows = self.methods(market)
		names = dict(rows)
		if not isinstance(method, str) or method not in names:
			refuse(
				PaymentMethodClosedError,
				{
					"market": code,
					"method": method if isinstance(method, str) else None,
					"open_methods": list(names),
				},
				frappe._("This payment method is not open in this market.", context="press_tr"),
			)
		provider = self.registry.get(names[method])
		if method not in provider.methods:
			raise PaymentProviderUnavailableError(
				frappe._("This payment method is not set up.", context="press_tr")
			)
		return provider

	def start(self, market, request: PaymentRequest) -> dict:
		provider = self.provider_for(market, request.method)
		provider.accept_terms(request)
		existing = iyzico.find_payment({"team": request.team, "idempotency_key": request.idempotency_key})
		if existing and record_provider(existing) != provider.name:
			raise key_reused()
		form = provider.start_payment(request)
		# Two first requests may race. The record that won must belong to this provider.
		if record_provider(form["conversation_id"]) != provider.name:
			raise key_reused()
		return form

	def confirm(self, conversation_id: str) -> str:
		"""Ask the provider of the payment for its state and apply it. Return the stored state."""
		provider = self.registry.get(record_provider(conversation_id))
		return self.apply(conversation_id, provider.payment_status(conversation_id))

	def apply(self, conversation_id: str, state: PaymentState) -> str:
		"""Write the provider's final answer once. A final payment record never changes again."""
		if state.status not in (SUCCESS, FAILED):
			return frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "status")
		try:
			payment = frappe.get_doc(iyzico.PAYMENT_DOCTYPE, conversation_id, for_update=True)
			if payment.status in FINAL_STATES:
				frappe.db.commit()
				return payment.status
			if state.status == FAILED:
				frappe.db.set_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "status", FAILED)
				frappe.db.commit()
				return FAILED
			plan = payment.get("plan")
			paid = iyzico.money(state.amount) if state.amount is not None else None
			if (
				not plan
				or not state.payment_id
				or paid != iyzico.money(payment.amount)
				or state.currency != payment.currency
			):
				frappe.log_error(
					title=frappe._("Payment answer mismatch", context="press_tr"), message=conversation_id
				)
				frappe.db.set_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "status", REVIEW)
				frappe.db.commit()
				return REVIEW
			frappe.db.set_value(
				iyzico.PAYMENT_DOCTYPE, conversation_id, settled_values(conversation_id, paid, state)
			)
			self.open_right(payment, state.payment_id)
			iyzico.send_receipt(
				frappe.db.get_value("Team", payment.team, "user"), paid, plan, currency=payment.currency
			)
			frappe.db.commit()
			return SUCCESS
		except Exception:
			frappe.db.rollback()
			raise

	def open_right(self, payment, payment_id):
		try:
			iyzico.activate_period(payment, payment_id)
		except Exception as error:
			# CC-P174: no right, no charge. The payment stays open for the next notice.
			frappe.db.rollback()
			frappe.log_error(
				title=frappe._("Plan right could not be opened", context="press_tr"),
				message=payment.name,
				reference_doctype=iyzico.PAYMENT_DOCTYPE,
				reference_name=payment.name,
			)
			frappe.db.commit()
			if isinstance(error, entitlement.EntitlementError):
				raise
			raise entitlement.EntitlementError(
				frappe._("The plan could not be opened. Try again in a moment.", context="press_tr")
			) from error


def key_reused() -> Exception:
	return iyzico.IdempotencyKeyReusedError(
		frappe._(
			"This action was sent with different details. Reload the page and try again.",
			context="press_tr",
		)
	)


def record_provider(conversation_id: str) -> str:
	"""The provider name of a payment record. Records from before CC-P290 are iyzico records."""
	return frappe.db.get_value(iyzico.PAYMENT_DOCTYPE, conversation_id, "provider") or DEFAULT_PROVIDER
