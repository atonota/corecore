# SPDX-License-Identifier: AGPL-3.0
"""CC-P349 (SA-21, K-13): customer credit accounting classification, refund and export.

Customer credit is recorded as a received advance (`advance_receipt`). Credit that the seller gives
for free is not an advance, so it has its own kind (`gift_credit`). Applying credit to an
invoice transfers that amount to revenue (`revenue_transfer`). Refunding credit deducts from the
unallocated advance balance (`credit_refund`).

Each movement reads its accounting class name (or chart-of-accounts code) from ``Press Settings``
so the certified public accountant can change the account code without code edits. The accounting
export emits each credit movement on its own separate row without connecting to external accounting
software.

Credit pays the invoice total with VAT. ``vat_amount`` gives the VAT part of that movement. The
``discount_amount`` gives the gift credit that lowered the price when the invoice was issued. The
rest is the net service amount. When the invoice is cancelled, the returned credit rows carry both
parts with a minus sign.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

import frappe
from frappe import _

from press_tr.credit_sources import GIFT_CREDIT_SOURCES
from press_tr.press_billing.ops import (
	ALLOWED_CREDIT_SOURCES,
	BALANCE_TRANSACTION_DOCTYPE,
	BANK_TRANSFER_CREDIT_SOURCE,
	DEFAULT_CURRENCY,
	ISO_DATE,
	MAX_IDENTIFIER_LENGTH,
	format_operator_comment,
	parse_positive_amount,
	require_credit_source,
	require_reason,
	stored_money,
)

SETTINGS_DOCTYPE = "Press Settings"
ADVANCE_RECEIPT = "advance_receipt"
REVENUE_TRANSFER = "revenue_transfer"
CREDIT_REFUND = "credit_refund"
GIFT_CREDIT = "gift_credit"
MOVEMENT_KINDS = (ADVANCE_RECEIPT, REVENUE_TRANSFER, CREDIT_REFUND, GIFT_CREDIT)

DEFAULT_ADVANCE_RECEIPT_CLASS = "Advance Receipt"
DEFAULT_REVENUE_TRANSFER_CLASS = "Revenue Transfer"
DEFAULT_CREDIT_REFUND_CLASS = "Credit Refund"
DEFAULT_GIFT_CREDIT_CLASS = "Gift Credit"

ADVANCE_RECEIPT_CLASS_FIELD = "ptr_advance_receipt_class"
REVENUE_TRANSFER_CLASS_FIELD = "ptr_revenue_transfer_class"
CREDIT_REFUND_CLASS_FIELD = "ptr_credit_refund_class"
GIFT_CREDIT_CLASS_FIELD = "ptr_gift_credit_class"

ACCOUNTING_KIND_FIELD = "ptr_accounting_kind"
ACCOUNTING_CLASS_FIELD = "ptr_accounting_class"
# ``press_tr.invoice_tax`` writes both when credit pays the invoice of a team in Turkey. It writes
# them with a minus sign when that invoice is cancelled.
VAT_AMOUNT_FIELD = "ptr_vat_amount"
DISCOUNT_AMOUNT_FIELD = "ptr_discount_amount"

EXPORT_COLUMNS = (
	"transaction",
	"recorded_on",
	"team",
	"movement_kind",
	"accounting_class",
	"amount",
	"signed_amount",
	"currency",
	"invoice",
	"source",
	"description",
	"vat_amount",
	"discount_amount",
)
CSV_FORMATS = {
	"csv": (",", "."),
	"csv_semicolon": (";", ","),
}
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
DEFAULT_EXPORT_LIMIT = 500
MAX_EXPORT_LIMIT = 1000
ZERO_AMOUNT = Decimal("0.00")


class MissingServiceError(TypeError):
	"""Raised when a required service collaborator is omitted from a constructor."""


class CreditRefundExceedsBalanceError(frappe.ValidationError):
	"""The requested credit refund exceeds the team's unallocated credit balance."""

	http_status_code = 422


