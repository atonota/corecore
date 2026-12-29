# SPDX-License-Identifier: MIT
"""Reseller commission settings, ledger entries and domain service (CC-P340).

Commission rates live in dated `PLT Reseller Commission Rate` records, seeded initially from
`commission_rates.json` without hardcoding any percentage in Python source code.

Each paid customer invoice of a customer linked in `PLT Reseller Customer Link` writes an
immutable `Earned` row in `PLT Reseller Commission Entry` calculated on the tax-exclusive net
amount and freezes the applied percentage and earned amount. Refunding an invoice writes an
immutable `Reversal` row using that invoice's original frozen percentage.

Responsibilities are split across three modules (CC-P500). `commission_model` holds rules, records
and ports. `commission_stores` holds caller contexts and store adapters. This module holds the
domain service, its default composition and the endpoint adapters. It also re-exports every name
of the two other modules, so existing imports keep working.
"""

from __future__ import annotations

import threading
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import frappe

from platform_core.reseller import customers
from platform_core.reseller.commission_model import (
	CENT,
	CURRENCY_PATTERN,
	ENTRY_DOCTYPE,
	HUNDRED,
	ISO_DATE_PATTERN,
	LINK_DOCTYPE,
	MAX_NOTE_LENGTH,
	MAX_PAGE_LENGTH,
	MAX_PERCENT,
	MAX_START_OFFSET,
	MAX_TEXT_LENGTH,
	PLATFORM_OPERATOR_ROLE,
	RATE_DOCTYPE,
	RESELLER_ADMIN_ROLE,
	SEED_FILE,
	TRANSLATION_CONTEXT,
	ZERO,
	CommissionEntry,
	CommissionEntryNotFoundError,
	CommissionEntryStore,
	CommissionRateNotConfiguredError,
	CommissionRateSetting,
	CommissionRateStore,
	CommissionValidationError,
	CustomerLinkStore,
	InvalidPaginationError,
	ResellerAccessDeniedError,
	ResellerCallContext,
	ResellerCommissionError,
	_clean_currency,
	_clean_identifier,
	_clean_optional_text,
	_earned_entry_key,
	_format_decimal,
	_parse_exact_decimal,
	_parse_iso_date,
	_parse_whole,
	_reversal_entry_key,
	load_seed_commission_rates,
)
from platform_core.reseller.commission_stores import (
	_ENTRY_FIELDS,
	DatabaseCommissionEntryStore,
	DatabaseCommissionRateStore,
	DatabaseCustomerLinkStore,
	FrappeResellerCallContext,
	InMemoryCommissionEntryStore,
	InMemoryCommissionRateStore,
	InMemoryCustomerLinkStore,
	StaticResellerCallContext,
	_entry_from_row,
	_is_duplicate_entry,
	_read_field,
)


