# SPDX-License-Identifier: MIT
"""Customer support on a tenant site with the optional Helpdesk app."""

from typing import Protocol

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core import __version__
from platform_core.idempotency.core import idempotent
from platform_core.identity.site_membership import active_membership, site_organization

TICKET = "HD Ticket"
SUMMARY = ("name", "subject", "status")


class TicketStore(Protocol):
	def create(self, ticket_fields: dict) -> Document: ...
	def list_tickets(self, filters: dict, start: int) -> list[dict]: ...


class Helpdesk:
	def create(self, ticket_fields: dict) -> Document:
		return frappe.get_doc({"doctype": TICKET, **ticket_fields}).insert()

	def list_tickets(self, filters: dict, start: int) -> list[dict]:
		# Keep Helpdesk's record permissions in addition to the tenant filters.
		return frappe.get_list(
			TICKET,
			filters=filters,
			fields=list(SUMMARY),
			start=start,
			page_length=50,
			order_by="creation desc, name desc",
		)


def _scope() -> dict:
	company = site_organization()
	site = frappe.local.site
	if not site or not company or not active_membership(frappe.session.user, company):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if "helpdesk" not in frappe.get_installed_apps():
		frappe.throw(_("Support is unavailable on this site."))
	return {"custom_platform_company": company, "custom_platform_site": site}


def _summary(ticket: Document) -> dict:
	if ticket.doctype != TICKET or any(
		getattr(ticket, key, None) != expected for key, expected in _scope().items()
	):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return {field: getattr(ticket, field) for field in SUMMARY}


class SupportService:
	def __init__(self, store: TicketStore):
		self.store = store

	def create(self, subject: str, description: str) -> Document:
		if not all(isinstance(text, str) and text.strip() for text in (subject, description)):
			frappe.throw(_("Enter a subject and a description."))
		return self.store.create(
			{
				**_scope(),
				"subject": subject.strip(),
				"description": description.strip(),
				"raised_by": frappe.session.user,
				"custom_platform_version": __version__,
			}
		)

	def list_tickets(self, start: int) -> list[dict]:
		if not isinstance(start, int) or start < 0:
			frappe.throw(_("Invalid page offset."))
		return self.store.list_tickets(_scope(), start)


@frappe.whitelist(methods=["POST"])
@idempotent(permission=_scope, render=_summary)
def create_ticket(subject: str, description: str) -> Document:
	if not frappe.has_permission(TICKET, "create"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return SupportService(Helpdesk()).create(subject, description)


@frappe.whitelist(methods=["GET"])
def list_tickets(start: int = 0) -> list[dict]:
	if not frappe.has_permission(TICKET, "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return SupportService(Helpdesk()).list_tickets(start)