def clean_accounting_class_label(raw_label: object, fallback: str) -> str:
	"""Validate and trim one configured accounting class name, or return `fallback` when blank."""
	if raw_label is None:
		return fallback
	if not isinstance(raw_label, str):
		frappe.throw(
			_("Enter a valid accounting class name without control characters.", context="press_tr"),
			frappe.ValidationError,
		)
	if any(ord(character) < 32 or ord(character) == 127 for character in raw_label):
		frappe.throw(
			_("Enter a valid accounting class name without control characters.", context="press_tr"),
			frappe.ValidationError,
		)
	trimmed = raw_label.strip()
	if not trimmed:
		return fallback
	if len(trimmed) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(
			_("Enter a valid accounting class name without control characters.", context="press_tr"),
			frappe.ValidationError,
		)
	return trimmed


def parse_optional_date(raw_date: str | None) -> str | None:
	if raw_date in (None, ""):
		return None
	message = _("Enter export filter dates as YYYY-MM-DD.", context="press_tr")
	if not isinstance(raw_date, str) or not ISO_DATE.fullmatch(raw_date.strip()):
		frappe.throw(message, frappe.ValidationError)
	cleaned = raw_date.strip()
	try:
		return date.fromisoformat(cleaned).isoformat()
	except ValueError:
		frappe.throw(message, frappe.ValidationError)


def parse_export_limit(raw_limit: int | str | None) -> int:
	if raw_limit in (None, ""):
		return DEFAULT_EXPORT_LIMIT
	if isinstance(raw_limit, bool):
		frappe.throw(_("Enter an export row limit between 1 and 1000.", context="press_tr"), frappe.ValidationError)
	try:
		parsed = int(raw_limit)
	except (TypeError, ValueError):
		frappe.throw(_("Enter an export row limit between 1 and 1000.", context="press_tr"), frappe.ValidationError)
	if not 1 <= parsed <= MAX_EXPORT_LIMIT:
		frappe.throw(_("Enter an export row limit between 1 and 1000.", context="press_tr"), frappe.ValidationError)
	return parsed


def require_csv_format(raw_format: str | None) -> str:
	chosen = "csv" if raw_format in (None, "") else raw_format
	if not isinstance(chosen, str) or chosen not in CSV_FORMATS:
		frappe.throw(_("Choose a supported accounting export format.", context="press_tr"), frappe.ValidationError)
	return chosen


def read_field(record: object, field_name: str, default=None):
	if isinstance(record, Mapping):
		return record.get(field_name, default)
	getter = getattr(record, "get", None)
	if callable(getter):
		return getter(field_name, default)
	return getattr(record, field_name, default)


@dataclass(frozen=True, slots=True)
class CreditAccountingSettings:
	"""Configured accounting class names for the customer credit movements."""

	advance_receipt_class: str = DEFAULT_ADVANCE_RECEIPT_CLASS
	revenue_transfer_class: str = DEFAULT_REVENUE_TRANSFER_CLASS
	credit_refund_class: str = DEFAULT_CREDIT_REFUND_CLASS
	gift_credit_class: str = DEFAULT_GIFT_CREDIT_CLASS

	def class_for(self, movement_kind: str) -> str:
		if movement_kind == ADVANCE_RECEIPT:
			return self.advance_receipt_class
		if movement_kind == REVENUE_TRANSFER:
			return self.revenue_transfer_class
		if movement_kind == CREDIT_REFUND:
			return self.credit_refund_class
		if movement_kind == GIFT_CREDIT:
			return self.gift_credit_class
		raise ValueError(f"Unknown credit movement kind: {movement_kind!r}")

	def as_dict(self) -> dict[str, str]:
		return {
			ADVANCE_RECEIPT: self.advance_receipt_class,
			REVENUE_TRANSFER: self.revenue_transfer_class,
			CREDIT_REFUND: self.credit_refund_class,
			GIFT_CREDIT: self.gift_credit_class,
		}


class CreditAccountingSettingsStore(Protocol):
	"""Read-only port returning the active credit accounting class configuration."""

	def load(self) -> CreditAccountingSettings: ...


