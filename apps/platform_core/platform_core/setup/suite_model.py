# SPDX-License-Identifier: MIT
"""CC-P399: Suite's own model calls stay off, as Raven's do (docs/decisions/0053-suite-trial.md).

At Suite commit 66a0209221d1eaee26042cdaadda8d26ff3a6f1a, `suite.sheets.api.ai_assist` reads the
key of the "Sheets AI Settings" single (`api_key`) and `suite/sheets/ai/client.py` sends the cells
straight to the model provider. That path skips the model gateway and its spending limit, so it is
closed here: `ai_assist` refuses while `enabled` is 0. No Suite file changes.
"""

from __future__ import annotations

SUITE_APP = "suite"
SHEETS_AI_SETTINGS = "Sheets AI Settings"
ENABLED_FIELD = "enabled"


def close_model_calls(app_name: str | None = None) -> None:
	"""After Suite's install and every migration: Suite Sheets sends nothing to a model provider."""
	import frappe

	if app_name not in (None, SUITE_APP) or SUITE_APP not in frappe.get_installed_apps():
		return
	if not frappe.db.exists("DocType", SHEETS_AI_SETTINGS):
		return
	if frappe.db.get_single_value(SHEETS_AI_SETTINGS, ENABLED_FIELD):
		frappe.db.set_single_value(SHEETS_AI_SETTINGS, ENABLED_FIELD, 0)


def keep_model_calls_closed(doc, method: str | None = None) -> None:
	"""`validate` on the settings: a save, such as `save_ai_settings`, cannot switch the calls on."""
	doc.enabled = 0
