# SPDX-License-Identifier: MIT
"""Payments for modules through the `payment` locale provider kind (CC-P419).

A module takes a payment from its own customer with three calls:

```python
from platform_core.sdk import payments

payment = payments.start_payment(
	module="acme_shop", idempotency_key=key, amount="120.50", currency="TRY",
	reference="ORDER-1", return_url="https://site.example/orders/ORDER-1",
)
# Send the payer to payment["payment_url"]. The provider's page takes the card.
payments.payment_status(module="acme_shop", payment=payment["payment"])
payments.refund_payment(module="acme_shop", payment=payment["payment"], amount="20.00", idempotency_key=other_key)
```

Rules:

- The provider is chosen by `locale_providers` from the site's `tenant_data_region`. When no
  provider serves the region and no fallback is registered, `ProviderNotFoundError` is raised
  before anything is written. No other provider is chosen silently.
- Card data never reaches the module. The payer types the card on the provider's own page at
  `payment_url`. Card-like fields or card numbers in the request raise `CardDataError`. Only the
  known fields of the provider's answer are kept, so a card field in an answer is dropped.
- `idempotency_key` is a lowercase UUID 4 (`contracts/idempotency.md` section 1). The key is valid
  together with the module. One "PLT Module Payment" record is written and committed for each
  module and key before the provider is called. The same request again answers the same payment
  with `replayed` set and does not call the provider. When the first answer was lost, the provider
  is called again with the same key, and the provider opens no second payment. The same key with
  other content raises `IdempotencyKeyReusedError`.
- A payment stays with the provider that opened it. When the region now selects another provider,
  `PaymentProviderChangedError` is raised.
- A module reads and refunds only its own payments. Another module gets `PaymentNotFoundError`.
- A refund runs once per key. The refunds of a payment never pass its amount.

`start_payment` and `refund_payment` commit in the middle of the request. Call them from a
top-level endpoint or a background job, never inside another transaction.

This code is the SDK service for modules. Corecore's own billing stays in `press_tr.iyzico`.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Protocol
from urllib.parse import urlsplit

from platform_core.sdk import locale_providers
from platform_core.sdk.locale_providers import ProviderNotFoundError, ProviderRegistry

__all__ = [
	"CardDataError",
	"IdempotencyKeyMissingError",
	"IdempotencyKeyReusedError",
	"PaymentError",
	"PaymentNotFoundError",
	"PaymentProviderChangedError",
	"PaymentService",
	"ProviderNotFoundError",
	"payment_status",
	"refund_payment",
	"start_payment",
]

KIND = locale_providers.PaymentProvider.kind
DOCTYPE = "PLT Module Payment"
STATUSES = frozenset({"pending", "paid", "failed", "cancelled", "partially_refunded", "refunded"})
REFUNDABLE = frozenset({"paid", "partially_refunded"})
# The fields a module gets back. Nothing else from the provider reaches the module.
MODULE_FIELDS = (
	"payment",
	"provider",
	"region",
	"provider_reference",
	"payment_url",
	"status",
	"amount",
	"currency",
	"refunded_amount",
	"replayed",
)
RECORD_FIELDS = (
	"name",
	"module",
	"request_digest",
	"provider",
	"region",
	"provider_payment_id",
	"payment_url",
	"status",
	"amount",
	"currency",
	"refunded_amount",
	"refunds_json",
)
MAX_AMOUNT = Decimal("1000000000")
MAX_METADATA_FIELDS = 20
MAX_TEXT = 140

_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_MODULE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_FIELD = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CARD_FIELD = re.compile(r"card|pan$|^pan|cvv|cvc|cvn|cid$|security_code|expir|exp_month|exp_year|track")
# A run of 13 to 19 digits, which may be split by spaces or dashes.
_DIGIT_RUN = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")


class PaymentError(ValueError):
	"""The payment request or the provider's answer breaks a payment rule."""


class CardDataError(PaymentError):
	"""Card data came to the SDK. Card data belongs only on the provider's payment page."""


class IdempotencyKeyMissingError(PaymentError):
	"""The key is missing or is not a lowercase UUID 4 (contracts/idempotency.md section 1)."""


class IdempotencyKeyReusedError(PaymentError):
	"""The same key came with other content (contracts/idempotency.md section 5)."""


class PaymentNotFoundError(PaymentError, LookupError):
	"""The payment does not exist or belongs to another module."""


