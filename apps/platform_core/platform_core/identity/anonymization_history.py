# SPDX-License-Identifier: MIT
"""The Version history of the records that account deletion changes (docs/sozlesmeler.md section 7).

The history of a bound record, and of the records and child rows that copy its name, loses the person's
values. A malformed Version entry stops the deletion for repair.
"""

import importlib
import json
import re
from collections.abc import Callable, Iterable, Iterator
from itertools import batched, chain

import frappe
from frappe import _

from platform_core.identity.anonymization_match import REDACTED, _Composed, _names_person


def _scope():
	"""The entry module, read at call time. It imports this module, and tests patch its `PAGE_SIZE`."""
	return importlib.import_module("platform_core.identity.anonymization_scope")


def _table_fields(child_doctype: str) -> dict[str, list[str]]:
	"""Table fields that hold `child_doctype` rows, per parent DocType, from the standard and custom schema."""
	tables: dict[str, list[str]] = {}
	for row in chain(
		_scope()._rows(
			"DocField",
			filters={"fieldtype": "Table", "options": child_doctype, "parenttype": "DocType"},
			fields=["parent", "fieldname"],
		),
		_scope()._rows(
			"Custom Field",
			filters={"fieldtype": "Table", "options": child_doctype},
			fields=["dt as parent", "fieldname"],
		),
	):
		tables.setdefault(row.parent, []).append(row.fieldname)
	return tables


def _escape_like(text: str) -> str:
	return re.sub(r"([\\%_])", r"\\\1", text)


def _histories_mentioning(
	doctypes: Iterable[str], name: str, strict: bool = False
) -> Iterator[tuple[frappe._dict, dict]]:
	"""Version entries of `doctypes` whose text holds `name`, with the parsed data.

	The search reads the plain name and its two JSON forms: escaped to ASCII, and UTF-8 as Frappe stores
	it. A malformed entry stops the deletion only when `strict` is set, that is when `name` is a record
	name, and the entry holds the whole name (`_holds_whole_name`). A title can also stand in a note of an unrelated record, so a malformed entry found by a title
	is skipped (AJA-6071). A record found by its link is read again in full, and there any malformed
	entry stops the deletion. `_well_formed` tells what malformed is, so the entries that leave here need
	no further shape check.
	"""
	doctypes = tuple(doctypes)
	if not doctypes:
		return
	seen = set()
	for form in dict.fromkeys((name, json.dumps(name)[1:-1], json.dumps(name, ensure_ascii=False)[1:-1])):
		for row in _scope()._rows(
			"Version",
			filters={"ref_doctype": ("in", doctypes), "data": ("like", f"%{_escape_like(form)}%")},
			fields=["ref_doctype", "docname", "data"],
		):
			if row.name in seen:
				continue
			seen.add(row.name)
			try:
				history = json.loads(row.data)
			except ValueError:
				history = None
			if not _well_formed(history):
				# The search also finds a longer name, such as EMP-100 for EMP-10 (AJA-6948). Only an
				# entry that holds the whole name stops the deletion.
				if not strict or not _holds_whole_name(row.data, history, name):
					continue
				_stop_for_repair(row.name)
			yield row, history


def _holds_whole_name(text: str, history, name: str) -> bool:
	"""Tells whether malformed Version data holds `name` as a whole value, not inside a longer text.

	Parsed data holds it as a text or a key anywhere. Data that is no JSON holds it in quotes, in either
	JSON form, so an entry cut off after the name still counts.
	"""
	if history is not None or text.strip() == "null":
		pending = [history]
		while pending:
			part = pending.pop()
			if part == name:
				return True
			if isinstance(part, dict):
				pending.extend(part)
				pending.extend(part.values())
			elif isinstance(part, list):
				pending.extend(part)
		return False
	return any(form in text for form in {json.dumps(name), json.dumps(name, ensure_ascii=False)})


def _stop_for_repair(version: str) -> None:
	"""Stops the deletion and names the Version record that an administrator has to repair."""
	message = _("Repair Version record {0} before account deletion.", context="platform_core.identity")
	frappe.throw(message.format(version))


def _field_change(change) -> bool:
	return isinstance(change, list) and len(change) == 3 and isinstance(change[0], str)


