# SPDX-License-Identifier: AGPL-3.0
"""CW-P37, CW-P38 and CW-P39: bounded reads for a registered billing operator.

The endpoints in ``press_tr.api.ops`` check the operator with ``OperatorAuthorizer`` and check the
Team record before they call this module. The billing role has no read right on Site, Subscription
and Support Access, so this module returns only the named fields of those records. It never returns
an email address, a support reason, a secret or a whole bank account identifier.
"""

import frappe
from frappe import _

from press_tr import entitlement
from press_tr.panel_values import page_bounds, utc_text
from press_tr.press_billing.ops import (
	BALANCE_TRANSACTION_DOCTYPE,
	BANK_TRANSFER_CREDIT_SOURCE,
	BANK_TRANSFER_DOCTYPE,
	INVOICE_DOCTYPE,
	MAX_IDENTIFIER_LENGTH,
	OPEN_INVOICE_STATUS,
	SITE_DOCTYPE,
	UNCOLLECTIBLE_STATUS,
	stored_date,
	stored_money,
)

MIN_QUERY_LENGTH = 2
SITE_LIMIT = 100
INVOICE_LIMIT = 100
SUPPORT_LIMIT = 20
SUBSCRIPTION_LIMIT = 200
# One request reads at most this many credit rows while it looks for waiting transfers.
SCAN_PAGE = 200
MAX_SCAN_PAGES = 5
TEAM_FIELDS = ["name", "team_title", "company_name", "enabled"]


def _money(amount) -> str:
	return f"{stored_money(amount):.2f}"


def _team_title(row) -> str | None:
	return row.get("company_name") or row.get("team_title") or None


def search_customers(query: str | None, *, limit: int = 20, start: int = 0) -> dict:
	"""Find teams by record name, title or company name, with the number of live sites."""
	limit, start = page_bounds(limit, start)
	cleaned = query.strip().replace("%", "").replace("\\", "") if isinstance(query, str) else ""
	# LIKE reads "_" as any character, so wildcards alone are not a search text.
	letters = sum(char.isalnum() for char in cleaned)
	if letters < MIN_QUERY_LENGTH or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(
			_("Enter at least two letters of the team name.", context="press_tr"), frappe.ValidationError
		)
	pattern = f"%{cleaned}%"
	rows = frappe.get_all(
		"Team",
		or_filters=[[field, "like", pattern] for field in ("name", "team_title", "company_name")],
		fields=TEAM_FIELDS,
		order_by="name asc",
		limit_start=start,
		limit=limit + 1,
	)
	return {
		"customers": [
			{
				"team": row["name"],
				"title": _team_title(row),
				"enabled": bool(row["enabled"]),
				"site_count": frappe.db.count(
					SITE_DOCTYPE, {"team": row["name"], "status": ["!=", "Archived"]}
				),
			}
			for row in rows[:limit]
		],
		"has_next_page": len(rows) > limit,
	}


def collection_stage(team: str) -> str:
	"""Derive the collection stage from stored Press records. No stage is stored.

	``suspended`` needs an overdue invoice too, because a site can be suspended for other reasons.
	"""
	overdue = frappe.db.exists(
		INVOICE_DOCTYPE,
		{
			"team": team,
			"docstatus": 0,
			"status": OPEN_INVOICE_STATUS,
			"due_date": ["<", frappe.utils.today()],
		},
	)
	if overdue:
		suspended = frappe.db.exists(SITE_DOCTYPE, {"team": team, "status": "Suspended"})
		return "suspended" if suspended else "overdue"
	if frappe.db.exists(INVOICE_DOCTYPE, {"team": team, "docstatus": 0, "status": OPEN_INVOICE_STATUS}):
		return "open"
	if frappe.db.exists(INVOICE_DOCTYPE, {"team": team, "status": UNCOLLECTIBLE_STATUS}):
		return "uncollectible"
	return "clear"


