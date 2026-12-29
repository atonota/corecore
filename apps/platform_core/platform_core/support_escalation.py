# SPDX-License-Identifier: MIT
"""CC-P386: escalate a Helpdesk ticket whose SLA time has run out.

Helpdesk v16.4.0 owns the SLA: `HD Service Level Agreement` writes `response_by` and
`resolution_by` on each `HD Ticket`. Helpdesk has no escalation step. Its own hourly job
(`update_sla_status_in_ticket`) only writes `agreement_status` with `frappe.db.set_value`, so no
document event runs and nothing can follow it without a new scheduled job, which this repository
does not add. The check therefore runs on two entries:

- `on_ticket_update`: the `HD Ticket` `on_update` document event, after Helpdesk recalculates the SLA.
- `platform_core.api.support.escalate_overdue_tickets`: a manually started HTTP command.

A ticket is escalated once: it is assigned to the escalation contact of its SLA and one
notification goes to that contact. An `Info` comment on the ticket marks the escalation, so a
second run sends nothing. Each ticket is written inside its own database savepoint. When a write fails,
the rows of that ticket are undone, so the next run tries it again. Escalation contacts live in the site configuration under
`support_sla_escalation_contacts`, keyed by SLA name with an optional `default` entry.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import frappe

TICKET_DOCTYPE = "HD Ticket"
TRANSLATION_CONTEXT = "platform_core.support"
CONTACTS_CONFIG_KEY = "support_sla_escalation_contacts"
DEFAULT_CONTACT_KEY = "default"
ESCALATION_MARKER = "SLA escalation"
ESCALATION_ROLES = frozenset({"System Manager", "Agent Manager"})
RESPONSE_BREACH = "response"
RESOLUTION_BREACH = "resolution"
OPEN_STATUS_CATEGORY = "Open"
MAX_CONTACT_LENGTH = 140
SAVE_POINT = "support_sla_escalation"


class TicketEscalationError(Exception):
	"""One ticket could not be escalated and its rows were undone. Other tickets are not affected."""


@dataclass(frozen=True)
class SlaTicketRecord:
	"""SLA fields of one Helpdesk ticket, as Helpdesk wrote them (naive system time)."""

	name: str
	sla: str | None
	status_category: str | None
	response_by: datetime | None
	first_responded_on: datetime | None
	resolution_by: datetime | None
	resolution_date: datetime | None
	on_hold_since: datetime | None


class EscalationClock(Protocol):
	"""Clock in the site's system time zone, the zone Helpdesk uses for SLA deadlines."""

	def now(self) -> datetime:
		"""Return the current naive system time."""


class EscalationContactSource(Protocol):
	"""Source of the person a ticket is escalated to."""

	def contact_for(self, sla: str) -> str | None:
		"""Return the escalation user for `sla`, or `None` when nobody is configured."""


class SupportEscalationGateway(Protocol):
	"""Helpdesk collaborator injected into `SupportEscalationService`."""

	def list_open_sla_tickets(self) -> tuple[SlaTicketRecord, ...]:
		"""Return open tickets that carry a Helpdesk SLA."""

	def escalate_once(self, *, ticket: str, contact: str, breach: str) -> bool:
		"""Assign `ticket` to `contact` and notify once. Return `False` if it was escalated before.

		Raise `TicketEscalationError` when a write failed and the rows of this ticket were undone.
		"""


def _as_datetime(raw_moment: object) -> datetime | None:
	if raw_moment in (None, ""):
		return None
	if isinstance(raw_moment, datetime):
		return raw_moment.replace(tzinfo=None)
	return datetime.fromisoformat(str(raw_moment)).replace(tzinfo=None)


def record_from_ticket(ticket: object) -> SlaTicketRecord:
	"""Build a `SlaTicketRecord` from an `HD Ticket` document or row."""
	return SlaTicketRecord(
		name=str(getattr(ticket, "name", "") or ""),
		sla=getattr(ticket, "sla", None) or None,
		status_category=getattr(ticket, "status_category", None) or None,
		response_by=_as_datetime(getattr(ticket, "response_by", None)),
		first_responded_on=_as_datetime(getattr(ticket, "first_responded_on", None)),
		resolution_by=_as_datetime(getattr(ticket, "resolution_by", None)),
		resolution_date=_as_datetime(getattr(ticket, "resolution_date", None)),
		on_hold_since=_as_datetime(getattr(ticket, "on_hold_since", None)),
	)


