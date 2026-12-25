# SPDX-License-Identifier: AGPL-3.0
"""CC-47: HTTP methods for recording and reading company deletion count history."""

import frappe
from frappe import _

from press_tr.press_identity.deletion_history import (
	DELETION_HISTORY_DOCTYPE,
	OPERATOR_ROLE,
	DeletionHistoryRecorder,
	FrappeDeletionHistoryStore,
	IdentitySyncDeletionEventSource,
)


def _require_team_name(team: str) -> str:
	if not isinstance(team, str) or not team.strip():
		frappe.throw(
			_("Choose the company whose deletion history you want to access.", context="press_tr"),
			frappe.ValidationError,
		)
	return team.strip()


@frappe.whitelist(methods=["POST"])
def record_deletion_outcome(team: str, outcome: dict) -> dict:
	"""Record one completed deletion outcome for a company without storing record contents."""
	frappe.only_for(OPERATOR_ROLE)
	team_name = _require_team_name(team)
	frappe.get_doc("Team", team_name).check_permission("write")
	if not frappe.has_permission(DELETION_HISTORY_DOCTYPE, "create") or not frappe.has_permission(
		DELETION_HISTORY_DOCTYPE, "read"
	):
		frappe.throw(
			_("You do not have permission to write company deletion history.", context="press_tr"),
			frappe.PermissionError,
		)
	recorder = DeletionHistoryRecorder(FrappeDeletionHistoryStore(frappe))
	return recorder.record_outcome(outcome, expected_team=team_name)


@frappe.whitelist(methods=["POST"])
def sync_deletion_history(team: str) -> dict:
	"""Pull completed deletion outcomes of one company from the event source and record each once."""
	frappe.only_for(OPERATOR_ROLE)
	team_name = _require_team_name(team)
	frappe.get_doc("Team", team_name).check_permission("write")
	if not frappe.has_permission(DELETION_HISTORY_DOCTYPE, "create") or not frappe.has_permission(
		DELETION_HISTORY_DOCTYPE, "read"
	):
		frappe.throw(
			_("You do not have permission to write company deletion history.", context="press_tr"),
			frappe.PermissionError,
		)
	recorder = DeletionHistoryRecorder(
		FrappeDeletionHistoryStore(frappe),
		IdentitySyncDeletionEventSource(frappe),
	)
	return recorder.sync_team(team_name)


@frappe.whitelist(methods=["GET"])
def get_deletion_history(team: str) -> dict:
	"""Read one company's recorded deletion count history and total deleted record count."""
	frappe.only_for(OPERATOR_ROLE)
	team_name = _require_team_name(team)
	frappe.get_doc("Team", team_name).check_permission("read")
	if not frappe.has_permission(DELETION_HISTORY_DOCTYPE, "read"):
		frappe.throw(
			_("You do not have permission to read company deletion history.", context="press_tr"),
			frappe.PermissionError,
		)
	recorder = DeletionHistoryRecorder(FrappeDeletionHistoryStore(frappe))
	return recorder.team_history(team_name)
