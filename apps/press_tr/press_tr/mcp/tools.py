"""Commercial tools of the press_tr MCP server (G-27).

A tool that changes billing or a site takes `confirm`. Without `confirm=True` it changes nothing
and returns only a preview. Every call goes through `history.recorded`.
"""

import frappe
from frappe import _

from press_tr.mcp import mcp
from press_tr.mcp.history import recorded

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_NAME_LENGTH = 140


def _limit(requested) -> int:
	if requested is None or isinstance(requested, bool):
		return DEFAULT_LIMIT
	try:
		return max(1, min(int(requested), MAX_LIMIT))
	except (TypeError, ValueError):
		return DEFAULT_LIMIT


def _clean_name(raw_name: str) -> str:
	if not isinstance(raw_name, str):
		frappe.throw(_("Enter a valid record name.", context="press_tr"), frappe.ValidationError)
	cleaned_name = raw_name.strip()
	if not cleaned_name or len(cleaned_name) > MAX_NAME_LENGTH:
		frappe.throw(_("Enter a valid record name.", context="press_tr"), frappe.ValidationError)
	return cleaned_name


def _require(doctype: str, name: str) -> str:
	cleaned_name = _clean_name(name)
	if not frappe.db.exists(doctype, cleaned_name):
		frappe.throw(
			_("{0} {1} was not found.", context="press_tr").format(doctype, cleaned_name),
			frappe.DoesNotExistError,
		)
	return cleaned_name


def _check_app_plan(app: str, plan: str) -> str:
	cleaned_plan = _require("Marketplace App Plan", plan)
	if frappe.get_doc("Marketplace App Plan", cleaned_plan).app != app:
		frappe.throw(_("The plan does not belong to this app.", context="press_tr"))
	return cleaned_plan


def _preview(action: str, **details) -> dict:
	return {
		"action": action,
		**details,
		"preview": True,
		"requires_confirm": True,
		"next_step": "Call again with confirm=true to run this action.",
	}


@mcp.tool()
@recorded
def list_marketplace_apps(limit: int = DEFAULT_LIMIT) -> list:
	"""List published Marketplace apps. Read only."""
	return frappe.get_all(
		"Marketplace App",
		filters={"status": "Published"},
		fields=["name", "title", "description"],
		order_by="title asc, name asc",
		limit_page_length=_limit(limit),
	)


@mcp.tool()
@recorded
def get_app_plans(app: str, limit: int = DEFAULT_LIMIT) -> list:
	"""List the enabled plans of one Marketplace app. Read only."""
	cleaned_app = _clean_name(app)
	return frappe.get_all(
		"Marketplace App Plan",
		filters={"app": cleaned_app, "enabled": 1},
		fields=["name", "title", "interval", "price_inr", "price_usd"],
		order_by="price_usd asc, name asc",
		limit_page_length=_limit(limit),
	)


@mcp.tool()
@recorded
def install_app(site: str, app: str, plan: str | None = None, confirm: bool = False) -> dict:
	"""Install a Marketplace app on a site, with an optional paid plan.

	Without confirm=true this returns a preview and changes nothing.
	"""
	cleaned_site = _require("Site", site)
	cleaned_app = _require("Marketplace App", app)
	cleaned_plan = None
	if plan is not None:
		if not isinstance(plan, str):
			frappe.throw(_("Enter a valid record name.", context="press_tr"), frappe.ValidationError)
		if plan.strip():
			cleaned_plan = _check_app_plan(cleaned_app, plan)
	if confirm is not True:
		return _preview("install_app", site=cleaned_site, app=cleaned_app, plan=cleaned_plan)
	frappe.get_doc("Site", cleaned_site).install_app(cleaned_app, cleaned_plan)
	return {
		"action": "install_app",
		"site": cleaned_site,
		"app": cleaned_app,
		"plan": cleaned_plan,
		"status": "triggered",
	}


@mcp.tool()
@recorded
def change_app_plan(subscription: str, new_plan: str, confirm: bool = False) -> dict:
	"""Move a Marketplace app subscription to another plan of the same app.

	Without confirm=true this returns a preview and changes nothing.
	"""
	cleaned_subscription = _require("Subscription", subscription)
	doc = frappe.get_doc("Subscription", cleaned_subscription)
	if doc.document_type != "Marketplace App":
		frappe.throw(_("The subscription is not for a Marketplace app.", context="press_tr"))
	cleaned_plan = _check_app_plan(doc.document_name, new_plan)
	if confirm is not True:
		return _preview(
			"change_app_plan",
			subscription=cleaned_subscription,
			current_plan=doc.plan,
			new_plan=cleaned_plan,
		)
	doc.enabled = 1
	doc.plan = cleaned_plan
	doc.save()
	return {
		"action": "change_app_plan",
		"subscription": cleaned_subscription,
		"plan": cleaned_plan,
		"status": "done",
	}


@mcp.tool()
@recorded
def change_site_plan(site: str, plan: str, confirm: bool = False) -> dict:
	"""Move a site to another site plan.

	Without confirm=true this returns a preview and changes nothing.
	"""
	cleaned_site = _require("Site", site)
	cleaned_plan = _require("Site Plan", plan)
	doc = frappe.get_doc("Site", cleaned_site)
	if confirm is not True:
		return _preview("change_site_plan", site=cleaned_site, current_plan=doc.plan, new_plan=cleaned_plan)
	doc.change_plan(cleaned_plan)
	return {"action": "change_site_plan", "site": cleaned_site, "plan": cleaned_plan, "status": "done"}


@mcp.tool()
@recorded
def get_invoices(team: str, limit: int = DEFAULT_LIMIT) -> list:
	"""List the latest invoices of a team. Read only."""
	cleaned_team = _clean_name(team)
	return frappe.get_all(
		"Invoice",
		filters={"team": cleaned_team},
		fields=[
			"name",
			"status",
			"type",
			"currency",
			"total",
			"amount_due",
			"period_start",
			"period_end",
			"due_date",
		],
		order_by="creation desc, name desc",
		limit_page_length=_limit(limit),
	)


@mcp.tool()
@recorded
def get_upcoming_invoice(team: str) -> dict | None:
	"""Show the open invoice of a team for the current period. Read only."""
	cleaned_team = _require("Team", team)
	invoice = frappe.get_doc("Team", cleaned_team).get_upcoming_invoice()
	if not invoice:
		return None
	return {
		"name": invoice.name,
		"currency": invoice.currency,
		"total": invoice.total,
		"period_start": str(invoice.period_start) if invoice.period_start is not None else None,
		"period_end": str(invoice.period_end) if invoice.period_end is not None else None,
	}


@mcp.tool()
@recorded
def get_agent_job_status(job: str) -> dict:
	"""Show the status of one Agent Job. Read only."""
	cleaned_job = _clean_name(job)
	row = frappe.db.get_value(
		"Agent Job",
		cleaned_job,
		["name", "status", "job_type", "site", "bench", "server", "start", "end"],
		as_dict=True,
	)
	if not row:
		frappe.throw(
			_("{0} {1} was not found.", context="press_tr").format("Agent Job", cleaned_job),
			frappe.DoesNotExistError,
		)
	return row