def _well_formed(history) -> bool:
	"""Tells whether Version data has Frappe's shape. Every reader of a history gets checked data.

	`changed` holds `[field, old, new]`. `added` and `removed` hold `[table, row]`. `row_changed` holds
	`[table, index, row name, [[field, old, new], ...]]`. A field name and a table name are texts, a row
	is a dictionary, and a row name is no list and no dictionary. A part can be missing. An old or new
	value can be anything: a value that is not a text names nobody.

	The two outcomes of a malformed entry are decided in two places only (AJA-6786). An entry found only
	by a name is skipped (`_histories_mentioning`). An entry found by a record name or by a link stops
	the deletion with the repair message (`_histories_mentioning` with `strict`, `_history_changes`).
	"""
	if not isinstance(history, dict):
		return False
	changed, row_changed = history.get("changed", []), history.get("row_changed", [])
	rows = [history.get(key, []) for key in ("added", "removed")]
	if not all(isinstance(part, list) for part in (changed, row_changed, *rows)):
		return False
	return (
		all(_field_change(change) for change in changed)
		and all(
			isinstance(entry, list)
			and len(entry) == 2
			and isinstance(entry[0], str)
			and isinstance(entry[1], dict)
			and not isinstance(entry[1].get("name"), list | dict)
			for entry in chain.from_iterable(rows)
		)
		and all(
			isinstance(entry, list)
			and len(entry) == 4
			and isinstance(entry[0], str)
			and not isinstance(entry[2], list | dict)
			and isinstance(entry[3], list)
			and all(_field_change(change) for change in entry[3])
			for entry in row_changed
		)
	)


def _changes_link(changes, link_field: str, name: str) -> bool:
	"""Tells whether a `changed` list sets `link_field` from or to `name`."""
	return isinstance(changes, list) and any(
		_field_change(change) and change[0] == link_field and name in change[1:] for change in changes
	)


def _changes_name_copy(changes, copied: Iterable[str], person: set[str], composed: _Composed) -> bool:
	"""Tells whether a `changed` list sets one of the `copied` fields from or to a name of the person."""
	fields = set(copied)
	return isinstance(changes, list) and any(
		_field_change(change)
		and change[0] in fields
		and any(_names_person(change[0], side, person, composed) for side in change[1:])
		for change in changes
	)


def _rows_linked_in_history(
	history: dict,
	tables: set[str],
	link_field: str,
	name: str,
	copied: Iterable[str] = (),
	composed: _Composed | None = None,
) -> set[str]:
	"""Names of child rows that the history shows with a link to `name`. A malformed history shows none.

	A row also counts when one of the `copied` fields names the person by `name`: the row can link to
	another record while its copied name is still the person's (AJA-6071).
	"""
	fields = (link_field, *copied)
	alias = {name}
	found = set()
	if not _well_formed(history):
		return found
	for key in ("added", "removed"):
		for entry in history.get(key) or ():
			if (
				isinstance(entry, list)
				and len(entry) == 2
				and entry[0] in tables
				and isinstance(entry[1], dict)
				and any(_names_person(field, entry[1].get(field), alias, composed) for field in fields)
				and entry[1].get("name")
			):
				found.add(entry[1]["name"])
	for entry in history.get("row_changed") or ():
		if (
			isinstance(entry, list)
			and len(entry) == 4
			and entry[0] in tables
			and isinstance(entry[3], list)
			and any(
				isinstance(change, list)
				and len(change) == 3
				and change[0] in fields
				and any(_names_person(change[0], side, alias, composed) for side in change[1:])
				for change in entry[3]
			)
		):
			found.add(entry[2])
	return found


def _redact_version_fields(
	doctype: str, name: str, fields: set[str], child_fields: dict[str, set[str]] | None = None
) -> None:
	"""Remove selected fields from Frappe's Version entries, regardless of author.

	Top-level fields leave `changed`. With `child_fields`, selected child fields also leave the row
	dictionaries in `added` and `removed`, and the field changes in `row_changed`. A malformed record
	stops the deletion, so the caller rolls back every write.
	"""
	rows = _scope()._rows(
		"Version", filters={"ref_doctype": doctype, "docname": name}, fields=["data"], for_update=True
	)
	for row in rows:
		if not row.data:
			continue
		history, changes = _history_changes(row)
		cleaned = _clean_child_history(history, child_fields) if child_fields else dict(history)
		if cleaned is None:
			_stop_for_repair(row.name)
		kept = [change for change in changes if change[0] not in fields]
		if kept != changes:
			cleaned["changed"] = kept
		if cleaned != history:
			frappe.db.set_value("Version", row.name, "data", json.dumps(cleaned), update_modified=False)


