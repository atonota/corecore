# SPDX-License-Identifier: MIT
"""CC-P348: give old ended memberships an end time on upgraded sites.

Records that ended before the `ended_on` field existed take their last change time. The retention
period of `platform_core.identity.membership_retention` then counts from that time.
"""

import frappe


def execute():
	table = frappe.qb.DocType("PLT Organization Membership")
	(
		frappe.qb.update(table)
		.set(table.ended_on, table.modified)
		.where(table.status == "ended")
		.where(table.ended_on.isnull())
		.run()
	)
