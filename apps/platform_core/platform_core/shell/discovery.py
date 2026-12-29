# SPDX-License-Identifier: MIT
"""G-140: the discovery engine on the site. The rules are in `discovery_rules`.

Each installed application declares its rules in the `discovery_rules` hook of its own
`hooks.py`. A rule may name only its own application. The server checks the session user's
right on the task and evaluates the condition with that user's rights.
Contract: `contracts/platform_core-discovery.openapi.yaml`.
"""

import frappe
from frappe.utils import getdate, today

from platform_core.shell.discovery_rules import (
	IDENTIFIER,
	DiscoveryRuleError,
	activation_summary,
	normalize_rule,
	record_completed,
	record_dismissed,
	record_shown,
	select_suggestions,
	state_name,
)

DOCTYPE = "PLT Discovery State"
HOOK = "discovery_rules"
STATE_FIELDS = ["user", "rule_id", "impressions", "last_shown_on", "dismissed", "completed"]
REPORT_ROLE = "System Manager"


def _invalid() -> None:
	frappe.throw(frappe._("The suggestion is not valid.", context="shell.discovery"), frappe.ValidationError)


def declared_rules() -> list[dict]:
	"""Read and check the rules of every installed application. A broken rule is left out and logged."""
	rules = {}
	for app in frappe.get_installed_apps():
		for raw in frappe.get_hooks(HOOK, app_name=app) or []:
			try:
				rule = normalize_rule(raw)
			except DiscoveryRuleError as error:
				frappe.log_error(
					frappe._("Discovery rule of {0} is not valid: {1}", context="platform_core.shell").format(
						app, error.code
					),
					"G-140 discovery",
				)
				continue
			# A rule speaks only for its own application. The first declaration of an id wins.
			if rule["app"] != app or rule["id"] in rules:
				frappe.log_error(
					frappe._("Discovery rule of {0} is not valid: {1}", context="platform_core.shell").format(app, "app"),
					"G-140 discovery",
				)
				continue
			rules[rule["id"]] = rule
	return list(rules.values())


def _allowed(rule: dict, user: str) -> bool:
	"""The user may do the task and may read the records the condition looks at."""
	condition_doctype = rule["condition"]["doctype"]
	for doctype in {rule["doctype"], condition_doctype}:
		if not frappe.db.exists("DocType", doctype):
			return False
	return bool(
		frappe.has_permission(rule["doctype"], rule["ptype"], user=user)
		and frappe.has_permission(condition_doctype, "read", user=user)
	)


def _needed(rule: dict) -> bool:
	"""Evaluate the condition as the session user. Record rules of the user apply."""
	condition = rule["condition"]
	if condition["type"] == "no_records":
		return not frappe.get_list(condition["doctype"], pluck="name", limit_page_length=1)
	return False


def _state_rows(fields, *, user=None):
	filters = {"user": user} if user else {}
	while True:
		rows = frappe.get_all(
			DOCTYPE, filters=filters, fields=["name", *fields],
			order_by="name asc", limit_page_length=200, for_update=user is not None,
		)
		yield from rows
		if len(rows) < 200:
			return
		filters["name"] = (">", rows[-1].name)


def _states(user: str) -> dict:
	# Serialize both first impressions and dismissals, including when no state row exists yet.
	if not user or user == "Guest" or user != frappe.session.user:
		raise frappe.PermissionError
	if not frappe.db.get_value("User", user, "name", for_update=True):
		raise frappe.PermissionError
	rows = _state_rows(STATE_FIELDS, user=user)
	return {
		row.rule_id: {
			"rule_id": row.rule_id,
			"impressions": int(row.impressions or 0),
			"last_shown_on": getdate(row.last_shown_on) if row.last_shown_on else None,
			"dismissed": bool(row.dismissed),
			"completed": bool(row.completed),
		}
		for row in rows
	}


def _fresh(rule_id: str) -> dict:
	return {
		"rule_id": rule_id,
		"impressions": 0,
		"last_shown_on": None,
		"dismissed": False,
		"completed": False,
	}


def _write_state(user: str, state: dict) -> None:
	if not user or user == "Guest" or user != frappe.session.user:
		raise frappe.PermissionError
	name = state_name(user, state["rule_id"])
	values = {
		"impressions": state["impressions"],
		"last_shown_on": state["last_shown_on"],
		"dismissed": int(state["dismissed"]),
		"completed": int(state["completed"]),
	}
	owner = frappe.db.get_value(DOCTYPE, name, "user", for_update=True)
	if owner is None:
		doc = frappe.new_doc(DOCTYPE)
		doc.update({"user": user, "rule_id": state["rule_id"], **values})
		from platform_core.shell.doctype.plt_discovery_state.plt_discovery_state import _pending

		token = _pending.set(doc)
		try:
			doc.insert(set_name=name)
		finally:
			_pending.reset(token)
	elif owner == user:
		frappe.db.set_value(DOCTYPE, name, values)
	else:
		raise frappe.PermissionError


def _public(rule: dict) -> dict:
	return {
		"id": rule["id"],
		"app": rule["app"],
		"title": frappe._(rule["title"]),
		"description": frappe._(rule["description"]),
		"route": rule["route"],
	}


def get_suggestions(user: str) -> list[dict]:
	"""Return the user's suggestions and count the impressions. Marks done tasks as activations."""
	rules = declared_rules()
	states = _states(user)
	day = getdate(today())
	# Activation: the user saw a suggestion and later did the task.
	for rule in rules:
		state = states.get(rule["id"])
		if state and state["impressions"] and not (state["completed"] or state["dismissed"]):
			if _allowed(rule, user) and not _needed(rule):
				states[rule["id"]] = record_completed(state)
				_write_state(user, states[rule["id"]])
	chosen = select_suggestions(rules, states, allowed=lambda rule: _allowed(rule, user), needed=_needed)
	for rule in chosen:
		before = states.get(rule["id"]) or _fresh(rule["id"])
		after = record_shown(before, day)
		if after != before:
			_write_state(user, after)
	return [_public(rule) for rule in chosen]


def dismiss_suggestion(user: str, rule_id: object) -> dict:
	"""Close one suggestion for the user. It never returns. Unknown rules are refused."""
	if not isinstance(rule_id, str) or not IDENTIFIER.fullmatch(rule_id):
		_invalid()
	if rule_id not in {rule["id"] for rule in declared_rules()}:
		_invalid()
	state = _states(user).get(rule_id) or _fresh(rule_id)
	_write_state(user, record_dismissed(state))
	return {"rule_id": rule_id, "dismissed": True}


def read_activation_report() -> dict:
	"""Count users per rule. Names no user. System Manager only."""
	frappe.only_for(REPORT_ROLE)
	rows = _state_rows(["rule_id", "impressions", "dismissed", "completed"])
	states = [
		{
			"rule_id": row.rule_id,
			"impressions": int(row.impressions or 0),
			"dismissed": bool(row.dismissed),
			"completed": bool(row.completed),
		}
		for row in rows
	]
	declared = {rule["id"] for rule in declared_rules()}
	summary = {row["rule_id"]: row for row in activation_summary(states)}
	for rule_id in declared - set(summary):
		summary[rule_id] = {
			"rule_id": rule_id,
			"shown": 0,
			"dismissed": 0,
			"completed": 0,
			"activation_rate": 0.0,
		}
	return {"rules": [summary[key] for key in sorted(summary)]}


def delete_user_states(user, method=None):
	"""Remove the user's discovery states before Frappe checks links to the user."""
	frappe.db.delete(DOCTYPE, {"user": user.name})