class CreditAccountingLedger(Protocol):
	"""Persistence port for credit refunds and submitted credit movement queries."""

	def record_credit_refund(
		self,
		*,
		team_document,
		amount: Decimal,
		source: str,
		reason: str,
		operator_user: str,
	): ...

	def list_submitted_transactions(
		self,
		*,
		team_name: str | None = None,
		start_date: str | None = None,
		end_date: str | None = None,
		limit: int = DEFAULT_EXPORT_LIMIT,
	) -> Sequence[Mapping[str, object]]: ...


class FrappeCreditAccountingSettingsStore:
	"""Reads configured credit accounting class names from ``Press Settings``."""

	def __init__(self, framework) -> None:
		if framework is None or getattr(framework, "db", None) is None:
			raise MissingServiceError("FrappeCreditAccountingSettingsStore requires a Frappe database service.")
		self._framework = framework

	def _raw_single(self, field_name: str):
		database = self._framework.db
		single_reader = getattr(database, "get_single_value", None)
		if callable(single_reader):
			return single_reader(SETTINGS_DOCTYPE, field_name)
		singles_dict_reader = getattr(database, "get_singles_dict", None)
		if callable(singles_dict_reader):
			singles = singles_dict_reader(SETTINGS_DOCTYPE) or {}
			return singles.get(field_name)
		field_reader = getattr(database, "get_value", None)
		if callable(field_reader):
			return field_reader(SETTINGS_DOCTYPE, SETTINGS_DOCTYPE, field_name)
		return None

	def load(self) -> CreditAccountingSettings:
		return CreditAccountingSettings(
			advance_receipt_class=clean_accounting_class_label(
				self._raw_single(ADVANCE_RECEIPT_CLASS_FIELD),
				DEFAULT_ADVANCE_RECEIPT_CLASS,
			),
			revenue_transfer_class=clean_accounting_class_label(
				self._raw_single(REVENUE_TRANSFER_CLASS_FIELD),
				DEFAULT_REVENUE_TRANSFER_CLASS,
			),
			credit_refund_class=clean_accounting_class_label(
				self._raw_single(CREDIT_REFUND_CLASS_FIELD),
				DEFAULT_CREDIT_REFUND_CLASS,
			),
			gift_credit_class=clean_accounting_class_label(
				self._raw_single(GIFT_CREDIT_CLASS_FIELD),
				DEFAULT_GIFT_CREDIT_CLASS,
			),
		)


class CreditMovementClassifier:
	"""Determines the movement category and stamps the configured accounting class on documents."""

	def __init__(self, settings_store: CreditAccountingSettingsStore) -> None:
		if settings_store is None or not callable(getattr(settings_store, "load", None)):
			raise MissingServiceError("CreditMovementClassifier requires a CreditAccountingSettingsStore.")
		self._settings_store = settings_store

	@staticmethod
	def classify_kind(
		transaction_type: str | None, raw_amount: object, source: str | None = None
	) -> str | None:
		decimal_amount = stored_money(raw_amount)
		if transaction_type == "Partnership Fee" or decimal_amount == ZERO_AMOUNT:
			return None
		if transaction_type == "Applied To Invoice" and decimal_amount < ZERO_AMOUNT:
			return REVENUE_TRANSFER
		if transaction_type == "Adjustment":
			if decimal_amount > ZERO_AMOUNT:
				return GIFT_CREDIT if source in GIFT_CREDIT_SOURCES else ADVANCE_RECEIPT
			return CREDIT_REFUND
		return None

	def apply_to_document(self, document) -> tuple[str, str]:
		movement_kind = self.classify_kind(
			read_field(document, "type"),
			read_field(document, "amount"),
			read_field(document, "source"),
		)
		if movement_kind is None:
			setattr(document, ACCOUNTING_KIND_FIELD, "")
			setattr(document, ACCOUNTING_CLASS_FIELD, "")
			return "", ""
		settings = self._settings_store.load()
		accounting_class = settings.class_for(movement_kind)
		setattr(document, ACCOUNTING_KIND_FIELD, movement_kind)
		setattr(document, ACCOUNTING_CLASS_FIELD, accounting_class)
		return movement_kind, accounting_class


