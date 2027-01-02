# SPDX-License-Identifier: MIT
"""Pure domain model and port for permitted group company consolidation (CC-P677)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

CONSOLIDATED_REPORT = "Consolidated Financial Statement"
PROFIT_AND_LOSS = "Profit and Loss Statement"
BALANCE_SHEET = "Balance Sheet"
CASH_FLOW = "Cash Flow"
STATEMENTS = (PROFIT_AND_LOSS, BALANCE_SHEET, CASH_FLOW)
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
MAX_NAME_LENGTH = 140
TWO_DECIMAL_PLACES = Decimal("0.01")


class ConsolidationRequestError(ValueError):
	"""Input arguments violate the group consolidation query contract."""

	http_status_code = 417


class ConsolidationPermissionError(PermissionError):
	"""Caller lacks required group or subsidiary permissions for consolidation."""

	http_status_code = 403


def _clean_company(raw_company: object) -> str:
	if not isinstance(raw_company, str) or not raw_company.strip() or len(raw_company.strip()) > MAX_NAME_LENGTH:
		raise ConsolidationRequestError(f"The company field must be text of 1 to {MAX_NAME_LENGTH} characters.")
	return raw_company.strip()


def _clean_iso_date(raw_date: object, field_label: str) -> str:
	if isinstance(raw_date, str):
		try:
			return date.fromisoformat(raw_date.strip()).isoformat()
		except ValueError:
			pass
	raise ConsolidationRequestError(f"The {field_label} field must be an ISO date such as 2026-03-31.")


def _clean_statement(raw_statement: object) -> str:
	selected = PROFIT_AND_LOSS if raw_statement in (None, "") else raw_statement
	if not isinstance(selected, str) or selected.strip() not in STATEMENTS:
		raise ConsolidationRequestError("The statement field must be a supported ERPNext financial statement.")
	return selected.strip()


def _clean_currency(raw_currency: object) -> str | None:
	if raw_currency in (None, ""):
		return None
	if not isinstance(raw_currency, str) or not CURRENCY_PATTERN.fullmatch(raw_currency.strip().upper()):
		raise ConsolidationRequestError("The currency field must be a 3-letter ISO 4217 code.")
	return raw_currency.strip().upper()


def _clean_boolean(raw_flag: object, field_label: str) -> bool:
	if isinstance(raw_flag, bool):
		return raw_flag
	if raw_flag in (None, "", 0, "0", "false", "False"):
		return False
	if raw_flag in (1, "1", "true", "True"):
		return True
	raise ConsolidationRequestError(f"The {field_label} field must be a boolean.")


def format_decimal_amount(raw_amount: object) -> str:
	"""Convert a numeric cell from an adapter into finite decimal text without float drift."""
	if raw_amount in (None, ""):
		return "0.00"
	if isinstance(raw_amount, bool) or not isinstance(raw_amount, str | int | float | Decimal):
		raise ConsolidationRequestError("Consolidated amount is not a valid decimal number.")
	try:
		parsed = Decimal(str(raw_amount).strip())
	except InvalidOperation as invalid:
		raise ConsolidationRequestError("Consolidated amount is not a valid decimal number.") from invalid
	if not parsed.is_finite():
		raise ConsolidationRequestError("Consolidated amount must be finite.")
	return str(parsed.quantize(TWO_DECIMAL_PLACES)) if parsed.as_tuple().exponent > -2 else str(parsed)


@dataclass(frozen=True, slots=True)
class ConsolidationQuery:
	"""Validated query for one group company financial statement period."""

	company: str
	from_date: str
	to_date: str
	statement: str = PROFIT_AND_LOSS
	currency: str | None = None
	require_complete_group: bool = False

	@classmethod
	def from_inputs(
		cls,
		*,
		company: object,
		from_date: object,
		to_date: object,
		statement: object = PROFIT_AND_LOSS,
		currency: object = None,
		require_complete_group: object = False,
	) -> ConsolidationQuery:
		"""Validate external parameters and build an immutable consolidation query."""
		period_start = _clean_iso_date(from_date, "from_date")
		period_end = _clean_iso_date(to_date, "to_date")
		if period_start > period_end:
			raise ConsolidationRequestError("The from_date field cannot be later than to_date.")
		return cls(
			company=_clean_company(company),
			from_date=period_start,
			to_date=period_end,
			statement=_clean_statement(statement),
			currency=_clean_currency(currency),
			require_complete_group=_clean_boolean(require_complete_group, "require_complete_group"),
		)


@dataclass(frozen=True, slots=True)
class RawConsolidationSlice:
	"""Permitted-only company amounts extracted by an upstream consolidation adapter."""

	company: str
	statement: str
	currency: str
	period_start: str
	period_end: str
	permitted_companies: tuple[str, ...]
	omitted_company_count: int
	rows: tuple[Mapping[str, object], ...]


class ConsolidationPort(Protocol):
	"""Domain port returning unmerged per-company amounts for permitted companies of a group."""

	def fetch_slice(self, query: ConsolidationQuery) -> RawConsolidationSlice:
		"""Read one period slice for `query` without exposing inaccessible companies."""
		...


def consolidate_permitted_group(query: ConsolidationQuery, port: ConsolidationPort) -> dict:
	"""Aggregate permitted company columns and withhold `group_total` when group access is incomplete."""
	raw_slice = port.fetch_slice(query)
	if not raw_slice.permitted_companies or raw_slice.omitted_company_count < 0:
		raise ConsolidationPermissionError("No permitted companies are available for consolidation.")
	if query.require_complete_group and raw_slice.omitted_company_count > 0:
		raise ConsolidationPermissionError("Complete group permission is required to produce a group total.")

	complete_group = raw_slice.omitted_company_count == 0
	coverage = "complete_group" if complete_group else "partial_permitted"
	statement_rows: list[dict[str, object]] = []
	summary_rows: list[dict[str, object]] = []

	for source_row in raw_slice.rows:
		account_key = source_row.get("account") or source_row.get("account_name")
		if not isinstance(account_key, str) or not account_key.strip():
			continue
		source_amounts = source_row.get("amounts")
		amount_map = source_amounts if isinstance(source_amounts, Mapping) else {}
		company_amounts = {
			company_name: format_decimal_amount(amount_map.get(company_name))
			for company_name in raw_slice.permitted_companies
		}
		permitted_sum = sum(
			(Decimal(company_amounts[company_name]) for company_name in raw_slice.permitted_companies),
			Decimal("0.00"),
		)
		permitted_total = format_decimal_amount(permitted_sum)
		group_total = permitted_total if complete_group else None
		account_text = account_key.strip()
		label_text = str(source_row.get("account_name") or account_text).strip()
		parent_account = source_row.get("parent_account")
		statement_row = {
			"account": account_text,
			"account_name": label_text,
			"parent_account": str(parent_account) if isinstance(parent_account, str) and parent_account else None,
			"root_type": source_row.get("root_type") if isinstance(source_row.get("root_type"), str) else None,
			"indent": int(float(source_row.get("indent") or 0)),
			"currency": raw_slice.currency,
			"company_amounts": company_amounts,
			"permitted_total": permitted_total,
			"group_total": group_total,
		}
		statement_rows.append(statement_row)
		if account_text.startswith("'") or (statement_row["parent_account"] is None and statement_row["root_type"] is None):
			summary_rows.append({
				"account": account_text,
				"currency": raw_slice.currency,
				"permitted_total": permitted_total,
				"group_total": group_total,
			})

	return {
		"company": raw_slice.company,
		"report_name": CONSOLIDATED_REPORT,
		"statement": raw_slice.statement,
		"currency": raw_slice.currency,
		"period": {"from_date": raw_slice.period_start, "to_date": raw_slice.period_end},
		"permitted_companies": list(raw_slice.permitted_companies),
		"omitted_company_count": raw_slice.omitted_company_count,
		"complete_group": complete_group,
		"coverage": coverage,
		"rows": statement_rows,
		"summary": summary_rows,
	}
