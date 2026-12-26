# SPDX-License-Identifier: MIT
"""Install tenant metadata only on sites that have Helpdesk."""


def ensure_fields(app_name: str | None = None) -> None:
	import frappe
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	if app_name and app_name != "helpdesk":
		return
	if not frappe.db.exists("DocType", "HD Ticket"):
		return
	create_custom_fields(
		{
			"HD Ticket": [
				{
					"fieldname": "custom_platform_" + key,
					"label": label,
					"fieldtype": "Data",
					"read_only": 1,
					"hidden": 1,
					"no_copy": 1,
				}
				for key, label in (
					("company", "Platform Company"),
					("site", "Platform Site"),
					("version", "Platform Version"),
				)
			]
		}
	)
