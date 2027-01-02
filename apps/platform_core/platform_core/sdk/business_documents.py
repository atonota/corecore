# SPDX-License-Identifier: MIT
"""Open contract for sales and purchase records of a business application (CC-P379).

A module asks for a draft customer, supplier, quotation, order, invoice or payment through
`BusinessDocuments`. The core knows only this contract. It never imports a business application.

A separate app connects the contract to a business application. It names its gateway class in its
own `hooks.py`:

	business_document_gateway = "erpnext_bridge.gateway.ErpnextDocumentGateway"

Every request carries an operation key: a lowercase UUID 4 that the module makes once per user
action. The gateway opens at most one record per key. A repeated request with the same key and
the same values returns the first record's name. The same key with other values is refused with
`OperationKeyReusedError`.

When no gateway is installed on the site, the request is refused with
`BusinessBackendUnavailableError`. Its `reason` is `backend_not_installed`. The site keeps working:
nothing here runs at import time or during installation.

Amounts and quantities are decimal text. Dates are ISO dates. A float never takes part.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

GATEWAY_HOOK = "business_document_gateway"

CUSTOMER = "customer"
SUPPLIER = "supplier"
QUOTATION = "quotation"
SALES_ORDER = "sales_order"
PURCHASE_ORDER = "purchase_order"
SALES_INVOICE = "sales_invoice"
PURCHASE_INVOICE = "purchase_invoice"
PAYMENT = "payment"

NOT_INSTALLED = "backend_not_installed"
AMBIGUOUS_BACKEND = "backend_ambiguous"

OPERATION_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
MAX_TEXT = 140
MAX_LINES = 500

# Field rules per kind: (required fields, optional fields). Line items are a separate field.
_PARTY_FIELDS = {"tax_id"}
_DOCUMENT_FIELDS = {"company", "currency"}
# ERPNext decides the discount of a coupon; the contract only forwards the code (CC-P702).
_SALES_FIELDS = _DOCUMENT_FIELDS | {"coupon_code"}
KIND_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
	CUSTOMER: (frozenset({"party_name"}), frozenset(_PARTY_FIELDS | {"party_type"})),
	SUPPLIER: (frozenset({"party_name"}), frozenset(_PARTY_FIELDS)),
	QUOTATION: (frozenset({"customer", "items"}), frozenset(_SALES_FIELDS | {"valid_until"})),
	SALES_ORDER: (frozenset({"customer", "items", "delivery_date"}), frozenset(_SALES_FIELDS)),
	PURCHASE_ORDER: (frozenset({"supplier", "items", "schedule_date"}), frozenset(_DOCUMENT_FIELDS)),
	SALES_INVOICE: (
		frozenset({"customer", "items"}),
		frozenset(_SALES_FIELDS | {"due_date", "posting_date", "remarks"}),
	),
	PURCHASE_INVOICE: (
		frozenset({"supplier", "items"}),
		frozenset(_DOCUMENT_FIELDS | {"due_date", "posting_date", "bill_no", "remarks"}),
	),
	PAYMENT: (
		frozenset({"direction", "party_kind", "party", "amount", "account"}),
		frozenset({"company", "reference", "posting_date", "remarks"}),
	),
}
KINDS = frozenset(KIND_FIELDS)
DATE_FIELDS = frozenset({"valid_until", "delivery_date", "schedule_date", "due_date", "posting_date"})
CHOICES = {
	"party_type": frozenset({"company", "individual"}),
	"direction": frozenset({"receive", "pay"}),
	"party_kind": frozenset({CUSTOMER, SUPPLIER}),
}
LINE_REQUIRED = frozenset({"item_code", "qty"})
LINE_OPTIONAL = frozenset({"rate", "description"})


class BusinessDocumentError(Exception):
	"""Base error of the contract. `reason` is a stable code; the message is English source text."""

	http_status_code = 417
	reason = "invalid_request"

	def __init__(self, message: str, *, reason: str | None = None):
		super().__init__(message)
		if reason:
			self.reason = reason


class BusinessDocumentRequestError(BusinessDocumentError):
	"""The request does not follow the contract. Nothing was written."""


class BusinessBackendUnavailableError(BusinessDocumentError):
	"""No business application serves this site. Nothing was written."""

	http_status_code = 503
	reason = NOT_INSTALLED


class OperationKeyReusedError(BusinessDocumentError):
	"""The operation key was used before with other values. Nothing was written."""

	http_status_code = 422
	reason = "operation_key_reused"


@dataclass(frozen=True, slots=True)
class DraftRequest:
	"""One checked request. `values` holds only contract fields in plain JSON types."""

	kind: str
	operation_key: str
	values: Mapping[str, object]
	module: str
	digest: str = field(default="")


@dataclass(frozen=True, slots=True)
class DraftReceipt:
	"""The record that serves the operation key. `replayed` is True when it existed before."""

	kind: str
	name: str
	operation_key: str
	replayed: bool = False


class BusinessDocumentGateway(Protocol):
	"""What a business application bridge provides. It must open at most one record per key."""

	def create_draft(self, request: DraftRequest) -> DraftReceipt:
		"""Open the record as a draft, or return the record an earlier call opened for the key."""
		...


def _text(values: Mapping[str, object], name: str, *, required: bool) -> str | None:
	raw = values.get(name)
	if raw is None and not required:
		return None
	if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_TEXT:
		raise BusinessDocumentRequestError(f"The {name} value must be text of 1 to {MAX_TEXT} characters.")
	return raw.strip()


def _decimal(raw: object, name: str, *, positive: bool) -> str:
	if isinstance(raw, bool) or not isinstance(raw, str | int | Decimal):
		raise BusinessDocumentRequestError(f"The {name} value must be a decimal number written as text.")
	try:
		number = Decimal(str(raw).strip())
	except InvalidOperation as error:
		raise BusinessDocumentRequestError(
			f"The {name} value must be a decimal number written as text."
		) from error
	if not number.is_finite() or number < 0 or (positive and number == 0):
		limit = "above zero" if positive else "zero or more"
		raise BusinessDocumentRequestError(f"The {name} value must be {limit}.")
	return str(number)


def _date(raw: object, name: str) -> str:
	message = f"The {name} value must be an ISO date such as 2026-12-28."
	if not isinstance(raw, str):
		raise BusinessDocumentRequestError(message)
	try:
		return date.fromisoformat(raw).isoformat()
	except ValueError as error:
		raise BusinessDocumentRequestError(message) from error


def _lines(raw: object) -> list[dict[str, str]]:
	if not isinstance(raw, list | tuple) or not raw or len(raw) > MAX_LINES:
		raise BusinessDocumentRequestError(f"The items value must list 1 to {MAX_LINES} lines.")
	lines = []
	for row in raw:
		if not isinstance(row, Mapping):
			raise BusinessDocumentRequestError("Each item line must be an object.")
		unknown = set(row) - LINE_REQUIRED - LINE_OPTIONAL
		if unknown:
			raise BusinessDocumentRequestError(f"Item lines do not accept: {', '.join(sorted(unknown))}.")
		line = {
			"item_code": _text(row, "item_code", required=True),
			"qty": _decimal(row.get("qty"), "qty", positive=True),
		}
		if row.get("rate") is not None:
			line["rate"] = _decimal(row["rate"], "rate", positive=False)
		if row.get("description") is not None:
			line["description"] = _text(row, "description", required=True)
		lines.append(line)
	return lines


def normalize(kind: object, values: object) -> dict[str, object]:
	"""Check `values` against the contract of `kind` and return them in canonical form."""
	if kind not in KINDS:
		raise BusinessDocumentRequestError(f"Unknown record kind. Use one of: {', '.join(sorted(KINDS))}.")
	if not isinstance(values, Mapping):
		raise BusinessDocumentRequestError("The values must be an object.")
	required, optional = KIND_FIELDS[kind]
	unknown = set(values) - required - optional
	if unknown:
		raise BusinessDocumentRequestError(
			f"The {kind} contract does not accept: {', '.join(sorted(unknown))}."
		)
	missing = sorted(name for name in required if values.get(name) in (None, "", [], ()))
	if missing:
		raise BusinessDocumentRequestError(f"The {kind} contract needs: {', '.join(missing)}.")
	checked: dict[str, object] = {}
	for name in sorted(required | optional):
		if values.get(name) is None:
			continue
		if name == "items":
			checked[name] = _lines(values[name])
		elif name == "amount":
			checked[name] = _decimal(values[name], name, positive=True)
		elif name in DATE_FIELDS:
			checked[name] = _date(values[name], name)
		else:
			text = _text(values, name, required=True)
			if name in CHOICES and text not in CHOICES[name]:
				raise BusinessDocumentRequestError(
					f"The {name} value must be one of: {', '.join(sorted(CHOICES[name]))}."
				)
			checked[name] = text
	return checked


def request_digest(kind: str, values: Mapping[str, object]) -> str:
	"""SHA-256 of the kind and the canonical values. Equal requests have equal digests."""
	text = json.dumps(
		{"kind": kind, "values": values}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
	)
	return hashlib.sha256(text.encode()).hexdigest()


class BusinessDocuments:
	"""The service a module uses. The gateway comes in through the constructor."""

	def __init__(self, gateway: BusinessDocumentGateway | None):
		self._gateway = gateway

	@property
	def available(self) -> bool:
		return self._gateway is not None

	def create_draft(
		self, kind: str, operation_key: str, values: Mapping[str, object], *, module: str
	) -> DraftReceipt:
		"""Open one draft record of `kind` for `operation_key`, or return the earlier one."""
		if not isinstance(operation_key, str) or not OPERATION_KEY.fullmatch(operation_key):
			raise BusinessDocumentRequestError(
				"Every request needs an operation key: a lowercase UUID 4.", reason="operation_key_missing"
			)
		if not isinstance(module, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", module):
			raise BusinessDocumentRequestError("The calling module must give its technical name.")
		checked = normalize(kind, values)
		if self._gateway is None:
			raise BusinessBackendUnavailableError(
				f"ERPNext is not installed on this site. The {kind} record was not created."
			)
		request = DraftRequest(
			kind=kind,
			operation_key=operation_key,
			values=checked,
			module=module,
			digest=request_digest(kind, checked),
		)
		receipt = self._gateway.create_draft(request)
		if (
			not isinstance(receipt, DraftReceipt)
			or receipt.kind != kind
			or receipt.operation_key != operation_key
		):
			raise TypeError("The business document gateway returned a receipt for another request.")
		return receipt


def resolve_gateway(paths: list[str], loader: Callable[[str], object]) -> BusinessDocumentGateway | None:
	"""Build the single gateway named by the installed apps, or None when no app names one."""
	unique = list(dict.fromkeys(path for path in paths if isinstance(path, str) and path))
	if not unique:
		return None
	if len(unique) > 1:
		raise BusinessBackendUnavailableError(
			"More than one business application bridge is installed on this site.", reason=AMBIGUOUS_BACKEND
		)
	gateway_class = loader(unique[0])
	return gateway_class()


def current_business_documents() -> BusinessDocuments:
	"""The service for the current site. Only apps installed on this site add a gateway."""
	import frappe

	return BusinessDocuments(resolve_gateway(frappe.get_hooks(GATEWAY_HOOK) or [], frappe.get_attr))
