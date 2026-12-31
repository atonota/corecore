# SPDX-License-Identifier: MIT
"""Records and child rows that hold the person's name, for account deletion (docs/sozlesmeler.md section 7).

They are the child tables and the `linked_name_copies` of a `user_data_fields` entry, and the titles that
the person shares with another record.
"""

import hashlib
import hmac
import json
from collections.abc import Callable
from functools import partial
from itertools import batched, chain

import frappe
from frappe import _

from platform_core.identity.anonymization_history import (
	_changes_link,
	_changes_name_copy,
	_escape_like,
	_histories_mentioning,
	_redact_child_link_history,
	_redact_link_history,
	_rows_linked_in_history,
	_scope,
	_table_fields,
	_well_formed,
)
from platform_core.identity.anonymization_match import REDACTED, _Composed, _names_person

TEXT_TYPES = frozenset(
	("Data", "Small Text", "Text", "Long Text", "Text Editor", "Code", "HTML Editor", "Markdown Editor")
)
NUMBER_TYPES = frozenset(("Int", "Float", "Currency", "Percent", "Check", "Rating", "Duration"))
# The deletion record keeps the keyed digests of titles that the person shared with another record.
DELETION = "PLT Identity Deletion"
KEY_SETTING = "kimlik_deletion_hmac_key"


def _fill_value(df, doctype: str):
	"""Value for a selected child or copy field. A required field cannot become empty.

	`Read Only` holds fetched text, for example HRMS Salary Slip.employee_name.
	A callable value depends on the row and `_row_values` resolves it (AJA-3150). A unique text field
	gets the row name, so two rows never get the same value. A required field that would become empty
	stops the deletion only when a row is written, so a user without bound rows is not stopped.
	"""
	if df.fieldtype in TEXT_TYPES or df.fieldtype == "Read Only":
		return _unique_marker if df.unique else REDACTED
	if df.fieldtype in NUMBER_TYPES and not df.unique:
		return 0
	if df.reqd:
		return partial(_required_field, f"{doctype}.{df.fieldname}")
	# A unique index accepts an empty value more than once.
	return None


def _unique_marker(row: str) -> str:
	return f"{REDACTED} {row}"


def _required_field(field: str, _row: str):
	frappe.throw(
		_(
			"Remove required field {0} from the account deletion scope.", context="platform_core.identity"
		).format(field)
	)


def _row_values(values: dict, row: str) -> dict:
	return {field: fill(row) if callable(fill) else fill for field, fill in values.items()}


def _write_rows(doctype: str, rows: list[str], values: dict) -> None:
	"""Writes one page of rows. Values that do not depend on the row go in one statement per page."""
	if any(callable(fill) for fill in values.values()):
		for row in rows:
			frappe.db.set_value(doctype, row, _row_values(values, row), update_modified=False)
	elif rows:
		frappe.db.set_value(doctype, {"name": ("in", rows)}, values, update_modified=False)


def _child_tables(ref: dict, meta) -> dict[str, tuple[str, dict]]:
	"""Selected child fields per table field. Absent tables, child DocTypes and fields are skipped."""
	tables = {}
	for table, wanted in (ref.get("child_tables") or {}).items():
		df = meta.get_field(table)
		if not df or df.fieldtype != "Table" or not frappe.db.exists("DocType", df.options):
			continue
		child_meta = frappe.get_meta(df.options)
		values = {
			field: _fill_value(child_meta.get_field(field), df.options)
			for field in wanted
			if child_meta.get_field(field)
		}
		if values:
			tables[table] = (df.options, values)
	return tables


