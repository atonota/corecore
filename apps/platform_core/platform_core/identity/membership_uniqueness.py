# SPDX-License-Identifier: MIT
"""Keep one active membership per organisation and user on each MariaDB site."""

import frappe


def duplicate_memberships():
	return frappe.db.sql(
		"""SELECT organization, user, COUNT(*) AS active_count
		FROM `tabPLT Organization Membership`
		WHERE status = 'active'
		GROUP BY organization, user
		HAVING COUNT(*) > 1
		ORDER BY organization, user""",
		as_dict=True,
	)


def ensure():
	if frappe.db.has_index("tabPLT Organization Membership", "unique_active_membership"):
		return
	if duplicate_memberships():
		raise frappe.ValidationError(
			"Duplicate active memberships exist. Run bench --site <site> report-duplicate-memberships "
			"and resolve the duplicates before migrating."
		)
	# MariaDB permits multiple NULLs in a unique key. Add both parts in one ALTER so a
	# concurrent duplicate cannot leave a partially installed constraint.
	frappe.db.sql_ddl(
		"""ALTER TABLE `tabPLT Organization Membership`
		ADD COLUMN active_slot TINYINT GENERATED ALWAYS AS
			(CASE WHEN status = 'active' THEN 1 ELSE NULL END) VIRTUAL,
		ADD UNIQUE INDEX unique_active_membership (organization, user, active_slot)"""
	)
