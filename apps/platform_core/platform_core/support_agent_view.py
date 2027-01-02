# SPDX-License-Identifier: MIT
"""CC-P387: a support agent's view of a Helpdesk ticket with only the fields an agent may see.

Helpdesk v16.4.0 links its `HD Customer` to the ERPNext `Customer` when its ERPNext integration
is on (`helpdesk/integrations/erpnext`). It also mirrors the agent's customer shares to ERPNext.
Frappe 16 opens a shared record without a role permission (`frappe/permissions.py`,
`false_if_not_shared`), so the agent's view is built on the server from a fixed list of ticket
fields and the customer name. No invoice field, no amount and no free text of the ticket leaves
the server here. Invoice amounts come only from the accounting module of `erpnext_bridge`, which
requires the role permission on the invoice type.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

import frappe

TICKET_DOCTYPE = "HD Ticket"
HD_CUSTOMER_DOCTYPE = "HD Customer"
HELPDESK_APP = "helpdesk"
TRANSLATION_CONTEXT = "platform_core.support"
# Helpdesk roles of a support agent.
AGENT_ROLES = frozenset({"Agent", "Agent Manager"})
# The ticket fields an agent sees in this view. The list is closed: a new field needs a review.
TICKET_FIELDS = ("name", "subject", "status", "priority", "raised_by", "customer")
MAX_TICKET_ID_LENGTH = 140


class AgentViewUnavailableError(frappe.ValidationError):
	"""Helpdesk is not installed on this site."""

	http_status_code = 503


def _deny() -> None:
	# The same answer for a missing and a closed ticket, so the answer reveals no ticket name.
	raise frappe.PermissionError(frappe._("Not permitted.", context=TRANSLATION_CONTEXT))


@dataclass(frozen=True)
class AgentTicketView:
	"""The permitted fields of one ticket and the name of its customer."""

	name: str
	subject: str | None
	status: str | None
	priority: str | None
	raised_by: str | None
	customer: str | None
	customer_name: str | None

	def to_dict(self) -> dict[str, str | None]:
		return {
			"name": self.name,
			"subject": self.subject,
			"status": self.status,
			"priority": self.priority,
			"raised_by": self.raised_by,
			"customer": self.customer,
			"customer_name": self.customer_name,
		}


class AgentTicketGateway(Protocol):
	"""Helpdesk records read for `SupportAgentTicketService`."""

	def helpdesk_installed(self) -> bool:
		"""Return whether Helpdesk is installed on this site."""

	def roles(self, user: str) -> frozenset[str]:
		"""Return the roles of `user`."""

	def read_ticket(self, ticket: str, user: str) -> Mapping[str, object] | None:
		"""Return the `TICKET_FIELDS` of `ticket`, or `None` when it is missing or `user` cannot read it."""

	def customer_name(self, customer: str) -> str | None:
		"""Return the display name of the Helpdesk customer `customer`."""


class FrappeAgentTicketGateway:
	"""Reads Helpdesk records through the Frappe document API and Frappe's permission check."""

	def helpdesk_installed(self) -> bool:
		return HELPDESK_APP in frappe.get_installed_apps()

	def roles(self, user: str) -> frozenset[str]:
		return frozenset(frappe.get_roles(user))

	def read_ticket(self, ticket: str, user: str) -> Mapping[str, object] | None:
		try:
			doc = frappe.get_doc(TICKET_DOCTYPE, ticket)
		except frappe.DoesNotExistError:
			return None
		if not frappe.has_permission(TICKET_DOCTYPE, "read", doc=doc, user=user):
			return None
		team = doc.get("agent_group")
		if team and not frappe.db.exists(
			"HD Team Member",
			{"parenttype": "HD Team", "parentfield": "users", "parent": team, "user": user},
		):
			return None
		return {field: doc.get(field) for field in TICKET_FIELDS}

	def customer_name(self, customer: str) -> str | None:
		# The customer name is part of the ticket the agent may read; no other customer field is read.
		return frappe.db.get_value(HD_CUSTOMER_DOCTYPE, customer, "customer_name")


class SupportAgentTicketService:
	"""Opens a ticket for a support agent with the permitted fields only."""

	def __init__(self, gateway: AgentTicketGateway) -> None:
		self._gateway = gateway

	def require_available(self) -> None:
		"""Raise `AgentViewUnavailableError` (HTTP 503) when Helpdesk is not installed."""
		if not self._gateway.helpdesk_installed():
			raise AgentViewUnavailableError(
				frappe._(
					"Helpdesk is not installed on this site. Support tickets are unavailable.",
					context=TRANSLATION_CONTEXT,
				)
			)

	def open_ticket(self, ticket: object, user: str) -> AgentTicketView:
		self.require_available()
		if not user or user == "Guest" or not (self._gateway.roles(user) & AGENT_ROLES):
			_deny()
		name = ticket.strip() if isinstance(ticket, str) else ""
		if not name or len(name) > MAX_TICKET_ID_LENGTH:
			_deny()
		record = self._gateway.read_ticket(name, user)
		if record is None:
			_deny()
		customer = _text(record.get("customer"))
		return AgentTicketView(
			name=str(record.get("name") or name),
			subject=_text(record.get("subject")),
			status=_text(record.get("status")),
			priority=_text(record.get("priority")),
			raised_by=_text(record.get("raised_by")),
			customer=customer,
			customer_name=(self._gateway.customer_name(customer) or customer) if customer else None,
		)


def _text(raw_value: object) -> str | None:
	return raw_value if isinstance(raw_value, str) and raw_value else None


def default_support_agent_ticket_service() -> SupportAgentTicketService:
	"""Return the production service for the active tenant site."""
	return SupportAgentTicketService(gateway=FrappeAgentTicketGateway())