class PaymentProviderChangedError(PaymentError):
	"""The site's region now selects another provider than the one that opened the payment."""

	def __init__(self, opened_by: str, selected: str | None):
		super().__init__(
			f"The payment was opened by {opened_by}, but the site's region now selects {selected or 'no provider'}."
		)
		self.opened_by = opened_by
		self.selected = selected


def _luhn(digits: str) -> bool:
	total = 0
	for position, digit in enumerate(reversed(digits)):
		weighted = int(digit)
		if position % 2:
			weighted = weighted * 2 - 9 if weighted > 4 else weighted * 2
		total += weighted
	return total % 10 == 0


def refuse_card_data(where: str, text: str) -> None:
	"""Raise `CardDataError` when the text holds a number that looks like a card number."""
	for run in _DIGIT_RUN.findall(text):
		if _luhn(re.sub(r"[ -]", "", run)):
			raise CardDataError(f"{where} holds a card number. Card data belongs only on the provider's page.")


def _key(given) -> str:
	if not isinstance(given, str) or not _UUID4.fullmatch(given):
		raise IdempotencyKeyMissingError("idempotency_key must be a lowercase UUID 4.")
	return given


def _module(given) -> str:
	if not isinstance(given, str) or not _MODULE.fullmatch(given):
		raise PaymentError(f"Invalid module name: {given!r}.")
	return given


def _amount(given) -> Decimal:
	try:
		amount = Decimal(str(given).strip())
	except (InvalidOperation, ValueError):
		raise PaymentError(f"Invalid amount: {given!r}.") from None
	if isinstance(given, float) or not amount.is_finite() or amount <= 0 or amount > MAX_AMOUNT:
		raise PaymentError(f"Invalid amount: {given!r}.")
	if amount.as_tuple().exponent < -2:
		raise PaymentError(f"The amount {given!r} has more than two decimals.")
	return amount.quantize(Decimal("0.01"))


def _currency(given) -> str:
	if not isinstance(given, str) or not _CURRENCY.fullmatch(given):
		raise PaymentError(f"Invalid currency code: {given!r}.")
	return given


def _text(name: str, given) -> str:
	if not isinstance(given, str) or not given.strip() or len(given) > MAX_TEXT:
		raise PaymentError(f"{name} must be a text of 1 to {MAX_TEXT} characters.")
	refuse_card_data(name, given)
	return given


def _https_url(name: str, given) -> str:
	parts = urlsplit(given) if isinstance(given, str) else None
	if parts is None or parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
		raise PaymentError(f"{name} must be an https address.")
	return given


def _metadata(given) -> dict:
	if given is None:
		return {}
	if not isinstance(given, Mapping) or len(given) > MAX_METADATA_FIELDS:
		raise PaymentError(f"metadata must be a dict of at most {MAX_METADATA_FIELDS} fields.")
	clean = {}
	for field, field_value in given.items():
		if not isinstance(field, str) or not _FIELD.fullmatch(field):
			raise PaymentError(f"Invalid metadata field: {field!r}.")
		if _CARD_FIELD.search(field):
			raise CardDataError(f"metadata field {field} is card data. Card data belongs only on the provider's page.")
		if not isinstance(field_value, (str, int)) or isinstance(field_value, bool):
			raise PaymentError(f"metadata field {field} must be a text or a whole number.")
		text = str(field_value)
		if len(text) > MAX_TEXT:
			raise PaymentError(f"metadata field {field} is longer than {MAX_TEXT} characters.")
		refuse_card_data(f"metadata field {field}", text)
		clean[field] = field_value
	return clean


def _status(answer) -> str:
	status = answer.get("status") if isinstance(answer, Mapping) else None
	if status not in STATUSES:
		raise PaymentError(f"The provider answered an unknown payment status: {status!r}.")
	return status


def _money(given) -> str:
	"""A stored amount as a text with two decimals. The database may answer a number."""
	return str(Decimal(str(given or "0")).quantize(Decimal("0.01")))


def record_name(module: str, idempotency_key: str) -> str:
	"""The record name for a module and key. The same pair always gives the same record."""
	return hashlib.sha256(f"{module}\n{idempotency_key}".encode()).hexdigest()


def request_digest(**fields) -> str:
	body = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
	return hashlib.sha256(body.encode()).hexdigest()