class ResellerCommissionService:
	"""Domain service managing dated commission rates, earned rows, clawbacks and reseller listing."""

	def __init__(
		self,
		*,
		context: ResellerCallContext,
		link_store: CustomerLinkStore,
		rate_store: CommissionRateStore,
		entry_store: CommissionEntryStore,
	) -> None:
		if not all(
			callable(getattr(context, method_name, None))
			for method_name in ("current_user", "current_roles", "current_site")
		):
			raise TypeError("ResellerCommissionService requires a valid ResellerCallContext.")
		if not callable(getattr(link_store, "find_reseller", None)):
			raise TypeError("ResellerCommissionService requires a valid CustomerLinkStore.")
		if not all(
			callable(getattr(rate_store, method_name, None))
			for method_name in ("count", "seed_if_empty", "add_rate", "rate_for_date")
		):
			raise TypeError("ResellerCommissionService requires a valid CommissionRateStore.")
		if not all(
			callable(getattr(entry_store, method_name, None))
			for method_name in (
				"find_by_key",
				"find_earned",
				"list_reversals",
				"save_entry",
				"list_for_reseller",
			)
		):
			raise TypeError("ResellerCommissionService requires a valid CommissionEntryStore.")

		self._context = context
		self._link_store = link_store
		self._rate_store = rate_store
		self._entry_store = entry_store
		self._lock = threading.RLock()

	def _require_role(self, required_role: str) -> None:
		user = self._context.current_user()
		if not user or user == "Guest":
			raise ResellerAccessDeniedError("You are not permitted to do this.")
		if required_role not in set(self._context.current_roles()):
			raise ResellerAccessDeniedError("You are not permitted to do this.")

	def ensure_initial_rates(self) -> None:
		self._rate_store.seed_if_empty(load_seed_commission_rates())

	def set_commission_rate(
		self,
		commission_rate: Any,
		*,
		effective_from: Any = None,
		decision_note: Any = "",
	) -> CommissionRateSetting:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		parsed_rate = _parse_exact_decimal(commission_rate, "Commission rate")
		if parsed_rate < ZERO or parsed_rate > MAX_PERCENT:
			raise CommissionValidationError("Commission rate must be between 0.00 and 100.00.")
		effective_date = _parse_iso_date(effective_from, "Effective date")
		cleaned_note = _clean_optional_text(
			decision_note,
			"Decision note",
			max_length=MAX_NOTE_LENGTH,
		)
		self.ensure_initial_rates()
		return self._rate_store.add_rate(
			effective_from=effective_date,
			commission_rate=parsed_rate,
			decision_note=cleaned_note,
		)

	def record_paid_invoice(
		self,
		*,
		customer_tenant: Any,
		invoice_number: Any,
		net_amount: Any,
		currency: Any = "TRY",
		paid_on: Any = None,
		payment_reference: Any = "",
		seed_defaults: bool = True,
	) -> CommissionEntry | None:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		cleaned_customer = _clean_identifier(customer_tenant, "Customer tenant")
		cleaned_invoice = _clean_identifier(invoice_number, "Invoice number")
		parsed_net = _parse_exact_decimal(net_amount, "Invoice net amount")
		if parsed_net <= ZERO:
			raise CommissionValidationError("Invoice net amount must be greater than zero.")
		cleaned_currency = _clean_currency(currency)
		payment_date = _parse_iso_date(paid_on, "Payment date")
		cleaned_ref = _clean_optional_text(
			payment_reference,
			"Payment reference",
			max_length=MAX_TEXT_LENGTH,
		)

		reseller_site = self._link_store.find_reseller(cleaned_customer)
		if not reseller_site:
			return None

		with self._lock:
			if seed_defaults:
				self.ensure_initial_rates()
			existing = self._entry_store.find_earned(cleaned_invoice)
			if existing is not None:
				if (
					existing.customer_tenant != cleaned_customer
					or existing.reseller_tenant != reseller_site
					or existing.currency != cleaned_currency
					or existing.net_amount != parsed_net
					or existing.occurred_on != payment_date
				):
					raise CommissionValidationError(
						"Invoice number is already recorded with different payment values."
					)
				return existing

			rate_setting = self._rate_store.rate_for_date(payment_date)
			if rate_setting is None:
				raise CommissionRateNotConfiguredError(
					"No reseller commission rate is configured for the payment date."
				)

			earned_commission = (
				parsed_net * rate_setting.commission_rate / HUNDRED
			).quantize(CENT, rounding=ROUND_HALF_UP)

			return self._entry_store.save_entry(
				entry_key=_earned_entry_key(cleaned_invoice),
				reseller_tenant=reseller_site,
				customer_tenant=cleaned_customer,
				invoice_number=cleaned_invoice,
				entry_type="Earned",
				currency=cleaned_currency,
				net_amount=parsed_net,
				commission_rate=rate_setting.commission_rate,
				commission_amount=earned_commission,
				occurred_on=payment_date,
				payment_reference=cleaned_ref,
			)

	def record_invoice_refund(
		self,
		*,
		invoice_number: Any,
		refund_reference: Any = "",
		refunded_on: Any = None,
		net_amount: Any = None,
	) -> CommissionEntry:
		self._require_role(PLATFORM_OPERATOR_ROLE)
		cleaned_invoice = _clean_identifier(invoice_number, "Invoice number")
		refund_date = _parse_iso_date(refunded_on, "Refund date")
		cleaned_ref = _clean_optional_text(
			refund_reference,
			"Refund reference",
			max_length=MAX_TEXT_LENGTH,
		)
		requested_net: Decimal | None = None
		if net_amount not in (None, ""):
			requested_net = _parse_exact_decimal(net_amount, "Refund net amount")
			if requested_net <= ZERO:
				raise CommissionValidationError("Refund net amount must be greater than zero.")

		with self._lock:
			earned = self._entry_store.find_earned(cleaned_invoice)
			if earned is None:
				raise CommissionEntryNotFoundError("No earned commission entry exists for this invoice.")

			default_ref = "full" if requested_net is None else f"net:{_format_decimal(requested_net)}"
			effective_ref = cleaned_ref or default_ref
			reversal_key = _reversal_entry_key(cleaned_invoice, effective_ref)
			existing = self._entry_store.find_by_key(reversal_key)
			if existing is not None:
				if requested_net is not None and -existing.net_amount != requested_net:
					raise CommissionValidationError(
						"Refund reference was already used with a different refund amount."
					)
				return existing

			prior_reversals = self._entry_store.list_reversals(cleaned_invoice)
			reversed_net = sum((-row.net_amount for row in prior_reversals), ZERO)
			reversed_commission = sum((-row.commission_amount for row in prior_reversals), ZERO)
			remaining_net = earned.net_amount - reversed_net
			remaining_commission = earned.commission_amount - reversed_commission

			if remaining_net <= ZERO or remaining_commission <= ZERO:
				raise CommissionValidationError("This invoice commission has already been reversed.")

			if requested_net is None or requested_net == remaining_net:
				refund_net = remaining_net
				refund_commission = remaining_commission
			elif requested_net > remaining_net:
				raise CommissionValidationError(
					"Refund net amount exceeds the remaining unreversed invoice net amount."
				)
			else:
				refund_net = requested_net
				calculated = (refund_net * earned.commission_rate / HUNDRED).quantize(
					CENT,
					rounding=ROUND_HALF_UP,
				)
				refund_commission = min(remaining_commission, calculated)

			return self._entry_store.save_entry(
				entry_key=reversal_key,
				reseller_tenant=earned.reseller_tenant,
				customer_tenant=earned.customer_tenant,
				invoice_number=cleaned_invoice,
				entry_type="Reversal",
				currency=earned.currency,
				net_amount=-refund_net,
				commission_rate=earned.commission_rate,
				commission_amount=-refund_commission,
				occurred_on=refund_date,
				payment_reference=cleaned_ref,
			)

	def list_commissions(
		self,
		start: object = 0,
		page_length: object = MAX_PAGE_LENGTH,
	) -> list[dict[str, str]]:
		self._require_role(RESELLER_ADMIN_ROLE)
		site = self._context.current_site()
		if not site:
			raise ResellerAccessDeniedError("You are not permitted to do this.")
		start_offset = _parse_whole(
			0 if start in (None, "") else start,
			"start",
			0,
			MAX_START_OFFSET,
		)
		limit_length = _parse_whole(
			MAX_PAGE_LENGTH if page_length in (None, "") else page_length,
			"page_length",
			1,
			MAX_PAGE_LENGTH,
		)
		entries = self._entry_store.list_for_reseller(
			site,
			start=start_offset,
			page_length=limit_length,
		)
		return [entry.to_dict() for entry in entries]


