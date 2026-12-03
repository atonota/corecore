"""G-70: store and read one user's saved list views. The rules are in `list_view_rules`.

Callers pass the session user. The DocType check reuses the shell metadata read:
a user who cannot read the DocType gets PermissionError, and the list fields come
from the same visible schema the panel builds its columns from.
"""

import frappe

from platform_core.shell.list_view_rules import (
	MAX_VIEWS,
	VIEW_ID,
	ListFields,
	SavedViewError,
	list_fields,
	normalize_view,
	sanitize_view,
)
from platform_core.shell.metadata import get_doctype

DOCTYPE = "PLT Saved List View"
COLUMNS = {
	"label": "label",
	"search": "search",
	"filter_field": "filter",
	"filter_value": "value",
	"sort_field": "sort",
	"sort_direction": "direction",
}


def _invalid() -> None:
	frappe.throw(
		frappe._("The saved list view is not valid.", context="shell.list_view"),
		frappe.ValidationError,
	)


def _missing() -> None:
	frappe.throw(
		frappe._("The saved list view was not found.", context="shell.list_view"),
		frappe.DoesNotExistError,
	)


def _readable_fields(user: str, doctype: str) -> tuple[str, ListFields]:
	"""Check that the user may read the DocType. Return its canonical name and list fields."""
	schema = get_doctype(doctype, user)["schema"]
	return schema["name"], list_fields(schema)


def _views(user: str, doctype: str, fields: ListFields) -> list[dict]:
	rows = frappe.get_all(
		DOCTYPE,
		filters={"user": user, "reference_doctype": doctype},
		fields=["name", *COLUMNS],
		order_by="label asc, creation asc",
		limit=MAX_VIEWS,
	)
	return [
		sanitize_view(
			{
				"id": row.name,
				"label": row.label,
				"query": {key: row.get(column) or "" for column, key in COLUMNS.items() if key != "label"},
			},
			fields,
		)
		for row in rows
	]


def _owned(user: str, doctype: str, view_id: str) -> str:
	"""Return the id of the user's own view, or answer 404. Another user's view is not found."""
	owner = frappe.db.get_value(
		DOCTYPE, view_id, ["user", "reference_doctype"], as_dict=True, for_update=True
	)
	if not owner or owner.user != user or owner.reference_doctype != doctype:
		_missing()
	return view_id


def get_views(user: str, doctype: str) -> dict:
	doctype, fields = _readable_fields(user, doctype)
	return {"views": _views(user, doctype, fields)}


def save_view(user: str, doctype: str, view: dict) -> dict:
	doctype, fields = _readable_fields(user, doctype)
	try:
		checked = normalize_view(view, fields)
	except SavedViewError:
		_invalid()
	query = checked["query"]
	values = {
		"label": checked["label"],
		"search": query["search"],
		"filter_field": query["filter"],
		"filter_value": query["value"],
		"sort_field": query["sort"],
		"sort_direction": query["direction"],
	}
	if checked["id"]:
		frappe.db.set_value(DOCTYPE, _owned(user, doctype, checked["id"]), values)
	else:
		# Lock the user's row so two parallel saves cannot both pass the limit.
		frappe.db.get_value("User", user, "name", for_update=True)
		if frappe.db.count(DOCTYPE, {"user": user, "reference_doctype": doctype}) >= MAX_VIEWS:
			_invalid()
		record = frappe.new_doc(DOCTYPE)
		record.update({"user": user, "reference_doctype": doctype, **values})
		# ignore-permissions: the API checked the session and the DocType. Users have no direct permission.
		record.insert(ignore_permissions=True)
	return {"views": _views(user, doctype, fields)}


def delete_view(user: str, doctype: str, view_id: object) -> dict:
	doctype, fields = _readable_fields(user, doctype)
	if not isinstance(view_id, str) or not VIEW_ID.fullmatch(view_id):
		_invalid()
	frappe.db.delete(DOCTYPE, {"name": _owned(user, doctype, view_id)})
	return {"views": _views(user, doctype, fields)}


def delete_user_views(user, method=None):
	"""Remove the user's saved views before Frappe checks links to the user."""
	frappe.db.delete(DOCTYPE, {"user": user.name})