class CreditAccountingCsvWriter:
	"""Renders credit accounting export rows as CSV text while preventing spreadsheet formulas."""

	def __init__(self, file_format: str = "csv") -> None:
		chosen_format = require_csv_format(file_format)
		self._delimiter, self._decimal_separator = CSV_FORMATS[chosen_format]

	def _format_cell(self, cell_content: object) -> str:
		if cell_content is None:
			return ""
		if isinstance(cell_content, Decimal):
			return format(cell_content, "f").replace(".", self._decimal_separator)
		text = cell_content if isinstance(cell_content, str) else str(cell_content)
		return "'" + text if text.startswith(FORMULA_PREFIXES) else text

	def write(
		self,
		rows: Iterable[Mapping[str, str | Decimal | None]],
		columns: Sequence[str] = EXPORT_COLUMNS,
	) -> str:
		buffer = io.StringIO()
		writer = csv.writer(buffer, delimiter=self._delimiter, lineterminator="\r\n")
		writer.writerow(list(columns))
		for row in rows:
			writer.writerow([self._format_cell(row.get(column_name)) for column_name in columns])
		return buffer.getvalue()


class FrappeCreditAccountingLedger:
	"""Persistence adapter for customer credit refunds and submitted credit movement queries."""

	def __init__(self, framework, classifier: CreditMovementClassifier) -> None:
		if framework is None or getattr(framework, "db", None) is None:
			raise MissingServiceError("FrappeCreditAccountingLedger requires a Frappe framework service.")
		if classifier is None or not callable(getattr(classifier, "apply_to_document", None)):
			raise MissingServiceError("FrappeCreditAccountingLedger requires a CreditMovementClassifier.")
		self._framework = framework
		self._classifier = classifier

	def _query_all(self, doctype: str, **query_kwargs):
		top_level = getattr(self._framework, "get_all", None)
		if callable(top_level):
			return top_level(doctype, **query_kwargs)
		return self._framework.db.get_all(doctype, **query_kwargs)

	def lock_team(self, team_name: str) -> None:
		self._framework.db.get_value("Team", team_name, "name", for_update=True)

	def unallocated_credit(self, team_name: str) -> Decimal:
		# list-limit: positive unallocated credit entries of one team, bounded by open deposits.
		positive_rows = self._query_all(
			BALANCE_TRANSACTION_DOCTYPE,
			filters={
				"team": team_name,
				"docstatus": 1,
				"type": "Adjustment",
				"unallocated_amount": (">", 0),
			},
			fields=["unallocated_amount"],
		)
		return sum(
			(stored_money(read_field(row, "unallocated_amount")) for row in positive_rows),
			ZERO_AMOUNT,
		)

	def record_credit_refund(
		self,
		*,
		team_document,
		amount: Decimal,
		source: str,
		reason: str,
		operator_user: str,
	):
		team_name = team_document.name
		self.lock_team(team_name)
		available = self.unallocated_credit(team_name)
		if amount > available:
			raise CreditRefundExceedsBalanceError(
				_("The refund cannot be larger than the unallocated credit balance.", context="press_tr")
			)
		team_currency = getattr(team_document, "currency", None) or DEFAULT_CURRENCY
		transaction = self._framework.get_doc(
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": team_name,
				"type": "Adjustment",
				"source": source,
				"currency": team_currency,
				"amount": float(-amount),
				"description": reason,
			}
		)
		self._classifier.apply_to_document(transaction)
		transaction.insert()
		transaction.submit()
		if not getattr(transaction, ACCOUNTING_KIND_FIELD, None):
			self._classifier.apply_to_document(transaction)
		transaction.add_comment(
			"Comment",
			text=format_operator_comment(operator_user, reason),
			comment_email=operator_user,
		)
		return transaction

	def list_submitted_transactions(
		self,
		*,
		team_name: str | None = None,
		start_date: str | None = None,
		end_date: str | None = None,
		limit: int = DEFAULT_EXPORT_LIMIT,
	) -> list[dict]:
		filters: dict[str, object] = {"docstatus": 1}
		if team_name is not None:
			filters["team"] = team_name
		if start_date is not None and end_date is not None:
			filters["creation"] = ("between", [f"{start_date} 00:00:00", f"{end_date} 23:59:59.999999"])
		elif start_date is not None:
			filters["creation"] = (">=", f"{start_date} 00:00:00")
		elif end_date is not None:
			filters["creation"] = ("<=", f"{end_date} 23:59:59.999999")
		rows = self._query_all(
			BALANCE_TRANSACTION_DOCTYPE,
			filters=filters,
			fields=[
				"name",
				"creation",
				"team",
				"type",
				"source",
				"currency",
				"amount",
				"invoice",
				"description",
				ACCOUNTING_KIND_FIELD,
				ACCOUNTING_CLASS_FIELD,
				VAT_AMOUNT_FIELD,
				DISCOUNT_AMOUNT_FIELD,
			],
			order_by="creation asc, name asc",
			limit_page_length=limit,
		)
		return [dict(row) if isinstance(row, Mapping) else vars(row) for row in rows]


