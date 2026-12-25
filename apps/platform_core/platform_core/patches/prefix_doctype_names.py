# SPDX-License-Identifier: MIT
"""Give three old DocTypes the PLT prefix and keep their records (AJA-1315).

The patch runs before the model sync. `rename_doc` renames the table, so the rows stay.
A site that already has the new name is skipped. A site with both names stops the migration:
the old table still holds rows, and an operator must decide which rows stay.
"""

import frappe
from frappe import _

RENAMES = {
	"Platform Identity Deletion": "PLT Identity Deletion",
	"Reseller Customer Link": "PLT Reseller Customer Link",
	"Reseller Customer Request": "PLT Reseller Customer Request",
}


def execute():
	for old_name, new_name in RENAMES.items():
		if not frappe.db.exists("DocType", old_name):
			continue
		if frappe.db.exists("DocType", new_name):
			frappe.throw(
				_(
					"DocType {0} and DocType {1} both exist. Move the rows by hand, then run the migration again."
				).format(old_name, new_name),
				frappe.ValidationError,
			)
		frappe.rename_doc("DocType", old_name, new_name, force=True, show_alert=False)
