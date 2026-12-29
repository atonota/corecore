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
second run sends nothing. Escalation contacts live in the site configuration under
`support_sla_escalation_contacts`, keyed by SLA name with an optional `default` entry.

When a write fails, the rows of that ticket are undone and the next run tries it again. The manual run
commits each ticket on its own, so one failed ticket cannot take the others with it. The document event
runs inside the save of the ticket, so it uses a savepoint and never commits.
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


class TransactionLostError(Exception):
	"""The database dropped the whole transaction, for example after a deadlock.

	Every uncommitted row of the caller is gone too, so the caller must not report a success.
	"""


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

	def list_open_sla_tickets(self) -> tuple[Mapping[str, object], ...]:
		"""Return the raw fields of the open tickets that carry a Helpdesk SLA."""

	def lock_ticket(self, ticket: str) -> Mapping[str, object] | None:
		"""Lock one ticket and return its current fields, or `None` when it was deleted."""

	def keep_ticket(self) -> None:
		"""Commit the rows of the current ticket. Its notification is queued only now."""

	def undo_ticket(self) -> None:
		"""Drop every uncommitted row, queued notification and message of the current ticket."""

	def escalate_once(self, *, ticket: str, contact: str, breach: str) -> bool:
		"""Assign `ticket` to `contact` and notify once. Return `False` if it was escalated before.

		When a write fails, undo the rows of this ticket and raise the error. Raise
		`TransactionLostError` when the caller's other rows are lost too.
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

	def list_open_sla_tickets(self) -> tuple[Mapping[str, object], ...]:
		"""Return open tickets with an SLA, with the same filter as Helpdesk's own SLA job."""
		# list-limit: every open SLA ticket must be checked; Helpdesk's own SLA job reads the same set.
		rows = frappe.get_all(
			TICKET_DOCTYPE,
			filters={"status_category": OPEN_STATUS_CATEGORY, "sla": ["is", "set"]},
			fields=list(self.TICKET_FIELDS),
		)
		return tuple(rows)

	def lock_ticket(self, ticket: str) -> Mapping[str, object] | None:
		"""Lock one ticket and return its current fields. Do not wait for a ticket that is being saved now."""
		try:
			return frappe.db.get_value(
				TICKET_DOCTYPE, ticket, list(self.TICKET_FIELDS), as_dict=True, for_update=True, wait=False
			)
		except frappe.QueryDeadlockError as error:
			# The ticket changed after this transaction started, so the transaction is gone.
			raise TransactionLostError(ticket) from error

	def keep_ticket(self) -> None:
		frappe.db.commit()

	def undo_ticket(self) -> None:
		frappe.db.rollback()
		frappe.clear_messages()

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
		queued_callbacks = len(frappe.db.after_commit)
		try:
			escalated = self._write_escalation(ticket=ticket, contact=contact, breach=breach)
		except frappe.QueryDeadlockError as error:
			# MariaDB already dropped the transaction and the savepoint with it.
			raise TransactionLostError(ticket) from error
		except Exception:
			# A rollback to a savepoint keeps the queued notification, so take it out by hand.
			frappe.db.after_commit.truncate(queued_callbacks)
			try:
				frappe.db.rollback(save_point=SAVE_POINT)
			except Exception as error:
				raise TransactionLostError(ticket) from error
			raise
		frappe.db.release_savepoint(SAVE_POINT)
		return escalated

	def _write_escalation(self, *, ticket: str, contact: str, breach: str) -> bool:
		# Do not wait for a ticket that someone is saving now. It fails here and the next run takes it.
		frappe.db.get_value(TICKET_DOCTYPE, ticket, "name", for_update=True, wait=False)
		if frappe.db.exists("Comment", self._marker_filters(ticket)):
			return False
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
		This method commits after each ticket, so call it only from a request of its own.
		"""
		outcomes: dict[str, list[str]] = {
			"escalated": [],
			"already_escalated": [],
			"no_contact": [],
			"failed": [],
		}
		tickets = self._gateway.list_open_sla_tickets()
		for ticket in tickets:
			outcome = self._run_ticket(ticket)
			if outcome in outcomes:
				outcomes[outcome].append(str(ticket["name"]))
		return {"checked": len(tickets), **outcomes}

	def _run_ticket(self, ticket: Mapping[str, object]) -> str:
		"""Check one ticket in its own transaction. Try once more when the database dropped it."""
		for last_attempt in (False, True):
			try:
				listed = record_from_ticket(frappe._dict(ticket))
				if self.breach_of(listed, self._clock.now()) is None:
					return "on_time"
				# The list is from the start of the run. The team can have answered the ticket since then.
				current = self._gateway.lock_ticket(listed.name)
				outcome = "on_time" if current is None else self.check_ticket(record_from_ticket(frappe._dict(current)))
				self._gateway.keep_ticket()
				return outcome
			except Exception as error:
				self._gateway.undo_ticket()
				if isinstance(error, TransactionLostError) and not last_attempt:
					continue
				log_failed_escalation(str(ticket["name"]))
				self._gateway.keep_ticket()
				break
		return "failed"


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
	except TransactionLostError:
		# The save of the ticket is lost too. The person who saved it must see the error.
		raise
	except Exception:
		# A failed escalation must not block the ticket save. The manual command can run it again.
		log_failed_escalation(str(getattr(doc, "name", "") or ""))
