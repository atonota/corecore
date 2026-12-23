# SPDX-License-Identifier: MIT
"""G-51: the site makes PDFs with the Chrome engine.

- Print Settings.pdf_generator is "chrome". A Print Format may still pick wkhtmltopdf until the
  ERPNext standard formats pass their acceptance check, so Print Formats are not changed here.
- site_config.chromium_max_concurrent is 2: at most two PDFs render at once.
- chromium_path is never written. The image holds headless_shell where Frappe looks for it.

platform_core.net.pdf_guard keeps the renderer away from outside addresses and local files.
"""

import frappe

PDF_GENERATOR = "chrome"
CHROMIUM_MAX_CONCURRENT = 2


def apply() -> None:
	"""Runs after every migrate. Writes only the values that differ."""
	if frappe.db.get_single_value("Print Settings", "pdf_generator") != PDF_GENERATOR:
		frappe.db.set_single_value("Print Settings", "pdf_generator", PDF_GENERATOR)

	if frappe.get_site_config().get("chromium_max_concurrent") != CHROMIUM_MAX_CONCURRENT:
		from frappe.installer import update_site_config

		update_site_config("chromium_max_concurrent", CHROMIUM_MAX_CONCURRENT)
