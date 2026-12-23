"""What account deletion anonymizes (docs/sozlesmeler.md section 7, anonymization rules 4 and 5).

The scope comes from the `user_data_fields` hooks of every installed app, plus the extra records listed in
the contract. Only rows bound to the user change:

- an entry with `redact_fields` changes those fields in rows where `filter_by` (default `owner`) is the user,
- `clear_fields` empties optional scalar fields selected by `redact_fields`,
- `child_tables` maps a table field of that entry to child fields. The child rows of each bound record
  lose those fields: text becomes the redacted marker, numbers become 0, other values become empty.
  Rows with another `parenttype` or `parentfield` stay unchanged,
- `linked_name_copies` lists records that copy the bound record's name, as `doctype`, `link_field` and
  `fields`. Only those fields change. Dates, amounts and states stay. Absent DocTypes and fields are skipped.
  A child table can be listed too: its rows are found by the link, and only the history of those rows
  changes in the parent record. The history also covers records and rows that linked to the bound record
  earlier, and removed rows (AJA-3150). Such a record keeps its new link, but a copied field that still
  holds the person's own name is cleaned (AJA-6071). `composed_fields` maps a field of `fields` to a
  separator: that field holds the name, the separator and other text, as in "<name> for <activity type>".
  `_names_person` is the only place that decides whether a field value names the person (AJA-6587),
- an entry without `redact_fields` replaces the user's e-mail and full name in the text fields of rows
  where `filter_by` is the user. Frappe's “strict” mode would scan every row of the table for the full
  name (personal_data_deletion_request.py:317), which can change another person with the same name.
  Here a strict entry is limited to rows owned by the user.

Rows are read with `frappe.get_all` and written with `frappe.db.set_value` (no raw SQL, ai-readiness rule).
The caller renames the user afterwards; Frappe then rewrites every Link, `owner` and `modified_by` value
(frappe/core/doctype/user/user.py:732).
"""

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Iterable, Iterator
from email.utils import getaddresses, parseaddr
from functools import partial
from itertools import batched, chain
from typing import NamedTuple
from urllib.parse import quote

import frappe
from frappe import _

REDACTED = "[REDACTED]"
# P-3: growing lists are read page by page with a stable order.
PAGE_SIZE = 500
# Rows that `_extra_records` handles with the own or shared distinction (merge review 2, E3).
HANDLED_BY_OWNERSHIP = frozenset(("Contact", "Contact Email", "Address", "File", "Communication"))
TEXT_TYPES = frozenset(
	("Data", "Small Text", "Text", "Long Text", "Text Editor", "Code", "HTML Editor", "Markdown Editor")
)
EMPTY_TYPES = frozenset(("Date", "Datetime", "Time", "Attach", "Attach Image", "Phone", "Int", "Float"))
ATTACH_TYPES = frozenset(("Attach", "Attach Image"))
NUMBER_TYPES = frozenset(("Int", "Float", "Currency", "Percent", "Check", "Rating", "Duration"))
# The deletion record keeps the keyed digests of titles that the person shared with another record.
DELETION = "Platform Identity Deletion"
KEY_SETTING = "kimlik_deletion_hmac_key"


def _rows(
	doctype: str,
	*,
	filters: dict | None = None,
	fields: list[str] | None = None,
	pluck: str | None = None,
	or_filters: dict | None = None,
	for_update: bool = False,
) -> Iterator:
	"""Reads bounded pages by name so updates to matching rows cannot shift later pages.

	G-3: the identity-sync deletion runs as Administrator and selects fields by
	the deleted account's identifiers (docs/sozlesmeler.md section 7).
	"""
	filters = dict(filters or {})
	projection = list(dict.fromkeys(["name", *(fields or []), *([pluck] if pluck else [])]))
	fixed_name = "name" in filters
	while True:
		query = {
			"filters": filters,
			"or_filters": or_filters,
			"fields": projection,
			"order_by": "name asc",
			"limit": PAGE_SIZE,
		}
		if for_update:
			page = frappe.qb.get_query(doctype, **query, for_update=True).run(as_dict=True)
		else:
			# list-limit: `query` sets `limit` to PAGE_SIZE, and the loop pages by name.
			page = frappe.get_all(doctype, **query)
		for row in page:
			yield row[pluck] if pluck else row
		if fixed_name or len(page) < PAGE_SIZE:
			return
		filters["name"] = (">", page[-1]["name"])