def _redact_link_history(
	doctype: str,
	names: list[str],
	link_field: str,
	linked: set[str],
	person: set[str],
	titles: set[str],
	fields: set[str],
	composed: _Composed,
) -> None:
	"""Remove `fields` from the history of records, only for the time their link pointed to the person.

	A record can move between people, so its history can hold the names of several of them (AJA-4982).
	`linked` holds the records that link to the person now. From there each record's entries are read
	from the newest to the oldest, and each change of the link tells who the older entries belong to. The
	entry that changes the link loses only the person's side of each field. `person` holds the record
	name and its link `titles`. A malformed record stops the deletion.
	"""
	for docname, rows in _histories_newest_first(doctype, names):
		bound = docname in linked
		# The link value after each entry. A value of another record's time is judged with that record
		# (AJA-6786). The person's own time needs no lookup.
		holder = None if bound else frappe.db.get_value(doctype, docname, link_field)
		for row in rows:
			history, changes = _history_changes(row)
			bound_before, bound = _link_sides(changes, link_field, person, bound)
			holders = _link_holders(changes, link_field, holder)
			kept = _without_person(
				changes, link_field, fields, person, titles, bound_before, bound, composed, holders
			)
			if kept != changes:
				history["changed"] = kept
				frappe.db.set_value("Version", row.name, "data", json.dumps(history), update_modified=False)
			bound, holder = bound_before, holders[0]


def _link_holders(changes: list, link_field: str, holder) -> tuple:
	"""The link value before and after an entry. `holder` is the value after it, as far as it is known."""
	before = holder
	for change in changes:
		if change[0] == link_field:
			before, holder = change[1], change[2]
	return before, holder


def _link_sides(changes: list, link_field: str, person: set[str], bound: bool) -> tuple[bool, bool]:
	"""Whether the link points to the person before and after an entry. `bound` is the state after it."""
	bound_before = bound
	for change in changes:
		if isinstance(change, list) and len(change) == 3 and change[0] == link_field:
			bound_before = isinstance(change[1], str) and change[1] in person
			bound = bound or (isinstance(change[2], str) and change[2] in person)
	return bound_before, bound


def _without_person(
	changes: list,
	link_field: str,
	fields: set[str],
	person: set[str],
	titles: set[str],
	bound_before: bool,
	bound: bool,
	composed: _Composed,
	holders: tuple = (None, None),
) -> list:
	"""The changes of an entry without the person's values of `fields`.

	`bound_before` and `bound` tell whether the link points to the person before and after the entry.
	With both, the selected changes leave. With one, a selected change keeps the other side: it belongs
	to another record. The link change itself always stays, so a later deletion can still read who held
	the record. Its person's side is cleared when it is selected or holds one of the `titles`: the
	record name stays in a link.

	A copied name can change in a later entry than the link (AJA-6071). That entry shows no link change,
	but its old side can still hold the person's name. A side of a selected change that names the
	person is cleared in any entry (`_names_person`). Here every name in `person` counts, also the
	record name: it can be the person's own display name (AJA-6641).

	`holders` has the link value before and after the entry. A composed value of the record that the
	link points to at that time belongs to that record, so it stays (AJA-6786).
	"""
	held = [composed.held_by(holder) for holder in holders]
	if not (bound_before or bound) and not any(
		change[0] in fields and change[0] != link_field and _names_person(change[0], side, person, side_held)
		for change in changes
		for side, side_held in zip(change[1:], held, strict=True)
	):
		return changes
	kept = []
	for change in changes:
		is_link = change[0] == link_field
		if not is_link and change[0] not in fields:
			kept.append(change)
			continue
		if not is_link and bound_before and bound:
			continue
		sides = [
			REDACTED
			if (
				of_person
				and (not is_link or link_field in fields or _names_person(change[0], side, titles, composed))
			)
			or (not is_link and _names_person(change[0], side, person, side_held))
			else side
			for side, of_person, side_held in zip(change[1:], (bound_before, bound), held, strict=True)
		]
		kept.append([change[0], *sides] if sides != change[1:] else change)
	return kept