def _name_copies(ref: dict, meta) -> list[tuple[str, str, dict, set[str], bool, dict[str, str]]]:
	"""Records with a Link to the bound DocType and copied name fields. Absent parts are skipped.

	The fifth item tells whether the record is a child table row. Its history lives in the parent record.
	The last item maps each composed field to its separator. A field outside `fields` and an empty
	separator are skipped.
	"""
	# Frappe stores the link title in the history when the link shows its title (Version.changed).
	title_in_link = bool(meta.show_title_field_in_link)
	copies = []
	for spec in ref.get("linked_name_copies") or ():
		doctype, link_field = spec.get("doctype"), spec.get("link_field")
		if not doctype or not link_field or not frappe.db.exists("DocType", doctype):
			continue
		copy_meta = frappe.get_meta(doctype)
		link = copy_meta.get_field(link_field)
		if not link or link.fieldtype != "Link" or link.options != ref["doctype"]:
			continue
		values = {
			field: _fill_value(copy_meta.get_field(field), doctype)
			for field in spec.get("fields") or ()
			if copy_meta.get_field(field)
		}
		if values:
			history_fields = {*values, *([link_field] if title_in_link else [])}
			separators = {
				field: separator
				for field, separator in (spec.get("composed_fields") or {}).items()
				if field in values and isinstance(separator, str) and separator
			}
			copies.append((doctype, link_field, values, history_fields, bool(copy_meta.istable), separators))
	return copies


def _redact_child_rows(doctype: str, name: str, tables: dict[str, tuple[str, dict]]) -> None:
	for table, (child_doctype, values) in tables.items():
		rows = _scope()._rows(
			child_doctype,
			filters={"parent": name, "parenttype": doctype, "parentfield": table},
			pluck="name",
			for_update=True,
		)
		for page in batched(rows, _scope().PAGE_SIZE, strict=False):
			_write_rows(child_doctype, list(page), values)


def _history_names(doctype: str, name: str, meta, shared: set[str] | None = None) -> set[str]:
	"""Values that name this record, and no other record, as a link in histories.

	Frappe writes the record name, or the title when links show titles (Version.get_diff). The set holds
	the record name, the current title and the earlier titles from the record's own history. The option
	that shows titles in links can be off now and have been on earlier, so it is not read here. A value
	that another record has as name or title, now or earlier, is left out: in a history it does not tell
	the two records apart, and the other record keeps its history. Its digest goes into `shared`. The
	deletion removes the title from this record and its history, so a later deletion of the other record
	reads the digest instead (AJA-6071).
	"""
	title_field = meta.get_title_field()
	if title_field == "name":
		return {name}
	names = [name, frappe.db.get_value(doctype, name, title_field)]
	for stored in _scope()._rows("Version", filters={"ref_doctype": doctype, "docname": name}, pluck="data"):
		try:
			history = json.loads(stored or "{}")
		except ValueError:
			continue
		# A malformed entry is skipped here. `_redact_version_fields` reads the same entries next and stops
		# the deletion with the repair message (AJA-6786).
		if not _well_formed(history):
			continue
		for change in history.get("changed", []):
			if change[0] == title_field:
				# An old or new value that is not a text is no name.
				names.extend(side for side in change[1:] if isinstance(side, str))
	own = set()
	for known in dict.fromkeys(names):
		if not isinstance(known, str) or not known:
			continue
		if not _title_of_another(doctype, name, title_field, known):
			own.add(known)
		elif shared is not None and (digest := _title_digest(doctype, known)):
			shared.add(digest)
	return own


def _title_digest(doctype: str, title: str) -> str | None:
	"""Keyed digest of a title. The deletion record keeps it instead of the title itself."""
	key = frappe.conf.get(KEY_SETTING)
	if not key:
		return None
	return hmac.new(str(key).encode(), f"{doctype}\n{title}".encode(), hashlib.sha256).hexdigest()


def _shared_by_a_deleted_record(doctype: str, title: str) -> bool:
	"""Tells whether an earlier deletion found `title` shared. That record has lost the title since."""
	digest = _title_digest(doctype, title)
	return bool(digest) and bool(frappe.db.exists(DELETION, {"shared_titles": ("like", f"%{digest}%")}))


def _remember_shared_titles(deletion: str, digests: set[str]) -> None:
	known = frappe.db.get_value(DELETION, deletion, "shared_titles") or ""
	merged = "\n".join(sorted({*known.split(), *digests}))
	frappe.db.set_value(DELETION, deletion, "shared_titles", merged, update_modified=False)