def scrub_after_rename(user: str, anon: str) -> None:
	"""Redacts the address in Edit comments on records renamed by Frappe's User hooks.

	Frappe 16.56.0 writes the rename note as an Edit comment (model/rename_doc.py:206).
	User.after_rename also renames the user's Notification Settings (user.py:745).
	"""
	for row in _rows(
		"Comment",
		filters={
			"reference_doctype": ("in", ("User", "Notification Settings")),
			"reference_name": anon,
			"comment_type": "Edit",
			"content": ("like", f"%{user}%"),
		},
		fields=["name", "content"],
	):
		content = _scrub(row.content, user, anon, "")
		if content != row.content:
			frappe.db.set_value("Comment", row.name, "content", content, update_modified=False)


def anonymize(user: str, anon: str, deletion: str | None = None) -> None:
	"""`deletion` names the deletion record. It keeps the digests of the person's shared titles."""
	full_name = frappe.db.get_value("User", user, "full_name") or ""
	owned = _ownership(user)
	shared: set[str] = set()
	for ref in frappe.get_hooks("user_data_fields"):
		doctype = ref.get("doctype")
		if not doctype or doctype in HANDLED_BY_OWNERSHIP or not frappe.db.exists("DocType", doctype):
			continue
		if ref.get("redact_fields"):
			_redact_fields(ref, user, anon, owned, shared)
		else:
			_replace_in_bound_rows(ref, user, anon, full_name)
	_extra_records(user, anon, full_name, owned)
	if deletion and shared:
		_remember_shared_titles(deletion, shared)


def _ownership(user: str) -> frappe._dict:
	"""Separates the person's own Contact and Address records from shared ones (merge review 2, E3).

	A Contact is the person's own when it is linked to no business record and every e-mail row is the
	person's exact address (or it has no e-mail row and its `user` field is the person). A Contact that also
	lists another address, or that is linked to a business record, is shared. An Address is the
	person's own when every link points to the person's own Contacts, or when it has no link and its
	e-mail is the person's address. Shared records keep the other people's data.
	"""
	candidates = set(_rows("Contact Email", filters={"email_id": user}, pluck="parent"))
	user_contacts = set()
	for row in _rows("Contact", filters={"user": user}, fields=["user"]):
		candidates.add(row.name)
		if row.user == user:
			user_contacts.add(row.name)
	addresses = set(_rows("Address", filters={"email_id": user}, pluck="name"))
	addresses.update(
		_rows(
			"Dynamic Link",
			filters={"parenttype": "Address", "link_doctype": "User", "link_name": user},
			pluck="parent",
		)
	)
	own_contacts = set()

	for batch in batched(candidates, PAGE_SIZE, strict=False):
		contacts_with_email, contacts_with_other_email = set(), set()
		for row in _rows(
			"Contact Email",
			filters={"parent": ("in", batch), "parenttype": "Contact"},
			fields=["parent", "email_id"],
		):
			contacts_with_email.add(row.parent)
			if not _same_address(row.email_id, user):
				contacts_with_other_email.add(row.parent)
		business_contacts = set(
			_rows(
				"Dynamic Link",
				filters={"parent": ("in", batch), "parenttype": "Contact", "link_doctype": ("!=", "User")},
				pluck="parent",
			)
		)
		eligible_contacts = contacts_with_email | user_contacts.intersection(batch)
		own_contacts.update(eligible_contacts - contacts_with_other_email - business_contacts)
		addresses.update(
			_rows(
				"Dynamic Link",
				filters={"link_doctype": "Contact", "link_name": ("in", batch), "parenttype": "Address"},
				pluck="parent",
			)
		)

	shared_addresses = set()
	for batch in batched(addresses, PAGE_SIZE, strict=False):
		for link in _rows(
			"Dynamic Link",
			filters={"parent": ("in", batch), "parenttype": "Address"},
			fields=["parent", "link_doctype", "link_name"],
		):
			if link.link_doctype == "User" and link.link_name == user:
				continue
			if link.link_doctype != "Contact" or link.link_name not in own_contacts:
				shared_addresses.add(link.parent)
	return frappe._dict(
		contacts=own_contacts,
		shared_contacts=candidates - own_contacts,
		addresses=addresses - shared_addresses,
		shared_addresses=shared_addresses,
	)