class CreditAccountingService:
	"""Domain service for customer credit refunds and separate-row credit accounting exports."""

	def __init__(
		self,
		settings_store: CreditAccountingSettingsStore,
		ledger: CreditAccountingLedger,
		classifier: CreditMovementClassifier | None = None,
	) -> None:
		if settings_store is None or not callable(getattr(settings_store, "load", None)):
			raise MissingServiceError("CreditAccountingService requires a CreditAccountingSettingsStore.")
		if ledger is None or not (
			callable(getattr(ledger, "record_credit_refund", None))
			and callable(getattr(ledger, "list_submitted_transactions", None))
		):
			raise MissingServiceError("CreditAccountingService requires a CreditAccountingLedger.")
		self._settings_store = settings_store
		self._ledger = ledger
		self._classifier = CreditMovementClassifier(settings_store) if classifier is None else classifier

	def refund_credit(
		self,
		*,
		operator_user: str,
		team_document,
		amount,
		reason: str | None,
		source: str | None = None,
	) -> dict:
		normalized_amount = parse_positive_amount(amount)
		normalized_reason = require_reason(reason)
		normalized_source = (
			BANK_TRANSFER_CREDIT_SOURCE
			if source in (None, "")
			else require_credit_source(source)
		)
		transaction = self._ledger.record_credit_refund(
			team_document=team_document,
			amount=normalized_amount,
			source=normalized_source,
			reason=normalized_reason,
			operator_user=operator_user,
		)
		settings = self._settings_store.load()
		accounting_class = (
			read_field(transaction, ACCOUNTING_CLASS_FIELD)
			or settings.class_for(CREDIT_REFUND)
		)
		ending_balance = stored_money(read_field(transaction, "ending_balance", ZERO_AMOUNT))
		currency = (
			read_field(transaction, "currency")
			or getattr(team_document, "currency", None)
			or DEFAULT_CURRENCY
		)
		return {
			"name": str(transaction.name),
			"team": str(team_document.name),
			"amount": f"{normalized_amount:.2f}",
			"signed_amount": f"{-normalized_amount:.2f}",
			"currency": str(currency),
			"source": normalized_source,
			"movement_kind": CREDIT_REFUND,
			"accounting_class": str(accounting_class),
			"ending_balance": f"{ending_balance:.2f}",
		}

	def export_accounting(
		self,
		*,
		team: str | None = None,
		start_date: str | None = None,
		end_date: str | None = None,
		file_format: str | None = "csv",
		limit: int | str | None = None,
	) -> dict:
		normalized_start = parse_optional_date(start_date)
		normalized_end = parse_optional_date(end_date)
		if normalized_start and normalized_end and normalized_start > normalized_end:
			frappe.throw(
				_("The start date cannot be later than the end date.", context="press_tr"),
				frappe.ValidationError,
			)
		chosen_format = require_csv_format(file_format)
		bounded_limit = parse_export_limit(limit)

		settings = self._settings_store.load()
		stored_rows = self._ledger.list_submitted_transactions(
			team_name=team,
			start_date=normalized_start,
			end_date=normalized_end,
			limit=bounded_limit,
		)

		json_rows: list[dict[str, str]] = []
		csv_rows: list[dict[str, str | Decimal]] = []
		for row in stored_rows:
			movement_kind = read_field(row, ACCOUNTING_KIND_FIELD)
			# Gift credit recorded before its own kind existed is stored as an advance. The record
			# stays as it is, and the export reads the kind again from the source.
			if movement_kind not in MOVEMENT_KINDS or movement_kind == ADVANCE_RECEIPT:
				movement_kind = self._classifier.classify_kind(
					read_field(row, "type"), read_field(row, "amount"), read_field(row, "source")
				)
			if movement_kind is None:
				continue
			signed_decimal = stored_money(read_field(row, "amount"))
			if signed_decimal == ZERO_AMOUNT:
				continue
			magnitude_decimal = abs(signed_decimal)
			vat_decimal = stored_money(read_field(row, VAT_AMOUNT_FIELD) or 0)
			discount_decimal = stored_money(read_field(row, DISCOUNT_AMOUNT_FIELD) or 0)
			accounting_class = settings.class_for(movement_kind)
			raw_creation = read_field(row, "creation")
			recorded_on = str(raw_creation)[:10] if raw_creation else ""
			currency = str(read_field(row, "currency") or DEFAULT_CURRENCY)
			invoice_ref = str(read_field(row, "invoice") or "")
			source_ref = str(read_field(row, "source") or "")
			if source_ref not in ALLOWED_CREDIT_SOURCES and not source_ref:
				source_ref = ""
			description_text = str(read_field(row, "description") or "")
			transaction_name = str(read_field(row, "name") or "")
			team_ref = str(read_field(row, "team") or "")

			json_rows.append(
				{
					"transaction": transaction_name,
					"recorded_on": recorded_on,
					"team": team_ref,
					"movement_kind": movement_kind,
					"accounting_class": accounting_class,
					"amount": f"{magnitude_decimal:.2f}",
					"signed_amount": f"{signed_decimal:.2f}",
					"currency": currency,
					"invoice": invoice_ref,
					"source": source_ref,
					"description": description_text,
					"vat_amount": f"{vat_decimal:.2f}",
					"discount_amount": f"{discount_decimal:.2f}",
				}
			)
			csv_rows.append(
				{
					"transaction": transaction_name,
					"recorded_on": recorded_on,
					"team": team_ref,
					"movement_kind": movement_kind,
					"accounting_class": accounting_class,
					"amount": magnitude_decimal,
					"signed_amount": signed_decimal,
					"currency": currency,
					"invoice": invoice_ref,
					"source": source_ref,
					"description": description_text,
					"vat_amount": vat_decimal,
					"discount_amount": discount_decimal,
				}
			)

		csv_writer = CreditAccountingCsvWriter(chosen_format)
		return {
			"classes": settings.as_dict(),
			"columns": list(EXPORT_COLUMNS),
			"rows": json_rows,
			"csv": csv_writer.write(csv_rows, EXPORT_COLUMNS),
		}