def _redact_child_link_history(
	parenttype: str,
	linked: dict[str, set[str]],
	tables: set[str],
	child_doctype: str,
	link_field: str,
	name: str,
	person: set[str],
	fields: set[str],
	composed: _Composed,
) -> None:
	"""Remove `fields` from the child rows in parents' histories, only for the time a row linked to the person.

	`linked` holds the parents to read and, for each, the rows that link to the person now. As in
	`_redact_link_history`, each parent's entries are read from the newest to the oldest. An added or
	removed row is judged by the link it shows: it holds the record `name`, never a title. A row that
	links elsewhere keeps its fields, but a selected field that holds one of the person's names is
	cleared (AJA-6071). A composed value of the record that the row links to at that time stays
	(AJA-6786). A malformed record stops the deletion.
	"""
	titles = person - {name}
	child_fields = dict.fromkeys(tables, fields)
	for parent, rows in _histories_newest_first(parenttype, sorted(linked)):
		bound = dict.fromkeys(linked[parent], True)
		# The link value of each row after each entry, as far as it is known.
		holders = {
			child["name"]: child[link_field]
			for child in _scope()._rows(
				child_doctype, filters={"parent": parent, "parenttype": parenttype}, fields=[link_field]
			)
		}
		for row in rows:
			history, _changes = _history_changes(row)
			changed_rows = _person_rows_in_entry(history, tables, link_field, name, person, bound)
			row_holders = _row_holders_in_entry(history, tables, link_field, holders)

			def bound_row(_row_name, child):
				# Changed rows are handled below: their link change stays without the person's side.
				return child is not None and child.get(link_field) == name

			cleaned = _clean_child_history(history, child_fields, bound_row)
			if cleaned is None:
				_stop_for_repair(row.name)
			for key in ("added", "removed"):
				if key in cleaned:
					# A row that links to another record can still hold the person's name (AJA-6071).
					cleaned[key] = [
						[
							entry[0],
							_without_names(
								entry[1],
								link_field,
								fields,
								person,
								titles,
								composed.held_by(entry[1].get(link_field)),
							),
						]
						if entry[0] in tables
						else entry
						for entry in cleaned[key]
					]
			if "row_changed" in cleaned:
				# A row that does not link to the person can still hold the person's name (AJA-6071).
				entries = [
					[
						*entry[:3],
						_without_person(
							entry[3],
							link_field,
							fields,
							person,
							titles,
							*changed_rows.get(entry[2], (False, False)),
							composed,
							row_holders.get(entry[2], (None, None)),
						),
					]
					if entry[0] in tables
					else entry
					for entry in cleaned["row_changed"]
				]
				cleaned["row_changed"] = [entry for entry in entries if entry[3]]
			if cleaned != history:
				frappe.db.set_value("Version", row.name, "data", json.dumps(cleaned), update_modified=False)


def _without_names(
	row: dict, link_field: str, fields: set[str], person: set[str], titles: set[str], composed: _Composed
) -> dict:
	"""An added or removed row whose selected fields no longer name the person (`_names_person`).

	A copied field is judged by all of `person`, also the record name (AJA-6641). The link is judged by
	the `titles` only, so it keeps the record name. The row keeps its other fields.
	"""
	return {
		field: REDACTED
		if field in fields
		and _names_person(field, field_value, titles if field == link_field else person, composed)
		else field_value
		for field, field_value in row.items()
	}


def _row_holders_in_entry(history: dict, tables: set[str], link_field: str, holders: dict) -> dict:
	"""The link value of each changed row before and after this entry.

	`holders` has the link value of each row after the entry. It leaves with the values before the
	entry: a removed row has the link it shows, and a changed link has its old side.
	"""
	for table, child in history.get("removed", []):
		if table in tables:
			holders[child.get("name")] = child.get(link_field)
	changed_rows = {}
	for table, _index, row_name, changes in history.get("row_changed", []):
		if table in tables:
			changed_rows[row_name] = _link_holders(changes, link_field, holders.get(row_name))
			holders[row_name] = changed_rows[row_name][0]
	return changed_rows