class PaymentStore(Protocol):
	"""Where the payment records of one site live."""

	def get(self, name: str, *, for_update: bool = False) -> dict | None: ...

	def reserve(self, name: str, values: dict) -> tuple[dict, bool]: ...

	def update(self, name: str, values: dict) -> dict: ...

	def commit(self) -> None: ...


def _row_dict(row) -> dict | None:
	if row is None:
		return None
	if isinstance(row, Mapping):
		return {field: row.get(field) for field in RECORD_FIELDS}
	return {field: getattr(row, field, None) for field in RECORD_FIELDS}


def _is_duplicate_entry(frappe, error: Exception) -> bool:
	duplicate = getattr(frappe, "DuplicateEntryError", None)
	if isinstance(duplicate, type) and isinstance(error, duplicate):
		return True
	check = getattr(getattr(frappe, "db", None), "is_duplicate_entry", None)
	return bool(callable(check) and check(error))


class DatabasePaymentStore:
	"""Keeps the payments in the site's own "PLT Module Payment" table."""

	def __init__(self, runtime=None):
		self._runtime = runtime

	@property
	def frappe(self):
		if self._runtime is not None:
			return self._runtime
		import frappe

		return frappe

	def get(self, name: str, *, for_update: bool = False) -> dict | None:
		row = self.frappe.db.get_value(DOCTYPE, name, list(RECORD_FIELDS), as_dict=True, for_update=for_update)
		return _row_dict(row)

	def reserve(self, name: str, values: dict) -> tuple[dict, bool]:
		"""Write the record and commit it at once. An existing record is returned as it is."""
		frappe = self.frappe
		known = self.get(name)
		if known is not None:
			return known, False
		# A plain row insert: only PaymentService writes this record, after it checked the module and
		# the request. The DocType grants no create right, and the row keeps the name given here.
		document = frappe.get_doc({"doctype": DOCTYPE, "name": name, **values})
		try:
			document.db_insert()
			created = True
		except Exception as error:
			if not _is_duplicate_entry(frappe, error):
				raise
			created = False
		self.commit()  # The key record must be durable before the provider is called (contracts/idempotency.md section 6).
		return self.get(name), created

	def update(self, name: str, values: dict) -> dict:
		self.frappe.db.set_value(DOCTYPE, name, values, update_modified=True)
		return self.get(name)

	def commit(self) -> None:
		self.frappe.db.commit()