def classify_balance_transaction_with_framework(framework, document) -> tuple[str, str]:
	"""Stamp the movement category and configured accounting class using `framework`."""
	classifier = CreditMovementClassifier(FrappeCreditAccountingSettingsStore(framework))
	return classifier.apply_to_document(document)


def classify_balance_transaction(doc, method=None) -> None:
	"""Frappe document event hook for ``Balance Transaction`` `validate` and `before_submit`."""
	classify_balance_transaction_with_framework(frappe, doc)


def validate_credit_accounting_settings(doc, method=None) -> None:
	"""Frappe `validate` hook for ``Press Settings`` credit accounting class fields."""
	field_defaults = (
		(ADVANCE_RECEIPT_CLASS_FIELD, DEFAULT_ADVANCE_RECEIPT_CLASS),
		(REVENUE_TRANSFER_CLASS_FIELD, DEFAULT_REVENUE_TRANSFER_CLASS),
		(CREDIT_REFUND_CLASS_FIELD, DEFAULT_CREDIT_REFUND_CLASS),
		(GIFT_CREDIT_CLASS_FIELD, DEFAULT_GIFT_CREDIT_CLASS),
	)
	for field_name, fallback_label in field_defaults:
		cleaned = clean_accounting_class_label(read_field(doc, field_name), fallback_label)
		setattr(doc, field_name, cleaned)


