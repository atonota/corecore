# SPDX-License-Identifier: MIT
"""CC-P429: HTTP report of the critical translation rows that wait for human review.

The endpoint matches `python -m platform_core.translation_review report`. It only reads files.
Approving and publishing stay repository commands: a reviewed pull request carries the approval
file and the published catalog, so a site never writes into the code of an app.
"""

from pathlib import Path

import frappe

from platform_core import translation_drafts, translation_review


def draft_apps():
	"""The installed app folders that carry translation drafts."""
	folders = []
	for app in frappe.get_installed_apps():
		folder = Path(frappe.get_app_path(app))
		if (folder / translation_drafts.DRAFT_FOLDER).is_dir():
			folders.append(folder)
	return folders


# The report reads no document and returns only counts. frappe.only_for admits a System Manager.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def critical_review_report() -> dict:
	"""Count the critical draft rows that wait for review, per language. System Manager only."""
	frappe.only_for("System Manager")
	return translation_review.review_report(draft_apps())