def _shared(owned: frappe._dict, doctype: str, name: str) -> bool:
	return (doctype == "Contact" and name in owned.shared_contacts) or (
		doctype == "Address" and name in owned.shared_addresses
	)


def _bound_rows(doctype: str, filter_by: str, user: str, fields: list[str]) -> Iterator:
	meta = frappe.get_meta(doctype)
	if filter_by not in ("owner", "name") and not meta.get_field(filter_by):
		return
	yield from _rows(doctype, filters={filter_by: user}, fields=fields)


def _value_for(df, anon: str):
	if df.unique or df.options == "Email":
		return anon
	if df.fieldtype in EMPTY_TYPES:
		return 0 if df.fieldtype in ("Int", "Float") else None
	return REDACTED


def _redact_fields(
	ref: dict, user: str, anon: str, owned: frappe._dict, shared: set[str] | None = None
) -> None:
	"""`shared` collects the digests of titles that a bound record shares with another record."""
	doctype = ref["doctype"]
	meta = frappe.get_meta(doctype)
	clear_fields = set(ref.get("clear_fields") or ())
	for field in sorted(clear_fields):
		definition = meta.get_field(field)
		if definition and definition.reqd:
			frappe.throw(
				_("Remove required field {0} from clear_fields.", context="platform_core.identity").format(
					f"{doctype}.{field}"
				)
			)
	fields = [f for f in ref["redact_fields"] if meta.get_field(f)]
	if not fields:
		return
	values = {f: None if f in clear_fields else _value_for(meta.get_field(f), anon) for f in fields}
	attachment_fields = [
		f for f in fields if values[f] is None and meta.get_field(f).fieldtype in ATTACH_TYPES
	]
	retained_attachment_fields = []
	if attachment_fields:
		retained_attachment_fields = [
			df.fieldname for df in meta.fields if df.fieldtype in ATTACH_TYPES and df.fieldname not in values
		]
	filter_by = ref.get("filter_by", "owner")
	redacted_fields = {*fields, filter_by}
	child_tables = _child_tables(ref, meta)
	child_fields = {table: set(values) for table, (_child, values) in child_tables.items()}
	name_copies = _name_copies(ref, meta)
	rows = [
		row for row in _bound_rows(doctype, filter_by, user, []) if not _shared(owned, doctype, row["name"])
	]
	for index, row in enumerate(rows):
		name = row["name"]
		# Recheck the binding on a current read before clearing a row found in an earlier snapshot.
		current = frappe.db.get_value(
			doctype,
			{filter_by: user, "name": name},
			["name", *attachment_fields, *retained_attachment_fields],
			as_dict=True,
			for_update=True,
		)
		if not current:
			continue
		# Read before the record and its history lose the title.
		person = _history_names(doctype, name, meta, shared) if name_copies else set()
		of_another = _names_another(doctype, name, meta)
		names_of = _link_names(doctype, meta)
		frappe.db.set_value(doctype, name, values, update_modified=False)
		_redact_version_fields(doctype, name, redacted_fields, child_fields)
		_redact_child_rows(doctype, name, child_tables)
		_redact_name_copies(name, name_copies, person, of_another, names_of)
		if attachment_fields:
			removed_urls = {current[field] for field in attachment_fields if current[field]}
			retained_urls = {current[field] for field in retained_attachment_fields}
			_delete_field_attachments(doctype, name, attachment_fields, removed_urls - retained_urls)
		if ref.get("rename") and doctype != "User" and name != anon:
			new_name = anon if index == 0 else f"{anon}-{index}"
			if not frappe.db.exists(doctype, new_name):
				frappe.rename_doc(doctype, name, new_name, force=True, show_alert=False)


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
		rows = _rows(
			child_doctype,
			filters={"parent": name, "parenttype": doctype, "parentfield": table},
			pluck="name",
			for_update=True,
		)
		for page in batched(rows, PAGE_SIZE, strict=False):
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
	for stored in _rows("Version", filters={"ref_doctype": doctype, "docname": name}, pluck="data"):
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


def _no_names(_link) -> frozenset[str]:
	return frozenset()


