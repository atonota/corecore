"""Endpoints of the AI access layer. The business rules live in the `platform_core.ai` module.

Contract: contracts/platform_core-ai.openapi.yaml

The endpoints stay thin, so the permission checks live in the module, not in these functions.
The security gate's `frappe-missing-permission` rule looks for a check inside the function body.
Each suppression below names the function that does the check. `api/test_ai.py` proves every
protected endpoint refuses guests and that discovery exposes only public metadata.
"""

import frappe
from frappe.rate_limiter import rate_limit
from werkzeug.wrappers import Response

from platform_core.ai import (
	access,
	agent_token,
	invoice_draft,
	memory,
	oauth,
	proposals,
	registry,
	report_question,
	retention,
	revert,
)
from platform_core.ai import mcp as mcp_endpoint
from platform_core.identity import step_up


# Checked in `mcp._check_principal` (identity type) and, per tool, by the tool's own permission check.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True)
def mcp() -> Response:
	"""MCP endpoint. Requires an accepted session or bearer credential."""
	return mcp_endpoint.handle()


# This public document discloses only validated discovery settings when OAuth is enabled.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60)
def mcp_resource_metadata() -> Response:
	"""Return the OAuth protected resource metadata as bare JSON."""
	return oauth.resource_metadata()


# Checked in `access.require_human`: a human session with a CSRF token. The token acts only as that user.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def issue_agent_token() -> dict:
	"""Issue a short-lived agent token from a human session."""
	return agent_token.issue()


# Checked in `access.human_call`. The query in `store.proposals_of` is limited to the session user.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def list_proposals(status: str | None = None, limit: int = 20, start: int = 0) -> dict:
	"""List the session user's write proposals page by page."""
	return proposals.list_for_human(status, limit, start)


# Checked in `access.human_call` and per row in `proposals.second_approver_problem`: write permission on the target.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def list_second_approvals(limit: int = 20, start: int = 0) -> dict:
	"""List other users' R3 proposals that the session user may approve as the second person."""
	return proposals.list_second_approvals_for_human(limit, start)


# Checked in `proposals._own`: the proposal must belong to the session user.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def get_proposal(proposal_id: str) -> dict:
	"""Return the preview, digest and status of a proposal."""
	return proposals.read_for_human(proposal_id)


# Checked in `proposals.approve`: human session, owner or a permitted second person for R3, digest,
# then the tool's permission again.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def approve_proposal(proposal_id: str, digest: str) -> dict:
	"""Approve the proposal and execute the action in this request. May be destructive."""
	step_up.require("platform_core.api.ai.approve_proposal")
	return proposals.approve(proposal_id, digest)


# Checked in `proposals._own`: the proposal must belong to the session user.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def reject_proposal(proposal_id: str) -> dict:
	"""Reject a pending proposal."""
	return proposals.reject(proposal_id)


# Checked in `report_question.ask` and `conductor.ask`: `access.require_human`. A report runs only on the
# user's own report path. Each specialist call checks its own roles and switch.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True)
def ask_conductor(message: str, history: list | str | None = None) -> dict:
	"""Send one message to the conductor, the single assistant that splits work across specialists.

	A question that asks for a figure goes to a permitted report first (CC-P376).
	"""
	return report_question.ask(message, history)


# Checked in `proposals._own`: the proposal must belong to the session user.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def resolve_proposal(proposal_id: str, outcome: str) -> dict:
	"""Close a proposal with an unknown result by a human decision."""
	return proposals.resolve(proposal_id, outcome)


# Checked in `proposals._own`: the source proposal must belong to the session user. The new
# proposal's preview checks the write permission on the record again.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def propose_revert(proposal_id: str) -> dict:
	"""Open a pending proposal that writes the old values of an applied proposal back."""
	return revert.propose(proposal_id)


# Checked in `retention.purge`: `frappe.only_for("System Manager")`.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def purge_logs(
	older_than_days: int = retention.MIN_DAYS, dry_run: bool = True, confirmation_token: str | None = None
) -> dict:
	"""Count records past retention, or delete them with the confirmation token of that count. Destructive."""
	step_up.require("platform_core.api.ai.purge_logs")
	return access.human_call(
		"call",
		"purge_logs",
		lambda: retention.purge_from_web(older_than_days, dry_run, confirmation_token),
	)


# Checked in `registry.set_specialist_enabled`: `frappe.only_for("System Manager")`.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def set_specialist_enabled(specialist: str, enabled: bool) -> dict:
	"""Open or close one AI specialist on this site. Opening clears the reason it was closed for."""
	step_up.require("platform_core.api.ai.set_specialist_enabled")
	return access.human_call(
		"call",
		"set_specialist_enabled",
		lambda: registry.set_specialist_enabled(specialist, enabled),
		target_name=specialist,
		target_field="enabled" if enabled else "disabled",
	)


# Checked in `invoice_draft.propose_file`: `access.require_human` and read permission on the File.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True)
def propose_invoice_draft(file: str) -> dict:
	"""Read an uploaded PDF invoice into a proposal that waits for human approval (CC-P375)."""
	return invoice_draft.propose_file(file)


# Checked in `invoice_draft.approve_values`: `access.require_human`; the hook app inserts as the session user.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def approve_invoice_draft(values: dict | str) -> dict:
	"""Open an unsubmitted draft from the invoice values a human approved (CC-P375)."""
	# The hook path comes from the hooks.py of an installed app, not from the request.
	hooks = frappe.get_hooks(invoice_draft.DRAFT_HOOK)
	maker = frappe.get_attr(hooks[-1]) if hooks else None
	return invoice_draft.approve_values(frappe.parse_json(values), maker)


# Checked in `access.require_human`. The memory belongs to the session user and company.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def manage_memory(action: str = "list", fact_id: str | None = None, text: str | None = None) -> dict:
	"""List, turn on or off, save or delete the conductor's memory of the session user (CC-P393)."""
	access.require_human("call", tool="ai_conductor_memory")
	return memory.conductor_memory().run(action, fact_id, text)
