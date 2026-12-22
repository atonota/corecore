"""G-64: change tracking on the document types that installed apps list (AJA-3164).

An app lists document types in its `audited_doctypes` hook. After install and after each
migrate this step turns on "track_changes" where it is off. The step writes one Property
Setter per type. The setter carries the first module of the listing app, so it belongs to
that app:

- Frappe deletes the records of an app's modules when the app is removed.
- The app's own uninstall step calls `remove` as well, so a rerun is safe.

A type that already tracks changes gets no setter. Platform Core knows no app by name: the
list comes only from the hook. Platform Core and Press TR list nothing, so their types keep
their own setting.
"""

import frappe

HOOK = "audited_doctypes"
PROPERTY = "track_changes"


def listed_doctypes() -> dict[str, str]:
	"""Map each listed type to the first installed app that lists it."""
	listed = {}
	for app in frappe.get_installed_apps():
		for doctype in frappe.get_hooks(HOOK, app_name=app):
			listed.setdefault(doctype, app)
	return listed


def ensure() -> None:
	"""Turn on change tracking for every listed type that has it off."""
	for doctype, app in listed_doctypes().items():
		if not frappe.db.exists("DocType", doctype) or frappe.get_meta(doctype).get(PROPERTY):
			continue
		# ignore-permissions: install and migrate step, not a request path; writes only a system-generated track_changes setter.
		frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocType",
				"doc_type": doctype,
				"property": PROPERTY,
				"property_type": "Check",
				"value": "1",
				"module": frappe.get_module_list(app)[0],
				"is_system_generated": 1,
			}
		).insert(ignore_permissions=True)


def remove(app: str) -> None:
	"""Delete the tracking setters that this step wrote for `app`. Other setters stay."""
	# list-limit: the uninstall step must delete every setter of one app. A cut list would leave setters.
	for name in frappe.get_all(
		"Property Setter",
		filters={
			"doctype_or_field": "DocType",
			"property": PROPERTY,
			"is_system_generated": 1,
			"module": ["in", frappe.get_module_list(app)],
		},
		pluck="name",
	):
		# ignore-permissions: uninstall step, not a request path; deletes only the system-generated setters of this app.
		frappe.delete_doc("Property Setter", name, ignore_permissions=True)
