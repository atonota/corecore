# SPDX-License-Identifier: AGPL-3.0
"""CC-P330: HTTP methods for contract-bound support response time and service credit.

A Press System Manager calls them in Desk over Tailscale. Each team's support contract lives in the
Press site configuration under ``ptr_support_contracts``, keyed by team name. The calculation itself
is in ``press_tr.support.sla`` and has no Frappe import.
"""

import frappe

from press_tr.support import sla

OPERATOR_ROLE = "System Manager"
SUPPORT_CONTRACTS_KEY = "ptr_support_contracts"


class SiteConfigContractSource:
	"""Reads one team's support contract from the Press site configuration."""

	def __init__(self, conf=None) -> None:
		self._conf = conf

	def contract(self, team: str):
		conf = frappe.conf if self._conf is None else self._conf
		contracts = (conf or {}).get(SUPPORT_CONTRACTS_KEY) or {}
		return contracts.get(team) if isinstance(contracts, dict) else None


def _team(team: str):
	if not isinstance(team, str) or not team.strip() or len(team) > 140:
		frappe.throw(
			frappe._("The support contract or the request values are not valid.", context="press_tr"),
			frappe.ValidationError,
		)
	return frappe.get_doc("Team", team.strip())


def _calculate(calculate):
	try:
		return calculate(sla.SupportSlaService(SiteConfigContractSource()))
	except sla.MissingSupportContract:
		frappe.throw(
			frappe._("This team has no support contract.", context="press_tr"), frappe.DoesNotExistError
		)
	except ValueError:
		frappe.throw(
			frappe._("The support contract or the request values are not valid.", context="press_tr"),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def response_time(team: str, language: str, opened_at: str, answered_at: str) -> dict:
	"""Count only the minutes inside the team contract's support window for this language."""
	frappe.only_for(OPERATOR_ROLE)
	team_doc = _team(team)
	team_doc.check_permission("read")
	return _calculate(lambda service: service.response_time(team_doc.name, language, opened_at, answered_at))


@frappe.whitelist(methods=["POST"])
def service_credit(team: str, outage_minutes: int) -> dict:
	"""Calculate the service credit of one outage under the team's contract, never above its cap."""
	frappe.only_for(OPERATOR_ROLE)
	team_doc = _team(team)
	team_doc.check_permission("read")
	return _calculate(lambda service: service.service_credit(team_doc.name, outage_minutes))
