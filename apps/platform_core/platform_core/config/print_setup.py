# SPDX-License-Identifier: MIT
"""G-51: the site makes PDF files with the headless browser that the image ships."""

import frappe

# The image puts the browser where Frappe looks for it, so `chromium_path` is not written.
PRINT_SETTINGS = {"pdf_generator": "chrome"}


def apply() -> None:
	"""Write the setting after install and after migrations. A site that has it is left alone."""
	settings = frappe.get_single("Print Settings")
	changes = {field: wanted for field, wanted in PRINT_SETTINGS.items() if settings.get(field) != wanted}
	if changes:
		# A full save can rewrite the print property setters of other apps.
		frappe.db.set_single_value("Print Settings", changes)
