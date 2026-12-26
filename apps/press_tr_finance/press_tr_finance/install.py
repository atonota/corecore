# SPDX-License-Identifier: MIT
"""Install the Customer field that ties an ERPNext customer to one Press team."""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

CUSTOM_FIELDS = {
	"Customer": [
		{
			"fieldname": "custom_ptf_press_team",
			"label": "Press Team",
			"fieldtype": "Data",
			"insert_after": "customer_name",
			"unique": 1,
			"read_only": 1,
			"no_copy": 1,
			"description": "Press team name. The Press finance receiver fills it.",
		}
	]
}


def after_install():
	create_custom_fields(CUSTOM_FIELDS, update=True)


def after_migrate():
	create_custom_fields(CUSTOM_FIELDS, update=True)
