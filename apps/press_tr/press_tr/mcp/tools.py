# SPDX-License-Identifier: AGPL-3.0
"""Commercial tools of the press_tr MCP server (G-27).

A tool that changes billing or a site takes `confirm`. Without `confirm=True` it changes nothing
and returns only a preview. Every call goes through `history.recorded`.

A billing tool reads one team. It first checks that the service account may see the team
(`access.check_team`, CC-P251). Its result goes through `history.mask`, the mask of the history.
"""

import contextlib
import json

import frappe
from frappe import _

from press_tr.mcp import access, mcp
from press_tr.mcp.history import mask, recorded

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_NAME_LENGTH = 140
MAX_FEEDBACK_LENGTH = 2000
# Press marks a running site "Active". Uninstalling on any other status would queue work on a
# site that is being created, updated, suspended or archived.
ACTIVE_SITE_STATUS = "Active"
# Removing the framework app would break the site; Press itself never offers it.
PROTECTED_APPS = frozenset({"frappe"})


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


def _visible_team(team: str) -> str:
	"""Return the team name when the service account may see the team and the team exists."""
	cleaned_team = _clean_name(team)
	access.check_team(cleaned_team)
	return _require("Team", cleaned_team)


def _is_on(flag) -> bool:
	return flag in {1, "1"}


def _check_app_plan(app: str, plan: str) -> str:
	cleaned_plan = _require("Marketplace App Plan", plan)
	doc = frappe.get_doc("Marketplace App Plan", cleaned_plan)
	if doc.app != app:
		frappe.throw(_("The plan does not belong to this app.", context="press_tr"))
	if not _is_on(doc.enabled):
		frappe.throw(_("The plan is disabled.", context="press_tr"))
	return cleaned_plan


def _json_safe(payload):
	"""Turn dates and other non-JSON values into text. frappe_mcp serializes without `default=str`."""
	return json.loads(json.dumps(payload, default=str))


@contextlib.contextmanager
def _acting_team(team: str):
	"""Make Press read the team that owns the site as the acting team.

	Press checks whether the team may install a paid app with `frappe.local.team()`. Press files
	uninstall feedback under `get_current_team()`, which reads `frappe.local.team_name` in a
	request. The service account has no team of its own, so without this the check fails or the
	feedback lands on the wrong team.
	"""
	missing = object()
	values = {"team": lambda: frappe.get_doc("Team", team), "team_name": team}
	previous = {key: getattr(frappe.local, key, missing) for key in values}
	for key, local_value in values.items():
		setattr(frappe.local, key, local_value)
	try:
		yield
	finally:
		for key, previous_value in previous.items():
			if previous_value is missing:
				delattr(frappe.local, key)
			else:
				setattr(frappe.local, key, previous_value)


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
	if frappe.get_doc("Marketplace App", cleaned_app).status != "Published":
		frappe.throw(_("The app is not published.", context="press_tr"))
	cleaned_plan = None
	if plan is not None:
		if not isinstance(plan, str):
			frappe.throw(_("Enter a valid record name.", context="press_tr"), frappe.ValidationError)
		if plan.strip():
			cleaned_plan = _check_app_plan(cleaned_app, plan)
	if confirm is not True:
		return _preview("install_app", site=cleaned_site, app=cleaned_app, plan=cleaned_plan)
	site_doc = frappe.get_doc("Site", cleaned_site)
	with _acting_team(site_doc.team):
		# Press returns the Agent Job name, or None when the app is already on the site.
		job = site_doc.install_app(cleaned_app, cleaned_plan)
	return {
		"action": "install_app",
		"site": cleaned_site,
		"app": cleaned_app,
		"plan": cleaned_plan,
		"status": "triggered" if job else "already_installed",
		"job": job or None,
	}


def _clean_feedback(feedback) -> str:
	if feedback is None:
		return ""
	if not isinstance(feedback, str) or len(feedback) > MAX_FEEDBACK_LENGTH:
		frappe.throw(
			_("Feedback must be text of at most {0} characters.", context="press_tr").format(
				MAX_FEEDBACK_LENGTH
			),
			frappe.ValidationError,
		)
	return feedback.strip()