class SystemEscalationClock:
	"""Production clock: Frappe's naive system time, as Helpdesk SLA code uses."""

	def now(self) -> datetime:
		"""Return `frappe.utils.now_datetime()` without a time zone."""
		frappe_utils = importlib.import_module("frappe.utils")
		return _as_datetime(frappe_utils.now_datetime())


class SiteConfigEscalationContacts:
	"""Reads escalation contacts from the site configuration key `support_sla_escalation_contacts`."""

	def __init__(self, conf: Mapping[str, object] | None = None) -> None:
		self._conf = conf

	def contact_for(self, sla: str) -> str | None:
		"""Return the contact of `sla`, else the `default` contact, else `None`."""
		conf = frappe.conf if self._conf is None else self._conf
		contacts = (conf or {}).get(CONTACTS_CONFIG_KEY)
		if not isinstance(contacts, Mapping):
			return None
		for key in (sla, DEFAULT_CONTACT_KEY):
			contact = contacts.get(key)
			if isinstance(contact, str) and contact.strip() and len(contact.strip()) <= MAX_CONTACT_LENGTH:
				return contact.strip()
		return None


class FrappeSupportEscalationGateway:
	"""Production gateway: Helpdesk `HD Ticket`, Frappe `ToDo`, `Comment` and `Notification Log`."""

	TICKET_FIELDS = (
		"name",
		"sla",
		"status_category",
		"response_by",
		"first_responded_on",
		"resolution_by",
		"resolution_date",
		"on_hold_since",
	)

	def list_open_sla_tickets(self) -> tuple[SlaTicketRecord, ...]:
		"""Return open tickets with an SLA, with the same filter as Helpdesk's own SLA job."""
		# list-limit: every open SLA ticket must be checked; Helpdesk's own SLA job reads the same set.
		rows = frappe.get_all(
			TICKET_DOCTYPE,
			filters={"status_category": OPEN_STATUS_CATEGORY, "sla": ["is", "set"]},
			fields=list(self.TICKET_FIELDS),
		)
		return tuple(record_from_ticket(frappe._dict(row)) for row in rows)

	@staticmethod
	def _marker_filters(ticket: str) -> dict[str, object]:
		return {
			"reference_doctype": TICKET_DOCTYPE,
			"reference_name": ticket,
			"comment_type": "Info",
			"content": ["like", f"{ESCALATION_MARKER}:%"],
		}

	def escalate_once(self, *, ticket: str, contact: str, breach: str) -> bool:
		"""Lock the ticket, then assign and notify only if no escalation marker exists."""
		frappe.db.savepoint(SAVE_POINT)
		try:
			escalated = self._write_escalation(ticket=ticket, contact=contact, breach=breach)
		except Exception as error:
			# After a deadlock the savepoint is gone and this call raises. The run then stops, because
			# the rows of the earlier tickets are lost too and must not be reported as written.
			frappe.db.rollback(save_point=SAVE_POINT)
			raise TicketEscalationError(ticket) from error
		frappe.db.release_savepoint(SAVE_POINT)
		return escalated

	def _write_escalation(self, *, ticket: str, contact: str, breach: str) -> bool:
		frappe.db.get_value(TICKET_DOCTYPE, ticket, "name", for_update=True)
		if frappe.db.exists("Comment", self._marker_filters(ticket)):
			return False
		# The marker comes first and the notification last. A queued notification cannot be undone.
		frappe.get_doc(TICKET_DOCTYPE, ticket).add_comment("Info", f"{ESCALATION_MARKER}: {breach} -> {contact}")
		message = frappe._(
			"The {0} time of the service level agreement has run out for ticket {1}. The ticket is escalated to you.",
			context=TRANSLATION_CONTEXT,
		).format(frappe._(breach, context=TRANSLATION_CONTEXT), ticket)
		open_assignment = frappe.get_all(
			"ToDo",
			filters={
				"reference_type": TICKET_DOCTYPE,
				"reference_name": ticket,
				"status": "Open",
				"allocated_to": contact,
			},
			limit=1,
		)
		if open_assignment:
			# Frappe sends no assignment notification for an existing assignment, so send one here.
			notification_log = importlib.import_module(
				"frappe.desk.doctype.notification_log.notification_log"
			)
			notification_log.enqueue_create_notification(
				contact,
				{
					"type": "Alert",
					"document_type": TICKET_DOCTYPE,
					"document_name": ticket,
					"subject": message,
					"from_user": "Administrator",
				},
			)
		else:
			# Frappe's assignment, as Helpdesk `HD Ticket.assign_agent` uses it, checks that the caller
			# can read the ticket, writes the ToDo and sends one "Assignment" notification to the contact.
			assign_to = importlib.import_module("frappe.desk.form.assign_to")
			assign_to.add(
				{
					"assign_to": [contact],
					"doctype": TICKET_DOCTYPE,
					"name": ticket,
					"description": message,
					"assigned_by": "Administrator",
				}
			)
		return True


