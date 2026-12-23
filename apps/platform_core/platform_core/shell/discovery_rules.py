# SPDX-License-Identifier: MIT
"""G-140: rules of the discovery engine. Pure functions, no Frappe import.

Applications declare discovery rules. The server checks each rule with the session user's
rights and suggests the next meaningful task, for example "Define leave types" when a site
has no leave type yet. A suggestion can be dismissed and never returns. Suggestions are
limited per answer and per user, and each user's state measures activation.
Contract: `contracts/platform_core-discovery.openapi.yaml`.
"""

import hashlib
import re
from datetime import date

IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
APP = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
ROUTE = re.compile(r"^/panel(/[A-Za-z0-9._~-]+)*/?$")
# Only rights that start a task. A suggestion never leads to a delete.
PTYPES = ("read", "create", "write", "submit")
# Each condition type reads data in one fixed way. Rules cannot bring their own query.
CONDITIONS = ("no_records",)
FIELDS = {"id", "app", "title", "description", "route", "doctype", "ptype", "condition"}
OPTIONAL = {"priority"}
DEFAULT_PRIORITY = 100
MAX_PRIORITY = 10_000
MAX_TEXT = 140
MAX_DESCRIPTION = 500
MAX_DOCTYPE = 140
# Frequency limits. An answer holds at most this many suggestions.
MAX_SUGGESTIONS = 3
# A suggestion is shown on at most this many different days to one user.
MAX_IMPRESSION_DAYS = 5


class DiscoveryRuleError(ValueError):
	"""A declared rule breaks the contract. `code` names the field."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


def _text(text: object, code: str, limit: int) -> str:
	if not isinstance(text, str) or not text.strip() or len(text) > limit:
		raise DiscoveryRuleError(code)
	return text.strip()


def _doctype(doctype: object, code: str) -> str:
	return _text(doctype, code, MAX_DOCTYPE)


def _condition(condition: object) -> dict:
	if (
		not isinstance(condition, dict)
		or set(condition) != {"type", "doctype"}
		or condition["type"] not in CONDITIONS
	):
		raise DiscoveryRuleError("condition")
	try:
		return {"type": condition["type"], "doctype": _doctype(condition["doctype"], "condition")}
	except DiscoveryRuleError:
		raise DiscoveryRuleError("condition") from None


def _route(route: object) -> str:
	if not isinstance(route, str) or not ROUTE.fullmatch(route) or ".." in route.split("/"):
		raise DiscoveryRuleError("route")
	return route


def _priority(priority: object) -> int:
	if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= MAX_PRIORITY:
		raise DiscoveryRuleError("priority")
	return priority


def normalize_rule(raw: dict) -> dict:
	"""Check a declared rule and return it in the evaluated shape."""
	if not isinstance(raw, dict) or not FIELDS <= set(raw) or set(raw) - FIELDS - OPTIONAL:
		raise DiscoveryRuleError("fields")
	rule_id = raw["id"]
	if not isinstance(rule_id, str) or not IDENTIFIER.fullmatch(rule_id) or ".." in rule_id:
		raise DiscoveryRuleError("id")
	if not isinstance(raw["app"], str) or not APP.fullmatch(raw["app"]):
		raise DiscoveryRuleError("app")
	if raw["ptype"] not in PTYPES:
		raise DiscoveryRuleError("ptype")
	return {
		"id": rule_id,
		"app": raw["app"],
		"title": _text(raw["title"], "title", MAX_TEXT),
		"description": _text(raw["description"], "description", MAX_DESCRIPTION),
		"route": _route(raw["route"]),
		"doctype": _doctype(raw["doctype"], "doctype"),
		"ptype": raw["ptype"],
		"condition": _condition(raw["condition"]),
		"priority": _priority(raw.get("priority", DEFAULT_PRIORITY)),
	}


def is_closed(state: dict | None) -> bool:
	"""A dismissed, completed or worn out suggestion is not shown again."""
	if state is None:
		return False
	return bool(state["dismissed"] or state["completed"] or state["impressions"] >= MAX_IMPRESSION_DAYS)


def select_suggestions(rules: list[dict], states: dict, *, allowed, needed) -> list[dict]:
	"""Pick the suggestions for one user, most important first.

	`allowed(rule)` checks the user's right on the task. `needed(rule)` evaluates the condition.
	The right is checked first, so the condition never reads data for a user without the right.
	"""
	chosen = []
	for rule in sorted(rules, key=lambda r: (r["priority"], r["id"])):
		if len(chosen) >= MAX_SUGGESTIONS:
			break
		if is_closed(states.get(rule["id"])):
			continue
		if allowed(rule) and needed(rule):
			chosen.append(rule)
	return chosen


def record_shown(state: dict, today: date) -> dict:
	"""Count an impression. Several answers on the same day count once."""
	if state["last_shown_on"] == today:
		return dict(state)
	return {**state, "impressions": state["impressions"] + 1, "last_shown_on": today}


def record_dismissed(state: dict) -> dict:
	return {**state, "dismissed": True}


def record_completed(state: dict) -> dict:
	"""The user did the suggested task after seeing it. This is an activation."""
	return {**state, "completed": True}


def state_name(user: str, rule_id: str) -> str:
	"""Stable document name for one user and one rule. The email does not appear in it."""
	digest = hashlib.sha256(f"{user}\n{rule_id}".encode()).hexdigest()[:32]
	return f"DS-{digest}"


def activation_summary(states: list[dict]) -> list[dict]:
	"""Count users per rule: shown, dismissed and completed. The rate is completed over shown."""
	totals: dict[str, dict] = {}
	for state in states:
		row = totals.setdefault(
			state["rule_id"], {"rule_id": state["rule_id"], "shown": 0, "dismissed": 0, "completed": 0}
		)
		if state["impressions"] > 0:
			row["shown"] += 1
			row["dismissed"] += 1 if state["dismissed"] else 0
			row["completed"] += 1 if state["completed"] else 0
	return [
		{**row, "activation_rate": round(row["completed"] / row["shown"], 4) if row["shown"] else 0.0}
		for row in sorted(totals.values(), key=lambda r: r["rule_id"])
	]