@mcp.tool()
@recorded
def uninstall_app(
	site: str,
	app: str,
	backup_offsite_first: bool = False,
	feedback: str = "",
	confirm: bool = False,
) -> dict:
	"""Uninstall an app from an active site, with an optional offsite backup and feedback.

	Without confirm=true this returns a preview and changes nothing.
	"""
	cleaned_site = _require("Site", site)
	cleaned_app = _clean_name(app)
	if not isinstance(backup_offsite_first, bool):
		frappe.throw(
			_("backup_offsite_first must be true or false.", context="press_tr"), frappe.ValidationError
		)
	cleaned_feedback = _clean_feedback(feedback)
	site_doc = frappe.get_doc("Site", cleaned_site)
	if site_doc.status != ACTIVE_SITE_STATUS:
		frappe.throw(_("The site is not active.", context="press_tr"))
	if cleaned_app in PROTECTED_APPS:
		frappe.throw(_("This app cannot be uninstalled.", context="press_tr"))
	if not any(row.app == cleaned_app for row in site_doc.apps or []):
		frappe.throw(_("The app is not installed on this site.", context="press_tr"))
	details = {
		"site": cleaned_site,
		"app": cleaned_app,
		"backup_offsite_first": backup_offsite_first,
		"feedback": cleaned_feedback,
	}
	if confirm is not True:
		return _preview("uninstall_app", **details)
	with _acting_team(site_doc.team):
		# Press records the feedback, queues the Agent Job and returns its name.
		# Positional, in the order of Press `Site.uninstall_app(app, create_offsite_backup, feedback)`.
		job = site_doc.uninstall_app(cleaned_app, backup_offsite_first, cleaned_feedback)
	return {"action": "uninstall_app", **details, "status": "triggered", "job": job}


@mcp.tool()
@recorded
def change_app_plan(subscription: str, new_plan: str, confirm: bool = False) -> dict:
	"""Move an enabled Marketplace app subscription to another plan of the same app.

	A disabled subscription is refused: this tool never turns a subscription on.
	Without confirm=true this returns a preview and changes nothing.
	"""
	cleaned_subscription = _require("Subscription", subscription)
	doc = frappe.get_doc("Subscription", cleaned_subscription)
	if doc.document_type != "Marketplace App":
		frappe.throw(_("The subscription is not for a Marketplace app.", context="press_tr"))
	if not _is_on(doc.enabled):
		frappe.throw(_("The subscription is disabled.", context="press_tr"))
	cleaned_plan = _check_app_plan(doc.document_name, new_plan)
	if confirm is not True:
		return _preview(
			"change_app_plan",
			subscription=cleaned_subscription,
			current_plan=doc.plan,
			new_plan=cleaned_plan,
		)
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
	answer = doc.change_plan(cleaned_plan)
	if isinstance(answer, dict) and answer.get("card_required"):
		# CC-P220: a trial site without a stored card keeps its plan. The team pays first.
		return {
			"action": "change_site_plan",
			"site": cleaned_site,
			"plan": cleaned_plan,
			"status": "card_required",
		}
	return {"action": "change_site_plan", "site": cleaned_site, "plan": cleaned_plan, "status": "done"}


@mcp.tool()
@recorded
def get_invoices(team: str, limit: int = DEFAULT_LIMIT) -> list:
	"""List the latest invoices of a team the service account may see. Read only."""
	cleaned_team = _visible_team(team)
	rows = frappe.get_all(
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
	return mask(_json_safe(rows))


@mcp.tool()
@recorded
def get_upcoming_invoice(team: str) -> dict | None:
	"""Show the open invoice of a team the service account may see, for the current period. Read only."""
	cleaned_team = _visible_team(team)
	invoice = frappe.get_doc("Team", cleaned_team).get_upcoming_invoice()
	if not invoice:
		return None
	return mask(
		{
			"name": invoice.name,
			"currency": invoice.currency,
			"total": invoice.total,
			"period_start": str(invoice.period_start) if invoice.period_start is not None else None,
			"period_end": str(invoice.period_end) if invoice.period_end is not None else None,
		}
	)


@mcp.tool()
@recorded
def get_team(team: str) -> dict:
	"""Show the billing summary of a team the service account may see. E-mail and phone are masked. Read only."""
	cleaned_team = _visible_team(team)
	row = frappe.db.get_value(
		"Team",
		cleaned_team,
		["name", "team_title", "enabled", "user", "billing_email", "currency", "country", "payment_mode"],
		as_dict=True,
	)
	return mask(_json_safe(row or {}))


@mcp.tool()
@recorded
def get_balance_transactions(team: str, limit: int = DEFAULT_LIMIT) -> list:
	"""List the latest submitted balance transactions of a team the service account may see.

	E-mail addresses and phone numbers in the result are masked. Read only.
	"""
	cleaned_team = _visible_team(team)
	rows = frappe.get_all(
		"Balance Transaction",
		filters={"team": cleaned_team, "docstatus": 1},
		fields=[
			"name",
			"type",
			"source",
			"amount",
			"currency",
			"ending_balance",
			"description",
			"invoice",
			"creation",
		],
		order_by="creation desc, name desc",
		limit_page_length=_limit(limit),
	)
	return mask(_json_safe(rows))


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
	return _json_safe(row)