class SupportEscalationService:
	"""Finds tickets past their Helpdesk SLA deadline and escalates each one once."""

	def __init__(
		self,
		*,
		gateway: SupportEscalationGateway,
		contacts: EscalationContactSource,
		clock: EscalationClock,
	) -> None:
		self._gateway = gateway
		self._contacts = contacts
		self._clock = clock

	@staticmethod
	def breach_of(ticket: SlaTicketRecord, now: datetime) -> str | None:
		"""Return the missed SLA target of an open, running ticket, or `None`."""
		if not ticket.sla or ticket.status_category != OPEN_STATUS_CATEGORY or ticket.on_hold_since:
			return None
		if ticket.first_responded_on is None and ticket.response_by and ticket.response_by < now:
			return RESPONSE_BREACH
		if ticket.resolution_date is None and ticket.resolution_by and ticket.resolution_by < now:
			return RESOLUTION_BREACH
		return None

	def check_ticket(self, ticket: SlaTicketRecord) -> str:
		"""Escalate one ticket if needed. Return `escalated`, `already_escalated`, `no_contact` or `on_time`."""
		breach = self.breach_of(ticket, self._clock.now())
		if breach is None:
			return "on_time"
		contact = self._contacts.contact_for(ticket.sla or "")
		if contact is None:
			return "no_contact"
		if self._gateway.escalate_once(ticket=ticket.name, contact=contact, breach=breach):
			return "escalated"
		return "already_escalated"

	def run(self) -> dict[str, object]:
		"""Check every open SLA ticket once and return the ticket names by outcome.

		A ticket that fails is logged and listed in `failed`. The other tickets are still checked.
		"""
		outcomes: dict[str, list[str]] = {
			"escalated": [],
			"already_escalated": [],
			"no_contact": [],
			"failed": [],
		}
		tickets = self._gateway.list_open_sla_tickets()
		for ticket in tickets:
			try:
				outcome = self.check_ticket(ticket)
			except TicketEscalationError:
				log_failed_escalation(ticket.name)
				outcome = "failed"
			if outcome in outcomes:
				outcomes[outcome].append(ticket.name)
		return {"checked": len(tickets), **outcomes}


def log_failed_escalation(ticket: str) -> None:
	"""Write the current error to the site's Error Log, linked to `ticket`."""
	frappe.log_error(
		title=frappe._("Support SLA escalation failed", context=TRANSLATION_CONTEXT),
		reference_doctype=TICKET_DOCTYPE,
		reference_name=ticket,
	)


def default_support_escalation_service() -> SupportEscalationService:
	"""Return the production `SupportEscalationService` of the active site."""
	return SupportEscalationService(
		gateway=FrappeSupportEscalationGateway(),
		contacts=SiteConfigEscalationContacts(),
		clock=SystemEscalationClock(),
	)


def require_escalation_role(user: str) -> None:
	"""Allow only a System Manager or a Helpdesk Agent Manager to start the check."""
	if not ESCALATION_ROLES.intersection(frappe.get_roles(user)):
		frappe.throw(frappe._("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)


def on_ticket_update(doc, method: str | None = None) -> None:
	"""`HD Ticket` `on_update` event: escalate the saved ticket once if its SLA time ran out."""
	del method
	try:
		default_support_escalation_service().check_ticket(record_from_ticket(doc))
	except Exception:
		# A failed escalation must not block the ticket save. The manual command can run it again.
		log_failed_escalation(str(getattr(doc, "name", "") or ""))
