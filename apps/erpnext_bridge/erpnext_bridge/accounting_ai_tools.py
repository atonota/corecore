# SPDX-License-Identifier: MIT
"""AI read tool declarations for company invoices, payments and party account summaries (CC-P384).

Every tool here has `kind="read"` and runs `ErpnextAccountingService` as the signed-in caller.
When the caller lacks session, company, party, document or report permission, `PermissionError` is
raised before any report or record is read so no financial data is ever sent to a model.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.accounting import ErpnextAccountingService

TOOL_PATH = "erpnext_bridge.accounting_ai_tools"


class PartyAccountSummaryArguments(BaseModel):
	"""Arguments for reading a customer or supplier current account summary from ERPNext."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	party_kind: str = Field(min_length=1, max_length=20)
	party: str = Field(min_length=1, max_length=140)
	from_date: str | None = Field(default=None, min_length=10, max_length=10)
	to_date: str | None = Field(default=None, min_length=10, max_length=10)
	currency: str | None = Field(default=None, min_length=3, max_length=3)


class ListInvoicesArguments(BaseModel):
	"""Arguments for reading submitted Sales Invoice or Purchase Invoice summaries of a company."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	party_kind: str = Field(default="customer", min_length=1, max_length=20)
	party: str | None = Field(default=None, min_length=1, max_length=140)
	from_date: str | None = Field(default=None, min_length=10, max_length=10)
	to_date: str | None = Field(default=None, min_length=10, max_length=10)
	currency: str | None = Field(default=None, min_length=3, max_length=3)
	limit: int = Field(default=50, ge=1, le=100)


class ListPaymentsArguments(BaseModel):
	"""Arguments for reading submitted Payment Entry summaries of a company."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	party_kind: str | None = Field(default=None, min_length=1, max_length=20)
	party: str | None = Field(default=None, min_length=1, max_length=140)
	from_date: str | None = Field(default=None, min_length=10, max_length=10)
	to_date: str | None = Field(default=None, min_length=10, max_length=10)
	currency: str | None = Field(default=None, min_length=3, max_length=3)
	limit: int = Field(default=50, ge=1, le=100)


def read_party_account_summary(
	company: str,
	party_kind: str,
	party: str,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
) -> dict:
	"""Read a customer or supplier current account summary with server-side permission checks."""
	return ErpnextAccountingService().get_party_account_summary(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
	)


def read_invoices(
	company: str,
	party_kind: str = "customer",
	party: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
	limit: int = 50,
) -> dict:
	"""Read submitted company invoice summaries with server-side permission checks."""
	return ErpnextAccountingService().list_invoices(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
		limit=limit,
	)


def read_payments(
	company: str,
	party_kind: str | None = None,
	party: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	currency: str | None = None,
	limit: int = 50,
) -> dict:
	"""Read submitted company payment summaries with server-side permission checks."""
	return ErpnextAccountingService().list_payments(
		company=company,
		party_kind=party_kind,
		party=party,
		from_date=from_date,
		to_date=to_date,
		currency=currency,
		limit=limit,
	)


def declarations() -> list[dict]:
	"""Return read-only AI tool declarations for ERPNext company accounting summaries."""
	return [
		{
			"name": "get_party_account_summary",
			"description": "Read a customer or supplier current account summary from ERPNext built-in reports.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.PartyAccountSummaryArguments",
			"handler": f"{TOOL_PATH}.read_party_account_summary",
		},
		{
			"name": "list_party_invoices",
			"description": "Read submitted Sales Invoice or Purchase Invoice summaries of an authorized company.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.ListInvoicesArguments",
			"handler": f"{TOOL_PATH}.read_invoices",
		},
		{
			"name": "list_party_payments",
			"description": "Read submitted Payment Entry summaries of an authorized company.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.ListPaymentsArguments",
			"handler": f"{TOOL_PATH}.read_payments",
		},
	]
