# SPDX-License-Identifier: MIT
"""HTTP entry point of the support agent's ticket view (CC-P387).

Rules live in `platform_core.support_agent_view`. Contract: `contracts/platform_core-support.openapi.yaml`.
"""

from __future__ import annotations

import frappe

from platform_core import support_agent_view


def support_agent_ticket_service() -> support_agent_view.SupportAgentTicketService:
	"""Return the production `SupportAgentTicketService` for the active tenant site."""
	return support_agent_view.default_support_agent_ticket_service()


@frappe.whitelist(methods=["GET"])
def get_agent_ticket(ticket: str) -> dict[str, str | None]:
	"""Open a Helpdesk ticket for a support agent: permitted ticket fields and the customer name only."""
	user = str(getattr(frappe.session, "user", "") or "").strip()
	service = support_agent_ticket_service()
	service.require_available()
	if not frappe.has_permission(support_agent_view.TICKET_DOCTYPE, "read", user=user):
		frappe.throw(
			frappe._("Not permitted.", context=support_agent_view.TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	view = service.open_ticket(ticket, user)
	headers = getattr(frappe.local, "response_headers", None)
	if hasattr(headers, "update"):
		headers.update({"Cache-Control": "private, no-store"})
	return view.to_dict()