def customer_overview(team_document) -> dict:
	"""Customer 360: team, sites with their modules, subscription, collection stage and support."""
	team = team_document.name
	sites = frappe.get_all(
		SITE_DOCTYPE,
		filters={"team": team, "status": ["!=", "Archived"]},
		fields=["name", "status", "plan", "trial_end_date"],
		order_by="name asc",
		limit=SITE_LIMIT + 1,
	)
	shown = sites[:SITE_LIMIT]
	modules = _site_modules([site["name"] for site in shown])
	right = entitlement.current(team)
	subscriptions = _subscriptions(team)
	return {
		"team": {
			"name": team,
			"title": _team_title(
				{
					"company_name": getattr(team_document, "company_name", None),
					"team_title": getattr(team_document, "team_title", None),
				}
			),
			"enabled": bool(team_document.enabled),
			"country": getattr(team_document, "country", None) or None,
			"currency": team_document.currency or None,
		},
		"sites": [
			{
				"name": site["name"],
				"status": site["status"],
				"plan": site["plan"] or None,
				"trial_end_date": stored_date(site["trial_end_date"]),
				"modules": modules.get(site["name"], []),
			}
			for site in shown
		],
		"has_more_sites": len(sites) > SITE_LIMIT,
		"paid_plan": {"plan": right["plan"], "period_end": stored_date(right["period_end"])}
		if right
		else None,
		"subscriptions": subscriptions[:SUBSCRIPTION_LIMIT],
		"has_more_subscriptions": len(subscriptions) > SUBSCRIPTION_LIMIT,
		"collection_stage": collection_stage(team),
		"support_records": _support_records(team),
	}


def _site_modules(sites: list[str]) -> dict[str, list[str]]:
	grouped: dict[str, list[str]] = {}
	if not sites:
		return grouped
	# list-limit: the installed apps of at most SITE_LIMIT sites.
	for row in frappe.get_all(
		"Site App",
		filters={"parenttype": SITE_DOCTYPE, "parent": ["in", sites]},
		fields=["parent", "app"],
		order_by="parent asc, idx asc",
	):
		grouped.setdefault(row["parent"], []).append(row["app"])
	return grouped


def _subscriptions(team: str) -> list[dict]:
	"""Return one row more than the limit when the team has more enabled subscriptions."""
	rows = frappe.get_all(
		"Subscription",
		filters={"team": team, "enabled": 1},
		fields=["name", "document_type", "document_name", "site", "plan", "interval"],
		order_by="creation desc, name asc",
		limit=SUBSCRIPTION_LIMIT + 1,
	)
	return [
		{
			"name": row["name"],
			"document_type": row["document_type"],
			"document_name": row["document_name"],
			"site": row["site"] or None,
			"plan": row["plan"] or None,
			"interval": row["interval"] or None,
		}
		for row in rows
	]


def _support_records(team: str) -> list[dict]:
	rows = frappe.get_all(
		"Support Access",
		filters={"target_team": team},
		fields=[
			"name",
			"status",
			"login_as_administrator",
			"creation",
			"custom_ptr_approved_at",
			"access_allowed_till",
		],
		order_by="creation desc, name asc",
		limit=SUPPORT_LIMIT,
	)
	return [
		{
			"name": row["name"],
			"status": row["status"],
			"administrator": bool(row["login_as_administrator"]),
			"requested_at": utc_text(row["creation"]),
			"approved_at": utc_text(row["custom_ptr_approved_at"]),
			"expires_at": utc_text(row["access_allowed_till"]),
		}
		for row in rows
	]


def customer_billing(team_document) -> dict:
	"""Balance, open invoices and collection stage of one team."""
	team = team_document.name
	today = frappe.utils.today()
	invoices = frappe.get_all(
		INVOICE_DOCTYPE,
		filters={"team": team, "docstatus": 0, "status": OPEN_INVOICE_STATUS},
		fields=["name", "currency", "amount_due_with_tax", "due_date", "period_start", "period_end"],
		order_by="due_date asc, name asc",
		limit=INVOICE_LIMIT + 1,
	)
	return {
		"team": team,
		"currency": team_document.currency or None,
		"balance": _money(team_document.get_balance()),
		"open_invoices": [
			{
				"name": invoice["name"],
				"currency": invoice["currency"],
				"amount_due": _money(invoice["amount_due_with_tax"]),
				"due_date": stored_date(invoice["due_date"]),
				"period_start": stored_date(invoice["period_start"]),
				"period_end": stored_date(invoice["period_end"]),
				"overdue": bool(invoice["due_date"]) and stored_date(invoice["due_date"]) < str(today),
			}
			for invoice in invoices[:INVOICE_LIMIT]
		],
		"has_more_invoices": len(invoices) > INVOICE_LIMIT,
		"collection_stage": collection_stage(team),
	}


def receipt_max_file_size_mb() -> int | None:
	"""G-48: the upload limit of this Press site. An unset limit is ``None``, never a made-up number."""
	configured = frappe.db.get_single_value("System Settings", "max_file_size")
	try:
		megabytes = int(configured or 0)
	except TypeError, ValueError:
		return None
	return megabytes if megabytes > 0 else None