class PaymentService:
	"""Starts, reads and refunds module payments with the provider of one region."""

	def __init__(self, registry: ProviderRegistry, region: str | None, store: PaymentStore):
		self._registry = registry
		self._region = region
		self._store = store

	@classmethod
	def current(cls) -> PaymentService:
		"""The service of this site: its installed providers, its data region and its database."""
		return cls(ProviderRegistry.current(), locale_providers.site_region(), DatabasePaymentStore())

	def start(
		self,
		*,
		module: str,
		idempotency_key: str,
		amount,
		currency: str,
		reference: str,
		return_url: str,
		metadata: Mapping | None = None,
	) -> dict:
		module = _module(module)
		idempotency_key = _key(idempotency_key)
		money = _amount(amount)
		currency = _currency(currency)
		reference = _text("reference", reference)
		return_url = _https_url("return_url", return_url)
		extra = _metadata(metadata)
		# Raises ProviderNotFoundError before anything is written.
		entry, served = self._registry.select(KIND, self._region)

		digest = request_digest(
			amount=str(money), currency=currency, reference=reference, return_url=return_url, metadata=extra
		)
		name = record_name(module, idempotency_key)
		row, created = self._store.reserve(
			name,
			{
				"module": module,
				"request_digest": digest,
				"provider": entry.name,
				"region": served,
				"status": "pending",
				"amount": str(money),
				"currency": currency,
				"refunded_amount": "0.00",
				"refunds_json": "{}",
			},
		)
		if not created:
			if row["module"] != module or row["request_digest"] != digest:
				raise IdempotencyKeyReusedError("This idempotency key was used for another payment.")
			if row["provider"] != entry.name:
				raise PaymentProviderChangedError(row["provider"], entry.name)
			if row["provider_payment_id"]:
				return self._view(row, replayed=True)

		provider = self._registry.provider(KIND, self._region)
		answer = provider.start_payment(
			idempotency_key=idempotency_key,
			amount=str(money),
			currency=currency,
			reference=reference,
			return_url=return_url,
			metadata=dict(extra),
		)
		if not isinstance(answer, Mapping):
			raise PaymentError("The provider answered no payment.")
		payment_id = answer.get("payment_id")
		if not isinstance(payment_id, str) or not payment_id or len(payment_id) > MAX_TEXT:
			raise PaymentError("The provider answered no payment id.")
		refuse_card_data("The provider's payment id", payment_id)
		payment_url = _https_url("The provider's payment_url", answer.get("payment_url"))
		row = self._store.update(
			name,
			{"provider_payment_id": payment_id, "payment_url": payment_url, "status": _status(answer)},
		)
		self._store.commit()
		return self._view(row, replayed=not created)

	def status(self, *, module: str, payment: str) -> dict:
		row = self._own_row(module, payment)
		if not row["provider_payment_id"]:
			return self._view(row)
		provider = self._provider_of(row)
		status = _status(provider.payment_status(row["provider_payment_id"]))
		if status != row["status"]:
			row = self._store.update(row["name"], {"status": status})
		return self._view(row)

	def refund(self, *, module: str, payment: str, amount, idempotency_key: str) -> dict:
		idempotency_key = _key(idempotency_key)
		money = _amount(amount)
		row = self._own_row(module, payment, for_update=True)
		refunds = json.loads(row["refunds_json"] or "{}")
		if idempotency_key in refunds:
			if Decimal(refunds[idempotency_key]) != money:
				raise IdempotencyKeyReusedError("This idempotency key was used for another refund.")
			return self._view(row, replayed=True)
		if not row["provider_payment_id"]:
			raise PaymentError("The payment was not opened by the provider, so nothing can be refunded.")
		refunded = Decimal(_money(row["refunded_amount"]))
		if refunded + money > Decimal(_money(row["amount"])):
			raise PaymentError("The refunds would pass the amount of the payment.")
		provider = self._provider_of(row)
		status = _status(
			provider.refund(
				row["provider_payment_id"], amount=str(money), currency=row["currency"], idempotency_key=idempotency_key
			)
		)
		if status not in REFUNDABLE | {"refunded"}:
			raise PaymentError(f"The provider did not refund the payment. Its status is {status}.")
		refunds[idempotency_key] = str(money)
		row = self._store.update(
			row["name"],
			{
				"status": status,
				"refunded_amount": str(refunded + money),
				"refunds_json": json.dumps(refunds, sort_keys=True),
			},
		)
		self._store.commit()
		return self._view(row)

	def _own_row(self, module: str, payment, *, for_update: bool = False) -> dict:
		module = _module(module)
		row = self._store.get(payment, for_update=for_update) if isinstance(payment, str) and payment else None
		if row is None or row["module"] != module:
			raise PaymentNotFoundError("No such payment for this module.")
		return row

	def _provider_of(self, row: dict) -> locale_providers.PaymentProvider:
		"""The provider that opened the payment. The region may not have moved to another one."""
		try:
			entry, _served = self._registry.select(KIND, self._region)
		except ProviderNotFoundError:
			raise PaymentProviderChangedError(row["provider"], None) from None
		if entry.name != row["provider"]:
			raise PaymentProviderChangedError(row["provider"], entry.name)
		return self._registry.provider(KIND, self._region)

	@staticmethod
	def _view(row: dict, *, replayed: bool = False) -> dict:
		return {
			"payment": row["name"],
			"provider": row["provider"],
			"region": row["region"],
			"provider_reference": row["provider_payment_id"],
			"payment_url": row["payment_url"],
			"status": row["status"],
			"amount": _money(row["amount"]),
			"currency": row["currency"],
			"refunded_amount": _money(row["refunded_amount"]),
			"replayed": replayed,
		}


def start_payment(**request) -> dict:
	"""Start a payment for a module with the provider of the site's region. See the module text."""
	return PaymentService.current().start(**request)


def payment_status(*, module: str, payment: str) -> dict:
	"""Read the payment's status from the provider that opened it."""
	return PaymentService.current().status(module=module, payment=payment)


def refund_payment(*, module: str, payment: str, amount, idempotency_key: str) -> dict:
	"""Refund part or all of a payment once per key."""
	return PaymentService.current().refund(module=module, payment=payment, amount=amount, idempotency_key=idempotency_key)