def _title_of_another(doctype: str, name: str, title_field: str, title: str) -> bool:
	"""Tells whether another record of `doctype` has `title` as title or name, or shows it in its own history.

	A deleted record that shared the title counts too: its deletion kept the title's digest.
	"""
	if (
		frappe.db.exists(doctype, {title_field: title, "name": ("!=", name)})
		or (title != name and frappe.db.exists(doctype, title))
		or _shared_by_a_deleted_record(doctype, title)
	):
		return True
	return any(
		row.docname != name and _changes_link(history.get("changed"), title_field, title)
		for row, history in _histories_mentioning((doctype,), title)
	)


def _names_another(doctype: str, name: str, meta) -> Callable[[str], bool]:
	"""A test that tells whether a text is the name or title of another record of `doctype` than `name`.

	It follows `_title_of_another`, so a deleted record that shared the title counts too. Each text is
	looked up once in a deletion.
	"""
	title_field = meta.get_title_field()
	answers: dict[str, bool] = {}

	def of_another(known: str) -> bool:
		if known not in answers:
			if title_field == "name":
				answers[known] = known != name and bool(frappe.db.exists(doctype, known))
			else:
				answers[known] = _title_of_another(doctype, name, title_field, known)
		return answers[known]

	return of_another


def _link_names(doctype: str, meta) -> Callable[[object], frozenset[str]]:
	"""A lookup of the names that a link value stands for: the value itself and that record's title.

	A history shows a link as record name or as title, so the value counts as it is. Each value is looked
	up once in a deletion. A value that is not a text gives no name.
	"""
	title_field = meta.get_title_field()
	answers: dict[str, frozenset[str]] = {}

	def names_of(link) -> frozenset[str]:
		if not isinstance(link, str) or not link:
			return frozenset()
		if link not in answers:
			title = frappe.db.get_value(doctype, link, title_field) if title_field != "name" else None
			answers[link] = frozenset(known for known in (link, title) if isinstance(known, str) and known)
		return answers[link]

	return names_of


def _redact_name_copies(
	name: str,
	copies: list[tuple[str, str, dict, set[str], bool, dict[str, str]]],
	person: set[str],
	of_another: Callable[[str], bool],
	names_of: Callable[[object], frozenset[str]],
) -> None:
	# A link names the person by record name, or by title when the link showed its title at that time.
	# The record name stays in a link, so only the `titles` are cleared there. A copied field is judged
	# by all of `person`: the record name can be the person's own display name (AJA-6641).
	titles = person - {name}
	for doctype, link_field, values, history_fields, is_child, separators in copies:
		composed = _Composed(separators, of_another, names_of)
		if is_child:
			_redact_child_name_copies(name, doctype, link_field, values, history_fields, person, composed)
			continue
		records = list(_scope()._rows(doctype, filters={link_field: name}, pluck="name", for_update=True))
		for page in batched(records, _scope().PAGE_SIZE, strict=False):
			_write_rows(doctype, list(page), values)
		# AJA-3150: a record that linked to `name` earlier still holds the copied name in its history.
		# The link change itself can be missing there. Then only a change of a copied field shows the
		# person's name (AJA-6717).
		earlier = {
			row.docname
			for alias in sorted(person)
			for row, history in _histories_mentioning((doctype,), alias, strict=alias == name)
			if _changes_link(history.get("changed"), link_field, alias)
			or _changes_name_copy(history.get("changed"), values, person, composed)
		}
		_redact_link_history(
			doctype,
			sorted({*records, *earlier}),
			link_field,
			set(records),
			person,
			titles,
			history_fields,
			composed,
		)
		holding = _holding_a_name(doctype, values, person, separators)
		_redact_stale_copies(
			doctype, (earlier | holding) - set(records), link_field, values, person, composed
		)