def list_pending_transfers(*, limit: int = 20, after: str | None = None) -> dict:
	"""List recorded bank transfers whose credit has not paid an invoice in full, the oldest first.

	The cursor is the name of the last credit row that was read. Press numbers these rows in order,
	so a transfer that is settled meanwhile does not move the next page.
	"""
	limit, _start = page_bounds(limit, 0)
	if after is not None and (
		not isinstance(after, str) or not after.strip() or len(after) > MAX_IDENTIFIER_LENGTH
	):
		frappe.throw(_("The page of the list is not valid.", context="press_tr"), frappe.ValidationError)
	cursor = after.strip() if after else None
	waiting: list[dict] = []
	next_cursor = None
	for _page in range(MAX_SCAN_PAGES):
		open_credits = _open_credits(cursor)
		transfers = _transfers_of([credit["name"] for credit in open_credits])
		for credit in open_credits:
			transfer = transfers.get(credit["name"])
			if transfer is not None:
				if len(waiting) == limit:
					next_cursor = cursor
					break
				waiting.append({**transfer, "unallocated_amount": credit["unallocated_amount"]})
			cursor = credit["name"]
		if next_cursor or len(open_credits) < SCAN_PAGE:
			break
	else:
		next_cursor = cursor
	return {
		"transfers": _reconcile(waiting),
		"next_cursor": next_cursor,
		"receipt_max_file_size_mb": receipt_max_file_size_mb(),
	}


def _open_credits(cursor: str | None) -> list[dict]:
	filters = {
		"docstatus": 1,
		"type": "Adjustment",
		"source": BANK_TRANSFER_CREDIT_SOURCE,
		"unallocated_amount": [">", 0],
	}
	if cursor:
		filters["name"] = [">", cursor]
	return frappe.get_all(
		BALANCE_TRANSACTION_DOCTYPE,
		filters=filters,
		fields=["name", "unallocated_amount"],
		order_by="name asc",
		limit=SCAN_PAGE,
	)


def _transfers_of(transactions: list[str]) -> dict[str, dict]:
	if not transactions:
		return {}
	# list-limit: one transfer per credit row, and one page holds at most SCAN_PAGE credit rows.
	rows = frappe.get_all(
		BANK_TRANSFER_DOCTYPE,
		filters={"balance_transaction": ["in", transactions]},
		fields=[
			"name",
			"team",
			"bank_account",
			"bank_reference",
			"amount",
			"currency",
			"creation",
			"balance_transaction",
		],
	)
	return {row["balance_transaction"]: row for row in rows}


def _reconcile(transfers: list[dict]) -> list[dict]:
	"""Compare the unused part of each transfer with the open invoices of its team."""
	if not transfers:
		return []
	teams = sorted({transfer["team"] for transfer in transfers})
	# list-limit: the teams of one page.
	titles = {
		row["name"]: _team_title(row)
		for row in frappe.get_all("Team", filters={"name": ["in", teams]}, fields=TEAM_FIELDS)
	}
	open_invoices: dict[tuple, list] = {}
	# list-limit: the unpaid invoices of the teams of one page. Press opens one invoice a month.
	for invoice in frappe.get_all(
		INVOICE_DOCTYPE,
		filters={"team": ["in", teams], "docstatus": 0, "status": OPEN_INVOICE_STATUS},
		fields=["team", "currency", "amount_due_with_tax"],
	):
		open_invoices.setdefault((invoice["team"], invoice["currency"]), []).append(
			stored_money(invoice["amount_due_with_tax"])
		)
	rows = []
	for transfer in transfers:
		amounts = open_invoices.get((transfer["team"], transfer["currency"]), [])
		total = sum(amounts, stored_money(0))
		unallocated = stored_money(transfer["unallocated_amount"])
		rows.append(
			{
				"name": transfer["name"],
				"team": transfer["team"],
				"team_title": titles.get(transfer["team"]),
				"bank_account_ending": str(transfer["bank_account"])[-4:],
				"bank_reference": transfer["bank_reference"],
				"recorded_at": utc_text(transfer["creation"]),
				"currency": transfer["currency"],
				"amount": _money(transfer["amount"]),
				"unallocated_amount": f"{unallocated:.2f}",
				"open_invoice_count": len(amounts),
				"open_invoice_total": f"{total:.2f}",
				"difference": f"{unallocated - total:.2f}",
			}
		)
	return rows