def _person_rows_in_entry(
	history: dict, tables: set[str], link_field: str, name: str, person: set[str], bound: dict[str, bool]
) -> dict[str, tuple[bool, bool]]:
	"""Rows whose `row_changed` part of this entry belongs to the person. Other shapes are skipped here.

	Each row comes with whether its link points to the person before and after the entry. `bound` tells
	which rows link to the person after the entry. It leaves with the state before the entry: a removed
	row has the link it shows, and a changed link has its old side.
	"""
	for entry in history.get("removed") or ():
		if (
			isinstance(entry, list)
			and len(entry) == 2
			and entry[0] in tables
			and isinstance(entry[1], dict)
			and isinstance(entry[1].get("name"), str)
		):
			bound[entry[1]["name"]] = entry[1].get(link_field) == name
	changed_rows = {}
	for entry in history.get("row_changed") or ():
		if not (
			isinstance(entry, list)
			and len(entry) == 4
			and entry[0] in tables
			and isinstance(entry[2], str)
			and isinstance(entry[3], list)
		):
			continue
		bound_before, bound_after = _link_sides(entry[3], link_field, person, bound.get(entry[2], False))
		if bound_after or bound_before:
			changed_rows[entry[2]] = (bound_before, bound_after)
		bound[entry[2]] = bound_before
	return changed_rows


def _histories_newest_first(doctype: str, names: list[str]) -> Iterator[tuple[str, list]]:
	"""Version rows of each record, locked, from the newest to the oldest. Empty rows are left out."""
	for page in batched(names, _scope().PAGE_SIZE, strict=False):
		entries: dict[str, list] = {}
		for row in _scope()._rows(
			"Version",
			filters={"ref_doctype": doctype, "docname": ("in", page)},
			fields=["docname", "creation", "data"],
			for_update=True,
		):
			if row.data:
				entries.setdefault(row.docname, []).append(row)
		for docname, rows in entries.items():
			yield docname, sorted(rows, key=lambda row: (row.creation, row.name), reverse=True)


def _history_changes(row) -> tuple[dict, list]:
	"""The parsed history of a Version row and its `changed` list. A malformed record stops the deletion.

	The whole entry is checked (`_well_formed`), also the parts that the caller does not read.
	"""
	try:
		history = json.loads(row.data)
	except ValueError:
		history = None
	if not _well_formed(history):
		_stop_for_repair(row.name)
	return history, history.get("changed", [])


def _clean_child_history(
	history: dict,
	child_fields: dict[str, set[str]],
	bound_row: Callable[[str | None, dict | None], bool] | None = None,
) -> dict | None:
	"""Frappe 16 Version rows: `added`/`removed` hold `[table, row]`, `row_changed` holds
	`[table, index, row name, [[field, old, new], ...]]`. Returns None for any other shape.

	`bound_row` gets the row name and, for `added` and `removed`, the row. Rows it rejects stay unchanged."""
	cleaned = dict(history)
	for key in ("added", "removed"):
		entries = history.get(key, [])
		if not isinstance(entries, list):
			return None
		rows = []
		for entry in entries:
			if not (
				isinstance(entry, list)
				and len(entry) == 2
				and isinstance(entry[0], str)
				and isinstance(entry[1], dict)
			):
				return None
			drop = child_fields.get(entry[0], ())
			if bound_row and not bound_row(entry[1].get("name"), entry[1]):
				drop = ()
			rows.append(
				[
					entry[0],
					{field: field_value for field, field_value in entry[1].items() if field not in drop},
				]
			)
		if key in history:
			cleaned[key] = rows
	entries = history.get("row_changed", [])
	if not isinstance(entries, list):
		return None
	rows = []
	for entry in entries:
		if not (
			isinstance(entry, list)
			and len(entry) == 4
			and isinstance(entry[0], str)
			and isinstance(entry[3], list)
			and all(isinstance(c, list) and len(c) == 3 and isinstance(c[0], str) for c in entry[3])
		):
			return None
		drop = child_fields.get(entry[0], ())
		if bound_row and not bound_row(entry[2], None):
			drop = ()
		changes = [change for change in entry[3] if change[0] not in drop]
		if changes:
			rows.append([*entry[:3], changes])
	if "row_changed" in history:
		cleaned["row_changed"] = rows
	return cleaned
