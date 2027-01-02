# SPDX-License-Identifier: MIT
"""Conductor tools for the ERPNext, Helpdesk and CRM record apps (CC-P390).

These apps keep the business records. They are not specialists with their own model. The
conductor reaches their records only through Corecore's own read and write tools
(`platform_core.ai.tools.read` and `write`), so every call keeps the user's role, record and
field permissions. No tool here reads the database directly.

- A quotation is only proposed as a draft. A human approves the draft and a human submits it.
- A support reply is only proposed. It reaches the customer after an employee approves it.
- A tool is declared only on a site where its app is installed.
"""

from typing import Any

import frappe
from frappe import _
from pydantic import BaseModel, ConfigDict, Field

from platform_core.ai.errors import CONTEXT, ToolDenied

PATH = "platform_core.ai.record_app_tools."
TICKET = "HD Ticket"
QUOTATION = "Quotation"
# The DocTypes each app's read tool may open. Corecore's read tool checks the permission itself.
READABLE = {
	"erpnext": ("Customer", "Item", QUOTATION, "Sales Order", "Sales Invoice"),
	"helpdesk": (TICKET, "HD Customer"),
	"crm": ("CRM Lead", "CRM Deal", "CRM Organization"),
}


class RecordArguments(BaseModel):
	"""Arguments of the read tool of a record app."""

	model_config = ConfigDict(strict=True, extra="forbid")

	doctype: str = Field(min_length=1, max_length=140, description="DocType of the record app to read.")
	name: str | None = Field(default=None, max_length=140, description="Read this record. Empty lists records.")
	filters: dict[str, Any] | None = Field(default=None, description="Filters of the list. Ignored with a name.")
	limit: int = Field(default=20, ge=1, le=100, description="Largest number of listed records.")


class QuotationArguments(BaseModel):
	"""Arguments of the draft quotation tool."""

	model_config = ConfigDict(strict=True, extra="forbid")

	customer: str = Field(min_length=1, max_length=140, description="Customer the quotation is for.")
	items: list[dict[str, Any]] = Field(
		min_length=1, max_length=50, description="Quotation rows, each with item_code and qty."
	)


class SupportReplyArguments(BaseModel):
	"""Arguments of the support reply tool."""

	model_config = ConfigDict(strict=True, extra="forbid")

	ticket: str = Field(min_length=1, max_length=140, description="Helpdesk ticket to answer.")
	message: str = Field(min_length=1, max_length=5000, description="Reply text for the customer.")


def _read(app: str, doctype: str, name: str | None, filters: dict | None, limit: int) -> dict:
	if doctype not in READABLE[app]:
		raise ToolDenied(
			"invalid_arguments", _("This tool does not read DocType {0}.", context=CONTEXT).format(doctype)
		)
	from platform_core.ai.tools import read

	if name:
		return read.get_document(doctype, name)
	return read.list_documents(doctype, filters=filters, limit=limit)


def read_erpnext(doctype: str, name: str | None = None, filters: dict | None = None, limit: int = 20) -> dict:
	"""Read ERPNext records through Corecore's read tool."""
	return _read("erpnext", doctype, name, filters, limit)


def read_helpdesk(doctype: str, name: str | None = None, filters: dict | None = None, limit: int = 20) -> dict:
	"""Read Helpdesk records through Corecore's read tool."""
	return _read("helpdesk", doctype, name, filters, limit)


def read_crm(doctype: str, name: str | None = None, filters: dict | None = None, limit: int = 20) -> dict:
	"""Read CRM records through Corecore's read tool."""
	return _read("crm", doctype, name, filters, limit)


def _quotation(customer: str, items: list[dict[str, Any]]) -> dict[str, Any]:
	return {"quotation_to": "Customer", "party_name": customer, "items": [dict(row) for row in items]}


def preview_quotation(customer: str, items: list[dict[str, Any]]) -> dict:
	"""Preview a draft quotation with Corecore's create preview. Nothing is written."""
	from platform_core.ai.tools import write

	spec = write.preview_create(QUOTATION, _quotation(customer, items))
	spec["summary"] = _(
		"Create a draft quotation for customer {0}. It stays a draft until a person submits it.",
		context=CONTEXT,
	).format(customer)
	return spec


def draft_quotation(customer: str, items: list[dict[str, Any]]) -> dict:
	"""Run after human approval. Inserts the draft only; it never submits the quotation."""
	from platform_core.ai.tools import write

	return write.write_create(write.prepare_create(QUOTATION, _quotation(customer, items)))