SETTINGS_CUSTOM_FIELDS = [
	{
		"fieldname": "ptr_credit_accounting_section",
		"fieldtype": "Section Break",
		"label": "Credit Accounting",
		"insert_after": "try_budget_alert_threshold",
	},
	{
		"fieldname": ADVANCE_RECEIPT_CLASS_FIELD,
		"fieldtype": "Data",
		"label": "Advance Receipt Accounting Class",
		"default": DEFAULT_ADVANCE_RECEIPT_CLASS,
		"insert_after": "ptr_credit_accounting_section",
		"description": "Accounting class or account code written when customer credit is received as an advance.",
	},
	{
		"fieldname": REVENUE_TRANSFER_CLASS_FIELD,
		"fieldtype": "Data",
		"label": "Revenue Transfer Accounting Class",
		"default": DEFAULT_REVENUE_TRANSFER_CLASS,
		"insert_after": ADVANCE_RECEIPT_CLASS_FIELD,
		"description": "Accounting class or account code written when customer credit is applied to an invoice.",
	},
	{
		"fieldname": CREDIT_REFUND_CLASS_FIELD,
		"fieldtype": "Data",
		"label": "Credit Refund Accounting Class",
		"default": DEFAULT_CREDIT_REFUND_CLASS,
		"insert_after": REVENUE_TRANSFER_CLASS_FIELD,
		"description": "Accounting class or account code written when customer credit is refunded from the advance.",
	},
	{
		"fieldname": GIFT_CREDIT_CLASS_FIELD,
		"fieldtype": "Data",
		"label": "Gift Credit Accounting Class",
		"default": DEFAULT_GIFT_CREDIT_CLASS,
		"insert_after": CREDIT_REFUND_CLASS_FIELD,
		"description": "Accounting class or account code written when the seller gives free credit to a customer.",
	},
]

BALANCE_TRANSACTION_CUSTOM_FIELDS = [
	{
		"fieldname": ACCOUNTING_KIND_FIELD,
		"fieldtype": "Select",
		"label": "Accounting Movement Kind",
		"options": f"\n{ADVANCE_RECEIPT}\n{REVENUE_TRANSFER}\n{CREDIT_REFUND}\n{GIFT_CREDIT}",
		"read_only": 1,
		"no_copy": 1,
		"in_standard_filter": 1,
		"insert_after": "source",
		"description": "Credit movement category: advance_receipt, revenue_transfer, credit_refund or gift_credit.",
	},
	{
		"fieldname": ACCOUNTING_CLASS_FIELD,
		"fieldtype": "Data",
		"label": "Accounting Class",
		"read_only": 1,
		"no_copy": 1,
		"in_list_view": 1,
		"in_standard_filter": 1,
		"insert_after": ACCOUNTING_KIND_FIELD,
		"description": "Accounting class or account code read from Press Settings for this credit movement.",
	},
	{
		"fieldname": VAT_AMOUNT_FIELD,
		"fieldtype": "Currency",
		"label": "VAT in Credit Movement",
		"options": "currency",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": ACCOUNTING_CLASS_FIELD,
		"description": "VAT part of the credit that paid an invoice. It is negative on credit returned from a cancelled invoice.",
	},
	{
		"fieldname": DISCOUNT_AMOUNT_FIELD,
		"fieldtype": "Currency",
		"label": "Gift Discount in Credit Movement",
		"options": "currency",
		"read_only": 1,
		"no_copy": 1,
		"insert_after": VAT_AMOUNT_FIELD,
		"description": "Gift credit that lowered the invoice price, with VAT. It is negative on credit returned from a cancelled invoice.",
	},
]


def sync_credit_accounting_fields() -> None:
	"""Install the custom fields on ``Press Settings`` and ``Balance Transaction``."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{
			SETTINGS_DOCTYPE: SETTINGS_CUSTOM_FIELDS,
			BALANCE_TRANSACTION_DOCTYPE: BALANCE_TRANSACTION_CUSTOM_FIELDS,
		}
	)
