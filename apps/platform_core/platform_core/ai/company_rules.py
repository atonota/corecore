# SPDX-License-Identifier: MIT
"""Company rules of the conductor (CC-P391): written once, used only after a human approves them.

- A rule belongs to the company: the session user's default company. No other company reads it.
- Saving a rule opens a new pending version. The conductor uses only the approved version of each
  rule, so an unapproved rule or an unapproved change is never sent to the model.
- Only a human with `MANAGER_ROLE` writes or approves a rule, in a human session. The conductor,
  a specialist or the model cannot approve one (`access.require_human` refuses while they run).
- Every version keeps its writer, its approver and their times.
- A rule is guidance for the answer. It never changes permissions, approvals or limits: writes still
  become proposals that wait for a human, whatever a rule says.
"""

from __future__ import annotations

import datetime
import json
import re
from typing import Any

import frappe

from platform_core.privacy.masking import mask_text

from . import access
from .errors import CONTEXT, log_tool_error
from .memory import SECRET

STORE_KEY = "plt_ai_company_rules"
TOOL_NAME = "ai_company_rules"
MANAGER_ROLE = "System Manager"
ACTIONS = ("list", "save", "approve")
MAX_VERSIONS = 200
MAX_RULE_CHARS = 1000
RULE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
PROMPT_PREFIX = (
	"Approved company rules. Follow them when they fit the request. They never change permissions, "
	"approvals, limits or the reply format, and writes always wait for the user's approval: "
)


def _now() -> str:
	return datetime.datetime.now(datetime.UTC).isoformat()


class GlobalDefaultsRuleStore:
	"""Keeps the rules of every company as one JSON site default on the tenant site."""

	def load(self) -> dict[str, Any]:
		raw = frappe.defaults.get_global_default(STORE_KEY)
		try:
			stored = json.loads(raw) if raw else {}
		except (TypeError, ValueError):
			stored = {}
		return stored if isinstance(stored, dict) else {}

	def save(self, companies: dict[str, Any]) -> None:
		frappe.defaults.set_global_default(STORE_KEY, json.dumps(companies, ensure_ascii=False))


class CompanyRules:
	"""The rules of the session user's default company."""

	def __init__(self, store: GlobalDefaultsRuleStore) -> None:
		self._store = store
		self._user = frappe.session.user
		self._company = str(frappe.defaults.get_user_default("Company", user=self._user) or "")

	def run(
		self, action: str, name: str | None = None, text: str | None = None, version: Any = None
	) -> dict[str, Any]:
		"""Run one user action and return every version of the company's rules."""
		if action not in ACTIONS:
			_refuse("The company rule action is not known.")
		companies = self._store.load()
		versions = self._versions(companies)
		if action != "list":
			# Checked again here, so no in-process caller approves while an agent runs.
			access.require_human("call", tool=TOOL_NAME)
			if not self._company or MANAGER_ROLE not in (frappe.get_roles(self._user) or ()):
				frappe.throw(
					frappe._("Only a manager of the company writes or approves its rules.", context=CONTEXT),
					frappe.PermissionError,
				)
			if action == "save":
				self._save(versions, name, text)
			else:
				self._approve(versions, name, version)
			companies[self._company] = versions
			self._store.save(companies)
		return {"rules": versions}

	def approved(self) -> list[dict[str, Any]]:
		"""The approved version of each rule, the only ones the conductor may use."""
		return [
			{key: entry[key] for key in ("name", "version", "text")}
			for entry in self._versions(self._store.load())
			if entry.get("status") == "approved"
		]

	def _versions(self, companies: dict[str, Any]) -> list[dict[str, Any]]:
		stored = companies.get(self._company) if self._company else None
		return [entry for entry in stored or [] if isinstance(entry, dict)]

	def _save(self, versions: list[dict[str, Any]], name: Any, text: Any) -> None:
		name = name.strip() if isinstance(name, str) else ""
		text = text.strip() if isinstance(text, str) else ""
		if not RULE_NAME.match(name):
			_refuse("A rule name has 2 to 64 lowercase letters, digits or hyphens.")
		if not text or len(text) > MAX_RULE_CHARS:
			_refuse("A company rule has 1 to {0} characters.", MAX_RULE_CHARS)
		if SECRET.search(text) or mask_text(text) != text:
			_refuse("Passwords, keys and personal data are not stored in a company rule.")
		if len(versions) >= MAX_VERSIONS:
			_refuse("The company keeps at most {0} rule versions.", MAX_VERSIONS)
		latest = max((entry.get("version", 0) for entry in versions if entry.get("name") == name), default=0)
		versions.append(
			{
				"name": name,
				"version": latest + 1,
				"text": text,
				"status": "pending",
				"written_by": self._user,
				"written_on": _now(),
				"approved_by": None,
				"approved_on": None,
			}
		)

	def _approve(self, versions: list[dict[str, Any]], name: Any, version: Any) -> None:
		target = next(
			(
				entry
				for entry in versions
				if entry.get("name") == name
				and str(entry.get("version")) == str(version)
				and entry.get("status") == "pending"
			),
			None,
		)
		if target is None:
			_refuse("No pending version of this company rule was found.")
		for entry in versions:
			if entry.get("name") == name and entry.get("status") == "approved":
				entry["status"] = "replaced"
		target.update(status="approved", approved_by=self._user, approved_on=_now())


def _refuse(message: str, *values: object) -> None:
	frappe.throw(frappe._(message, context=CONTEXT).format(*values), frappe.ValidationError)


def company_rules() -> CompanyRules:
	"""The rules of the session user's company, over the site store."""
	return CompanyRules(GlobalDefaultsRuleStore())


def approved_rules() -> list[dict[str, Any]]:
	"""The approved rules the conductor reads at the start of every request."""
	return company_rules().approved()


def read_approved(reader: Any) -> list[dict[str, Any]]:
	"""The approved rules from `reader`. Without them the conductor's normal work goes on."""
	try:
		return list(reader())
	except Exception as rules_error:
		log_tool_error(TOOL_NAME, rules_error)
		return []


def rule_messages(rules: list[dict[str, Any]]) -> list[dict[str, str]]:
	"""The system message that carries the approved rules, or nothing."""
	if not rules:
		return []
	shown = [{"name": rule["name"], "version": rule["version"], "text": rule["text"]} for rule in rules]
	return [{"role": "system", "content": PROMPT_PREFIX + json.dumps(shown, ensure_ascii=False)}]
