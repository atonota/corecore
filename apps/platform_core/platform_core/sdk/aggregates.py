# SPDX-License-Identifier: MIT
"""A child row changes only through its aggregate root (CC-P693).

An app names its roots in its own hooks.py:

	aggregate_roots = {"Visit": {"tables": ["services"], "status_field": "status",
		"locked_status": ["Approved"], "version_field": "version"}}

`guard_document` runs in `doc_events["*"]["before_validate"]` and `["on_trash"]`:
- A row of a root's child table that is saved, inserted or deleted by itself is refused. Frappe 16
  writes child rows of a saved parent without hooks, so only a direct write reaches this check.
- A root whose stored status is locked gets no new row. Every entry saves the root: the form,
  `frappe.client`, data import and the AI field actions. `ignore_validate` does not skip
  `before_validate`, and the guard keeps no import or permission opt out.

`add_rows` is the explicit root command. It checks write permission and the expected version,
adds all rows in one save, raises the version once and rolls back to a savepoint on any error.
"""

SAVEPOINT = "aggregate_command"


class ChildRowOutsideRootError(Exception):
	http_status_code = 417


class LockedAggregateError(Exception):
	http_status_code = 417


class StaleAggregateError(Exception):
	http_status_code = 409


def _one(hook_value):
	# frappe.get_hooks turns every hook value into a list. The last app wins.
	return hook_value[-1] if isinstance(hook_value, list) else hook_value


def _rules(frappe):
	rules = {}
	for doctype, rule in (frappe.get_hooks("aggregate_roots") or {}).items():
		rules[doctype] = {
			"tables": list(rule.get("tables") or []),
			"status_field": _one(rule.get("status_field")),
			"locked_status": set(rule.get("locked_status") or []),
			"version_field": _one(rule.get("version_field")) or "version",
		}
	return rules


def _root_of(frappe, rules, doctype):
	for root, rule in rules.items():
		meta = frappe.get_meta(root)
		for table in rule["tables"]:
			field = meta.get_field(table)
			if field and field.options == doctype:
				return root
	return None


def guard_document(doc, method=None):
	"""doc_events["*"]: refuse a direct child row write and a new row in a locked root."""
	import frappe

	rules = _rules(frappe)
	if not rules:
		return
	rule = rules.get(doc.doctype)
	if rule is None:
		root = _root_of(frappe, rules, doc.doctype)
		if root:
			frappe.throw(
				frappe._("A {0} row changes only through its {1} record.").format(doc.doctype, root),
				ChildRowOutsideRootError,
			)
		return
	if method == "on_trash":
		return
	before = doc.get_doc_before_save()
	if before is None or before.get(rule["status_field"]) not in rule["locked_status"]:
		return
	for table in rule["tables"]:
		stored = {row.get("name") for row in before.get(table) or []}
		if any(not row.get("name") or row.get("name") not in stored for row in doc.get(table) or []):
			frappe.throw(
				frappe._("{0} {1} is {2}. It takes no new row.").format(
					doc.doctype, doc.get("name"), before.get(rule["status_field"])
				),
				LockedAggregateError,
			)


def add_rows(doctype, name, table, rows, expected_version):
	"""Add rows to a root in one save. The version rises once; an error leaves the root as stored."""
	import frappe

	rule = _rules(frappe).get(doctype)
	if rule is None or table not in rule["tables"]:
		raise ValueError(f"{doctype}.{table} is not an aggregate table")
	doc = frappe.get_doc(doctype, name, for_update=True)
	doc.check_permission("write")
	version = int(doc.get(rule["version_field"]) or 0)
	if version != int(expected_version):
		frappe.throw(frappe._("{0} {1} changed. Read it again.").format(doctype, name), StaleAggregateError)
	frappe.db.savepoint(SAVEPOINT)
	try:
		for row in rows:
			doc.append(table, row)
		doc.set(rule["version_field"], version + 1)
		doc.save()
	except Exception:
		frappe.db.rollback(save_point=SAVEPOINT)
		raise
	frappe.db.release_savepoint(SAVEPOINT)
	return doc
