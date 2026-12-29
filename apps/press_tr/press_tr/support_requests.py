# SPDX-License-Identifier: AGPL-3.0
"""CW-P40: the customer owner reads the open support requests of their own teams.

The owner is ``Team.user`` of the target team. This is the same person who may approve or revoke a
request (``press_tr.support.service``). Closed and expired requests are not in the list.
"""

import frappe

from press_tr.panel_values import page_bounds, utc_text

SUPPORT_ACCESS_DOCTYPE = "Support Access"
RESOURCE_DOCTYPE = "Support Access Resource"
SCOPE_FIELD = "custom_ptr_support_scope"
VIEW_SCOPE = "view"


def display_name(full_name) -> str | None:
	"""A user without a full name may carry the email address. The customer never sees the address."""
	name = full_name.strip() if isinstance(full_name, str) else ""
	return name if name and "@" not in name else None


def list_open(owner: str, *, limit: int = 20, start: int = 0) -> dict:
	limit, start = page_bounds(limit, start)
	# list-limit: the teams that one person owns.
	teams = frappe.get_all("Team", filters={"user": owner}, pluck="name")
	if not teams:
		return {"requests": [], "has_next_page": False}
	fields = [
		"name",
		"status",
		"reason",
		"requested_by",
		"login_as_administrator",
		"creation",
		"custom_ptr_approved_at",
		"access_allowed_till",
	]
	if frappe.get_meta(SUPPORT_ACCESS_DOCTYPE).has_field(SCOPE_FIELD):
		fields.append(SCOPE_FIELD)
	rows = frappe.get_all(
		SUPPORT_ACCESS_DOCTYPE,
		filters={"target_team": ["in", teams], "status": ["in", ["Pending", "Accepted"]]},
		# An expired consent keeps the stored status "Accepted".
		or_filters=[["status", "=", "Pending"], ["access_allowed_till", ">", frappe.utils.now_datetime()]],
		fields=fields,
		order_by="creation desc, name asc",
		limit_start=start,
		limit=limit + 1,
	)
	page = rows[:limit]
	sites = _sites([row["name"] for row in page])
	names = _operator_names({row["requested_by"] for row in page if row["requested_by"]})
	return {
		"requests": [_public_row(row, sites, names) for row in page],
		"has_next_page": len(rows) > limit,
	}


def _public_row(row, sites: dict, names: dict) -> dict:
	administrator = bool(row["login_as_administrator"])
	return {
		"name": row["name"],
		"sites": sites.get(row["name"], []),
		"operator_name": display_name(names.get(row["requested_by"])),
		"administrator": administrator,
		"scope": None if administrator else row.get(SCOPE_FIELD) or VIEW_SCOPE,
		"reason": row["reason"],
		"status": row["status"],
		"requested_at": utc_text(row["creation"]),
		"approved_at": utc_text(row["custom_ptr_approved_at"]),
		"expires_at": utc_text(row["access_allowed_till"]),
	}


def _sites(requests: list[str]) -> dict[str, list[str]]:
	grouped: dict[str, list[str]] = {}
	if not requests:
		return grouped
	# list-limit: a request names at most 20 sites (policy._sites), and a page has at most 50 requests.
	for row in frappe.get_all(
		RESOURCE_DOCTYPE,
		filters={
			"parenttype": SUPPORT_ACCESS_DOCTYPE,
			"parent": ["in", requests],
			"document_type": "Site",
		},
		fields=["parent", "document_name"],
		order_by="parent asc, idx asc",
	):
		grouped.setdefault(row["parent"], []).append(row["document_name"])
	return grouped


def _operator_names(users: set[str]) -> dict[str, str]:
	if not users:
		return {}
	# list-limit: the requesters of one page.
	rows = frappe.get_all("User", filters={"name": ["in", sorted(users)]}, fields=["name", "full_name"])
	return {row["name"]: row["full_name"] for row in rows}