class _Composed(NamedTuple):
	"""The composed fields of one name copy: the separator of each field, and the test for another record.

	`holder` has the names of the record that the value's own link points to, when that is known. A
	composed value that starts with one of them and the separator belongs to that record (AJA-6786).
	"""

	separators: dict[str, str]
	of_another: Callable[[str], bool]
	names_of: Callable[[object], frozenset[str]] = _no_names
	holder: frozenset[str] = frozenset()

	def held_by(self, link) -> "_Composed":
		"""The same fields for a value whose record links to `link`."""
		return self._replace(holder=self.names_of(link))


def _names_person(field: str, field_value, person: set[str], composed: _Composed | None = None) -> bool:
	"""Tells whether the value of `field` names the person. Every name comparison goes through here.

	`person` holds the person's own names: no other record has them (`_history_names`). A value names the
	person when it is one of these names. In a composed field it also does when it is a name, the
	separator and other text (AJA-6587). The text before each separator is a candidate name, and the
	longest known candidate decides: the value "A for B for C" belongs to the record called "A for B", not
	to the one called "A". A name shared with another record, also a deleted one, is known as that
	record's name, so it is never cleaned. Nothing else matches: no free substring search and no other
	letter case, because a loose match would clean a namesake's records.

	The record that holds the value can link to another record (`composed.holder`). A composed value
	that starts with that record's name and the separator is that record's value, and it stays
	(AJA-6786). This comes first: the person can be called "A for B" while the value "A for B" is the
	valid title of the record called "A".
	"""
	if not isinstance(field_value, str):
		return False
	separator = composed.separators.get(field) if composed else None
	if separator and any(field_value.startswith(known + separator) for known in composed.holder - person):
		return False
	if field_value in person:
		return True
	if not separator:
		return False
	candidates = []
	position = field_value.find(separator)
	while position != -1:
		if position:
			candidates.append(field_value[:position])
		position = field_value.find(separator, position + 1)
	# Most values do not start with one of the person's names. They need no lookup.
	if person.isdisjoint(candidates):
		return False
	for candidate in reversed(candidates):
		if candidate in person:
			return True
		if composed.of_another(candidate):
			return False
	return False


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
		records = list(_rows(doctype, filters={link_field: name}, pluck="name", for_update=True))
		for page in batched(records, PAGE_SIZE, strict=False):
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
		found.update(_rows(doctype, filters={field: ("in", names)}, pluck="name"))
		if separator := separators.get(field):
			for alias in names:
				start = f"{_escape_like(alias + separator)}%"
				found.update(_rows(doctype, filters={field: ("like", start)}, pluck="name"))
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
	current = _rows(
		doctype,
		filters={link_field: name},
		fields=["parent", "parenttype", "parentfield"],
		for_update=True,
	)
	for page in batched(current, PAGE_SIZE, strict=False):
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
	for page in batched(sorted(names), PAGE_SIZE, strict=False):
		for row in _rows(doctype, filters={"name": ("in", page)}, fields=selected, for_update=True):
			held = composed.held_by(row[link_field])
			stale = {
				field: values[field] for field in fields if _names_person(field, row[field], person, held)
			}
			if stale:
				frappe.db.set_value(
					doctype, row["name"], _row_values(stale, row["name"]), update_modified=False
				)


