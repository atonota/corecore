# SPDX-License-Identifier: MIT
"""Turn the remaining uuid link columns of the gateway records into text.

Frappe picks the type of a link column from the naming rule that the target has at that moment. A
record type that syncs before its target therefore keeps the uuid type. This patch runs after all
of them are synced. MariaDB 10.6 cannot restore a table with a uuid column.
"""

import frappe

DOCTYPES = (
	"PLT AI Account",
	"PLT AI API",
	"PLT AI File Job",
	"PLT AI Model",
	"PLT AI Route Target",
	"PLT AI Translation Job",
	"PLT AI Usage Log",
)


def execute():
	for doctype in DOCTYPES:
		frappe.db.updatedb(doctype)