def default_commission_service() -> ResellerCommissionService:
	"""Compose `ResellerCommissionService` with active Frappe site database adapters."""
	return ResellerCommissionService(
		context=FrappeResellerCallContext(),
		link_store=DatabaseCustomerLinkStore(),
		rate_store=DatabaseCommissionRateStore(),
		entry_store=DatabaseCommissionEntryStore(),
	)


def ensure_commission_rates() -> None:
	"""Seed initial dated commission rate settings on install or migrate when the table is empty."""
	DatabaseCommissionRateStore().seed_if_empty(load_seed_commission_rates())


def _translate_and_throw(error: ResellerCommissionError) -> None:
	if isinstance(error, ResellerAccessDeniedError):
		frappe.throw(
			frappe._("You are not permitted to do this."),
			frappe.PermissionError,
		)
	if isinstance(error, InvalidPaginationError):
		frappe.throw(
			frappe._(str(error), context=TRANSLATION_CONTEXT),
			customers.InvalidInput,
		)
	if isinstance(error, CommissionEntryNotFoundError):
		frappe.throw(
			frappe._("No earned commission entry exists for this invoice.", context=TRANSLATION_CONTEXT),
			frappe.DoesNotExistError,
		)
	frappe.throw(
		frappe._(str(error), context=TRANSLATION_CONTEXT),
		frappe.ValidationError,
	)


def list_commissions_endpoint(start: object = 0, page_length: object = MAX_PAGE_LENGTH) -> list[dict]:
	try:
		return default_commission_service().list_commissions(start=start, page_length=page_length)
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return []


def set_commission_rate_endpoint(
	commission_rate: object = "",
	effective_from: object = None,
	decision_note: object = "",
) -> dict:
	try:
		record = default_commission_service().set_commission_rate(
			commission_rate,
			effective_from=effective_from,
			decision_note=decision_note,
		)
		return record.to_dict()
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return {}


def record_paid_invoice_endpoint(
	customer_tenant: object = "",
	invoice_number: object = "",
	net_amount: object = "",
	currency: object = "TRY",
	paid_on: object = None,
	payment_reference: object = "",
) -> dict | None:
	try:
		entry = default_commission_service().record_paid_invoice(
			customer_tenant=customer_tenant,
			invoice_number=invoice_number,
			net_amount=net_amount,
			currency=currency,
			paid_on=paid_on,
			payment_reference=payment_reference,
		)
		return entry.to_dict() if entry is not None else None
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return None


def record_invoice_refund_endpoint(
	invoice_number: object = "",
	refund_reference: object = "",
	refunded_on: object = None,
	net_amount: object = None,
) -> dict:
	try:
		entry = default_commission_service().record_invoice_refund(
			invoice_number=invoice_number,
			refund_reference=refund_reference,
			refunded_on=refunded_on,
			net_amount=net_amount,
		)
		return entry.to_dict()
	except ResellerCommissionError as error:
		_translate_and_throw(error)
		return {}
