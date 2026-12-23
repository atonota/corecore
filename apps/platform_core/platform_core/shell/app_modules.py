"""Build the application manifest from the current site's installed apps."""

import unicodedata

import frappe


def normalize_entry_id(entry_id: str) -> str:
	"""Return the single comparable form of an id: trimmed, NFKC and lower case.

	The dotted capital I (U+0130) becomes a plain "i" first, so " Etiket " and "etiket" share one form.
	"""
	text = unicodedata.normalize("NFKC", entry_id).strip()
	return text.replace("\u0130", "i").lower()


def _public_entries(app: str, hook: str) -> list[dict[str, str]]:
	"""Return valid declarations. A later id that conflicts with an earlier one is rejected."""
	entries = []
	seen: set[str] = set()
	for declaration in frappe.get_hooks(hook, app_name=app):
		if not isinstance(declaration, dict):
			continue
		entry_id = declaration.get("id")
		title = declaration.get("title")
		if not (isinstance(entry_id, str) and isinstance(title, str) and title):
			continue
		entry_id = normalize_entry_id(entry_id)
		if not entry_id or entry_id in seen:
			continue
		seen.add(entry_id)
		entries.append({"id": entry_id, "title": title})
	return entries


def read_manifest(tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
	"""Return static screen and help metadata plus role-filtered AI tool references."""
	installed = set(frappe.get_installed_apps(_ensure_on_bench=True))

	return {
		"version": 1,
		"apps": [
			{
				"name": app,
				"screens": _public_entries(app, "app_module_screens"),
				"help_topics": _public_entries(app, "app_module_help_topics"),
				"tools": tools_by_app.get(app, []),
			}
			for app in sorted(installed)
		],
	}