def preview_support_reply(ticket: str, message: str) -> dict:
	"""Preview a reply. The ticket is read through Corecore's read tool. Nothing is sent."""
	from platform_core.ai.tools import read

	read.get_document(TICKET, ticket)
	frappe.has_permission(TICKET, "write", doc=ticket, throw=True)
	return {
		"action": "app_tool",
		"summary": _(
			"Send this reply to the customer of ticket {0} after your approval.", context=CONTEXT
		).format(ticket),
		"changes": [{"fieldname": "reply", "label": "Reply", "new": message}],
	}


def send_support_reply(ticket: str, message: str) -> dict:
	"""Run after the employee's approval. Helpdesk's own agent reply sends the message."""
	doc = frappe.get_doc(TICKET, ticket)
	doc.check_permission("write")
	doc.reply_via_agent(message)
	return {"name": ticket}


def declare() -> list[dict[str, Any]]:
	"""Record app tools of the conductor, declared only for the installed apps."""
	installed = set(frappe.get_installed_apps() or ())
	read_output = {"type": "object"}
	declarations = [
		{
			"name": "erpnext_records",
			"description": "Read ERPNext customers, items, quotations, sales orders and invoices the user may read.",
			"non_goals": ["Does not change or submit records.", "Does not read the database directly."],
			"arguments": PATH + "RecordArguments",
			"output_schema": read_output,
			"kind": "read",
			"handler": PATH + "read_erpnext",
			"connection_type": "in_process",
			"identity_propagation": "session_user",
			"max_risk_level": "R0",
			"license": "MIT",
			"version": "1.0.0",
			"data_destination": "site",
			"timeout_seconds": 30,
			"max_cost": "0",
		},
		{
			"name": "erpnext_draft_quotation",
			"description": "Propose a draft quotation for a customer. A person approves and submits it.",
			"non_goals": ["Does not submit the quotation.", "Does not send it to the customer."],
			"arguments": PATH + "QuotationArguments",
			"kind": "write",
			"preview": PATH + "preview_quotation",
			"handler": PATH + "draft_quotation",
			"connection_type": "in_process",
			"identity_propagation": "session_user",
			"max_risk_level": "R1",
			"license": "MIT",
			"version": "1.0.0",
			"data_destination": "site",
			"timeout_seconds": 30,
			"max_cost": "0",
		},
		{
			"name": "helpdesk_records",
			"description": "Read Helpdesk tickets and customers the user may read.",
			"non_goals": ["Does not reply to customers.", "Does not read the database directly."],
			"arguments": PATH + "RecordArguments",
			"output_schema": read_output,
			"kind": "read",
			"handler": PATH + "read_helpdesk",
			"connection_type": "in_process",
			"identity_propagation": "session_user",
			"max_risk_level": "R0",
			"license": "MIT",
			"version": "1.0.0",
			"data_destination": "site",
			"timeout_seconds": 30,
			"max_cost": "0",
		},
		{
			"name": "helpdesk_draft_reply",
			"description": "Propose a reply to a Helpdesk ticket. It is sent only after an employee approves it.",
			"non_goals": ["Does not send a reply without approval."],
			"arguments": PATH + "SupportReplyArguments",
			"kind": "write",
			"preview": PATH + "preview_support_reply",
			"handler": PATH + "send_support_reply",
			"connection_type": "in_process",
			"identity_propagation": "session_user",
			"max_risk_level": "R1",
			"license": "MIT",
			"version": "1.0.0",
			"data_destination": "site",
			"timeout_seconds": 30,
			"max_cost": "0",
		},
		{
			"name": "crm_records",
			"description": "Read CRM leads, deals and organizations the user may read.",
			"non_goals": ["Does not change records.", "Does not read the database directly."],
			"arguments": PATH + "RecordArguments",
			"output_schema": read_output,
			"kind": "read",
			"handler": PATH + "read_crm",
			"connection_type": "in_process",
			"identity_propagation": "session_user",
			"max_risk_level": "R0",
			"license": "MIT",
			"version": "1.0.0",
			"data_destination": "site",
			"timeout_seconds": 30,
			"max_cost": "0",
		},
	]
	for declaration in list(declarations):
		if declaration["name"].split("_")[0] not in installed:
			declarations.remove(declaration)
	return declarations