def _holding_a_name(doctype: str, values: dict, person: set[str], separators: dict[str, str]) -> set[str]:
	"""Records or child rows with one of the person's names in a copied field now.

	Such a record can link to another record and show the person in no history at all (AJA-6717): its
	DocType keeps no history, or the link was written without one. The search is wide: it also takes
	another letter case and any text after a separator. `_redact_stale_copies` judges each field.
	"""
	found: set[str] = set()
	names = sorted(person)
	for field in values:
		found.update(_scope()._rows(doctype, filters={field: ("in", names)}, pluck="name"))
		if separator := separators.get(field):
			for alias in names:
				start = f"{_escape_like(alias + separator)}%"
				found.update(_scope()._rows(doctype, filters={field: ("like", start)}, pluck="name"))
	return found


def _redact_child_name_copies(
	name: str,
	doctype: str,
	link_field: str,
	values: dict,
	history_fields: set[str],
	person: set[str],
	composed: _Composed,
) -> None:
	"""Child rows that link to `name`. A parent's history loses the fields only for these rows.

	A row counts when it links to `name` now, or when the parent's history shows it with that link. The
	history covers removed rows and rows whose link changed later (AJA-3150). `person` holds `name` and
	its link titles.
	"""
	rows: dict[tuple[str, str], set[str]] = {}
	tables = _table_fields(doctype)
	current = _scope()._rows(
		doctype,
		filters={link_field: name},
		fields=["parent", "parenttype", "parentfield"],
		for_update=True,
	)
	for page in batched(current, _scope().PAGE_SIZE, strict=False):
		_write_rows(doctype, [row["name"] for row in page], values)
		for row in page:
			if row["parent"] and row["parenttype"] and row["parentfield"]:
				rows.setdefault((row["parenttype"], row["parent"]), set()).add(row["name"])
				parent_tables = tables.setdefault(row["parenttype"], [])
				if row["parentfield"] not in parent_tables:
					parent_tables.append(row["parentfield"])
	# A row in `added` or `removed` shows the record name itself, so the name counts here in any case.
	earlier_rows = set()
	for alias in sorted({name, *person}):
		# One of the person's names can also stay in a copied field of a row that links elsewhere
		# (AJA-6071). The record name is such a name only when it is in `person` (AJA-6641): a record name
		# that another record has as title names that record in a copied field.
		copied = tuple(values) if alias in person else ()
		for row, history in _histories_mentioning(tuple(tables), alias, strict=alias == name):
			table_fields = set(tables[row.ref_doctype])
			if found := _rows_linked_in_history(history, table_fields, link_field, alias, copied, composed):
				rows.setdefault((row.ref_doctype, row.docname), set())
				earlier_rows.update(found)
	# A row can also hold one of the person's names while no history shows the person (AJA-6717).
	earlier_rows.update(_holding_a_name(doctype, values, person, composed.separators))
	_redact_stale_copies(
		doctype,
		earlier_rows - set(chain.from_iterable(rows.values())),
		link_field,
		values,
		person,
		composed,
	)
	for parenttype in sorted({parenttype for parenttype, _parent in rows}):
		linked = {parent: row_names for (owner, parent), row_names in rows.items() if owner == parenttype}
		_redact_child_link_history(
			parenttype,
			linked,
			set(tables[parenttype]),
			doctype,
			link_field,
			name,
			person,
			history_fields,
			composed,
		)


def _redact_stale_copies(
	doctype: str, names: set[str], link_field: str, values: dict, person: set[str], composed: _Composed
) -> None:
	"""Records or child rows that linked to the person earlier and link elsewhere now.

	The copied fields of such a record can still hold the person's name (AJA-6071). A field changes only
	when its value names the person (`_names_person`), so the new link and the next person's name stay.
	A composed value of the record that the row links to now stays too (AJA-6786). Rows that no longer
	exist are skipped.
	"""
	fields = list(values)
	selected = [*fields, link_field]
	for page in batched(sorted(names), _scope().PAGE_SIZE, strict=False):
		for row in _scope()._rows(doctype, filters={"name": ("in", page)}, fields=selected, for_update=True):
			held = composed.held_by(row[link_field])
			stale = {
				field: values[field] for field in fields if _names_person(field, row[field], person, held)
			}
			if stale:
				frappe.db.set_value(
					doctype, row["name"], _row_values(stale, row["name"]), update_modified=False
				)
