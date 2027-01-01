# SPDX-License-Identifier: MIT
"""Parallel sign-ins of one user (frappe/frappe#46566)."""

import frappe


def take_sign_in_turn(user: str) -> None:
	"""Let parallel sign-ins of one user take turns, up to the next commit.

	Frappe writes the sign-in time to the user row. When another sign-in of the same user changed that
	row after this transaction read it, MariaDB 11.8 rolls the whole transaction back (error 1020) and
	the request ends with a 500 (frappe/frappe#46566). A new transaction whose first read takes the row
	lock always sees the latest row.
	"""
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	frappe.db.get_value("User", user, "name", for_update=True)