def _table_fields(child_doctype: str) -> dict[str, list[str]]:
	"""Table fields that hold `child_doctype` rows, per parent DocType, from the standard and custom schema."""
	tables: dict[str, list[str]] = {}
	for row in chain(
		_rows(
			"DocField",
			filters={"fieldtype": "Table", "options": child_doctype, "parenttype": "DocType"},
			fields=["parent", "fieldname"],
		),
		_rows(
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
		for row in _rows(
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


def _delete_field_attachments(doctype: str, name: str, fields: list[str], urls: set[str]) -> None:
	reference = {"attached_to_doctype": doctype, "attached_to_name": name}
	for file_name in _rows(
		"File", filters={**reference, "attached_to_field": ("in", fields)}, pluck="name", for_update=True
	):
		_delete_personal_file(file_name)

	if urls:
		# Files attached to the document first may have no field even if a field uses their URL.
		for file_name in _rows(
			"File",
			filters={**reference, "attached_to_field": ("is", "not set"), "file_url": ("in", sorted(urls))},
			pluck="name",
			for_update=True,
		):
			_delete_personal_file(file_name)


def _redact_version_fields(
	doctype: str, name: str, fields: set[str], child_fields: dict[str, set[str]] | None = None
) -> None:
	"""Remove selected fields from Frappe's Version entries, regardless of author.

	Top-level fields leave `changed`. With `child_fields`, selected child fields also leave the row
	dictionaries in `added` and `removed`, and the field changes in `row_changed`. A malformed record
	stops the deletion, so the caller rolls back every write.
	"""
	rows = _rows(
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
			for child in _rows(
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
	for page in batched(names, PAGE_SIZE, strict=False):
		entries: dict[str, list] = {}
		for row in _rows(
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


def _delete_personal_file(name: str) -> None:
	fields = [
		"attached_to_doctype",
		"attached_to_name",
		"attached_to_field",
		"file_url",
		"file_name",
		"content_hash",
		"thumbnail_url",
		"modified",
	]
	file = frappe.db.get_value("File", name, fields, as_dict=True, for_update=True)
	if not file:
		return
	# delete_doc reads through the transaction snapshot. Retry if it would see an older attachment.
	if file != frappe.db.get_value("File", name, fields, as_dict=True):
		raise frappe.QueryDeadlockError("File changed before account deletion")
	if file.thumbnail_url:
		shared_thumbnail = {"thumbnail_url": file.thumbnail_url, "name": ("!=", name)}
		# Lock indexed, same-URL copies. Check older references with a different main URL without table locks.
		same_url = frappe.db.get_value(
			"File", {**shared_thumbnail, "file_url": file.file_url}, "name", for_update=True
		)
		if same_url or frappe.db.exists("File", shared_thumbnail):
			# Frappe can delete just the thumbnail of a shared file.
			frappe.db.set_value("File", name, "thumbnail_url", None, update_modified=False)
	frappe.delete_doc("File", name, force=True, delete_permanently=True)
	reference = {"reference_doctype": file.attached_to_doctype, "reference_name": file.attached_to_name}
	# Frappe File.on_trash schedules disk cleanup and writes the filename into the timeline.
	frappe.db.delete(
		"Comment", {**reference, "comment_type": "Attachment Removed", "content": file.file_name}
	)
	if not file.file_url or frappe.db.get_value(
		"File",
		{
			"attached_to_doctype": file.attached_to_doctype,
			"attached_to_name": file.attached_to_name,
			"file_url": file.file_url,
		},
		"name",
		for_update=True,
	):
		return
	# File.create_attachment_record quotes the URL. Comment sanitization can change the HTML quotes.
	url = quote(file.file_url, safe="/:")
	links = (f'href="{url}"', f"href='{url}'")
	for comment in _rows("Comment", filters={**reference, "comment_type": "Attachment"}, fields=["content"]):
		if comment.content and any(link in comment.content for link in links):
			frappe.db.delete("Comment", {"name": comment.name})


def _text_fields(doctype: str) -> list[str]:
	return [df.fieldname for df in frappe.get_meta(doctype).fields if df.fieldtype in TEXT_TYPES]


# Characters allowed in the local part of an address (RFC 5322 atext) plus the dot. An address preceded or
# followed by one of them is another address, for example `x.<address>`, `team'<address>` or `<address>.tr`.
_ADDRESS_CHARS = r"A-Za-z0-9!#$%&'*+/=?^_`{|}~.-"


def _address_pattern(address: str) -> re.Pattern:
	"""Merge review E3: only the exact address matches."""
	return re.compile(rf"(?<![{_ADDRESS_CHARS}]){re.escape(address)}(?![{_ADDRESS_CHARS}])", re.IGNORECASE)


def _same_address(value, user: str) -> bool:
	return isinstance(value, str) and parseaddr(value)[1].strip().lower() == user.lower()


def _replace_in_address_list(value, user: str, anon: str):
	"""Merge review 3: the list is read with e-mail header rules (`email.utils.getaddresses`), so a quoted
	name with a comma is one recipient. Only the matching recipient changes, name and address. The other
	recipients keep their exact text, spaces included.
	"""
	if not isinstance(value, str) or not value:
		return value
	parts = _split_recipients(value)
	changed = False
	for index, part in enumerate(parts):
		if part.strip() and any(_same_address(address, user) for _name, address in getaddresses([part])):
			lead = part[: len(part) - len(part.lstrip())]
			parts[index] = f"{lead}{anon}"
			changed = True
	return ",".join(parts) if changed else value


def _split_recipients(value: str) -> list[str]:
	"""Splits on commas outside quotes, comments and angle brackets. Each part keeps its own spacing."""
	parts, current, quoted, depth, angle, escaped = [], [], False, 0, False, False
	for char in value:
		if escaped:
			escaped = False
		elif char == "\\" and quoted:
			escaped = True
		elif char == '"' and depth == 0:
			quoted = not quoted
		elif not quoted and char == "(":
			depth += 1
		elif not quoted and char == ")" and depth:
			depth -= 1
		elif not quoted and depth == 0 and char == "<":
			angle = True
		elif not quoted and depth == 0 and char == ">":
			angle = False
		elif char == "," and not quoted and depth == 0 and not angle:
			parts.append("".join(current))
			current = []
			continue
		current.append(char)
	parts.append("".join(current))
	return parts


def _scrub(text, user: str, anon: str, full_name: str):
	if not isinstance(text, str) or not text:
		return text
	result = _address_pattern(user).sub(anon, text)
	if full_name and full_name != user:
		result = result.replace(full_name, REDACTED)
	return result


def _replace_in_bound_rows(ref: dict, user: str, anon: str, full_name: str) -> None:
	doctype = ref["doctype"]
	fields = _text_fields(doctype)
	if not fields:
		return
	filter_by = "owner" if ref.get("strict") else ref.get("filter_by", "owner")
	for row in _bound_rows(doctype, filter_by, user, fields):
		changed = {f: _scrub(row[f], user, anon, full_name) for f in fields}
		changed = {f: v for f, v in changed.items() if v != row[f]}
		if changed:
			frappe.db.set_value(doctype, row["name"], changed, update_modified=False)


def _extra_records(user: str, anon: str, full_name: str, owned: frappe._dict) -> None:
	"""Contract rule 4: records that the hooks do not cover, or cover only partly."""
	contacts = owned.contacts
	# The person's own Contacts, with their e-mail and phone rows.
	for name in contacts:
		frappe.db.delete("Contact Email", {"parent": name, "parenttype": "Contact"})
		frappe.db.delete("Contact Phone", {"parent": name, "parenttype": "Contact"})
		frappe.db.set_value(
			"Contact",
			name,
			{
				"first_name": REDACTED,
				"middle_name": None,
				"last_name": None,
				"full_name": REDACTED,
				"email_id": None,
				"phone": None,
				"mobile_no": None,
				"image": None,
				"user": None,
			},
			update_modified=False,
		)
	_clear_shared_contacts(owned.shared_contacts, user)
	for address in owned.addresses:
		_blank_address(address)
	# Shared addresses lose only the person's e-mail.
	for batch in batched(owned.shared_addresses, PAGE_SIZE, strict=False):
		for row in _rows("Address", filters={"name": ("in", batch)}, fields=["email_id"]):
			if _same_address(row.email_id, user):
				frappe.db.set_value("Address", row.name, "email_id", None, update_modified=False)

	# Activity Log: name and IP address.
	for row in chain(
		_rows("Activity Log", filters={"user": user}, fields=["subject", "full_name"]),
		_rows("Activity Log", filters={"owner": user}, fields=["subject", "full_name"]),
	):
		frappe.db.set_value(
			"Activity Log",
			row["name"],
			{
				"full_name": REDACTED,
				"ip_address": None,
				"subject": _scrub(row["subject"], user, anon, full_name),
			},
			update_modified=False,
		)

	# Version: old personal values of the user's own records and of records the user changed.
	for row in _rows(
		"Version",
		filters={"ref_doctype": ("in", ("User", "Contact")), "docname": ("in", [user, *contacts])},
		pluck="name",
	):
		frappe.db.set_value("Version", row, "data", json.dumps({"redacted": True}), update_modified=False)
	for row in _rows("Version", filters={"owner": user}, fields=["name", "data"]):
		scrubbed = _scrub(row["data"], user, anon, full_name)
		if scrubbed != row["data"]:
			frappe.db.set_value("Version", row["name"], "data", scrubbed, update_modified=False)

	# Personal files (merge review E3): files bound to the User record or to the person's own records
	# (Contact). Business attachments stay unless a selected attachment field binds them.
	files = set(
		_rows("File", filters={"attached_to_doctype": "User", "attached_to_name": user}, pluck="name")
	)
	if contacts:
		files |= set(
			_rows(
				"File",
				filters={"attached_to_doctype": "Contact", "attached_to_name": ("in", list(contacts))},
				pluck="name",
			)
		)
	for name in files:
		_delete_personal_file(name)
	frappe.db.set_value("User", user, {"user_image": None, "banner_image": None}, update_modified=False)

	# Communication and the e-mail queue.
	for row in _rows(
		"Communication",
		or_filters={
			"sender": user,
			"recipients": ("like", f"%{user}%"),
			"cc": ("like", f"%{user}%"),
			"bcc": ("like", f"%{user}%"),
		},
		fields=["name", "sender", "sender_full_name", "recipients", "cc", "bcc"],
	):
		values = {
			f: _replace_in_address_list(row[f], user, anon) for f in ("sender", "recipients", "cc", "bcc")
		}
		values = {f: v for f, v in values.items() if v != row[f]}
		if (row["sender"] or "").lower() == user.lower():
			values.update(sender_full_name=REDACTED, phone_no=None, content=REDACTED)
		if values:
			frappe.db.set_value("Communication", row["name"], values, update_modified=False)
	for row in _rows("Email Queue", filters={"sender": ("like", f"%{user}%")}, fields=["name", "sender"]):
		scrubbed = _replace_in_address_list(row["sender"], user, anon)
		if scrubbed != row["sender"]:
			frappe.db.set_value("Email Queue", row["name"], "sender", scrubbed, update_modified=False)
	for row in _rows("Email Queue Recipient", filters={"recipient": user}, pluck="name"):
		frappe.db.set_value("Email Queue Recipient", row, "recipient", anon, update_modified=False)

	# Two-factor keys, default values, social sign-in rows and extra e-mail rows.
	frappe.db.delete("DefaultValue", {"parent": user})
	for key in (f"{user}_otpsecret", f"{user}_otplogin"):
		frappe.db.delete("DefaultValue", {"defkey": key})
	frappe.db.delete("User Social Login", {"parent": user, "parenttype": "User"})
	frappe.db.delete("User Email", {"parent": user, "parenttype": "User"})

	# Last step: the person's own Contacts are named after the person, so they get anonymous names.
	# Earlier steps used the old names (Contact e-mail rows, Version and files).
	for index, name in enumerate(sorted(contacts)):
		new_name = anon if index == 0 else f"{anon}-{index}"
		if name != new_name and not frappe.db.exists("Contact", new_name):
			frappe.rename_doc("Contact", name, new_name, force=True, show_alert=False)


def _clear_shared_contacts(contacts: set[str], user: str) -> None:
	"""Removes only the deleted account's addresses from the shared contacts."""
	for batch in batched(contacts, PAGE_SIZE, strict=False):
		remaining = {}
		for row in _rows(
			"Contact Email",
			filters={"parent": ("in", batch), "parenttype": "Contact"},
			fields=["parent", "email_id"],
		):
			if _same_address(row.email_id, user):
				frappe.db.delete("Contact Email", {"name": row.name})
			else:
				remaining.setdefault(row.parent, row.email_id)
		for row in _rows("Contact", filters={"name": ("in", batch)}, fields=["user", "email_id"]):
			values = {}
			if row.user == user:
				values["user"] = None
			if _same_address(row.email_id, user):
				values["email_id"] = remaining.get(row.name)
			if values:
				frappe.db.set_value("Contact", row.name, values, update_modified=False)


def _blank_address(name: str) -> None:
	values = {
		field: REDACTED
		for field in ("address_title", "address_line1")
		if frappe.get_meta("Address").get_field(field)
	}
	for field in ("address_line2", "city", "county", "state", "pincode", "phone", "fax", "email_id"):
		if frappe.get_meta("Address").get_field(field):
			values[field] = None
	frappe.db.set_value("Address", name, values, update_modified=False)
