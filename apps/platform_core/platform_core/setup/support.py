# SPDX-License-Identifier: MIT
"""Install custom Helpdesk ticket fields with descriptions on sites that have `HD Ticket`."""

from __future__ import annotations

SUPPORT_TICKET_DOCTYPE = "HD Ticket"

SUPPORT_TICKET_CUSTOM_FIELDS: tuple[dict[str, object], ...] = (
	{
		"fieldname": "custom_platform_company",
		"label": "Platform Company",
		"fieldtype": "Data",
		"length": 140,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"Company organization identifier of the tenant site where the customer opened "
			"this support ticket."
		),
	},
	{
		"fieldname": "custom_platform_site",
		"label": "Platform Site",
		"fieldtype": "Data",
		"length": 140,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"Normalized host name of the tenant site where the customer opened this support ticket."
		),
	},
	{
		"fieldname": "custom_platform_version",
		"label": "Platform Version",
		"fieldtype": "Data",
		"length": 32,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"Version of the platform_core app on the tenant site when the customer opened this support ticket."
		),
	},
	{
		"fieldname": "custom_plt_customer_language",
		"label": "Customer Language",
		"fieldtype": "Data",
		"length": 32,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"BCP 47 language tag read from the customer's user settings when the support ticket was created."
		),
	},
	{
		"fieldname": "custom_plt_customer_time_zone",
		"label": "Customer Time Zone",
		"fieldtype": "Data",
		"length": 64,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"IANA time zone identifier read from the customer's user settings when the "
			"support ticket was created."
		),
	},
	{
		"fieldname": "custom_plt_support_queue",
		"label": "Support Queue",
		"fieldtype": "Data",
		"length": 64,
		"read_only": 1,
		"no_copy": 1,
		"print_hide": 1,
		"translatable": 0,
		"description": (
			"Follow-the-sun support queue selected from the customer's language and the "
			"queue working-hours configuration file."
		),
	},
)


HELPDESK_SETTINGS_DOCTYPE = "HD Settings"
# CC-P707: Helpdesk v16.4.0 `hd_ticket.has_permission` and `permission_query` read these flags.
# An agent then opens only the tickets of the teams they belong to, or the tickets assigned to them.
TEAM_RESTRICTION_SETTINGS = {
	"restrict_tickets_by_agent_group": 1,
	"do_not_restrict_tickets_without_an_agent_group": 0,
}


def ensure_team_restriction() -> None:
	"""Turn on Helpdesk's own team restriction of tickets when `HD Settings` exists."""
	import frappe

	if not frappe.db.exists("DocType", HELPDESK_SETTINGS_DOCTYPE):
		return
	for fieldname, required in TEAM_RESTRICTION_SETTINGS.items():
		if int(frappe.db.get_single_value(HELPDESK_SETTINGS_DOCTYPE, fieldname) or 0) != required:
			frappe.db.set_single_value(HELPDESK_SETTINGS_DOCTYPE, fieldname, required)


def ensure_fields(app_name: str | None = None) -> None:
	"""Create missing custom metadata fields on `HD Ticket` when Helpdesk is present."""
	import frappe
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	if app_name is None:
		from platform_core.identity import support_automation

		support_automation.ensure_fields()
	if app_name is not None and app_name != "helpdesk":
		return
	if not frappe.db.exists("DocType", SUPPORT_TICKET_DOCTYPE):
		return
	for field_definition in SUPPORT_TICKET_CUSTOM_FIELDS:
		create_custom_field(SUPPORT_TICKET_DOCTYPE, dict(field_definition))
	ensure_team_restriction()
