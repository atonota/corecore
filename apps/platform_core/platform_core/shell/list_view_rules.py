"""G-70: rules of per-user saved list views. Pure functions, no Frappe import.

A saved view is the panel's SavedView: an id, a label and a query with a search text,
one filter field and value, a sort field and a sort direction.
List fields come from the user's visible schema, built the way the panel builds its columns.
Contract: `contracts/platform_core-list-view.openapi.yaml`.
"""

import re
from dataclasses import dataclass, field

FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,139}$")
VIEW_ID = re.compile(r"^[A-Za-z0-9]{1,140}$")
MAX_LABEL = 80
MAX_TEXT = 200
MAX_VIEWS = 50
DIRECTIONS = ("asc", "desc")
VIEW_KEYS = {"id", "label", "query"}
DEFAULT_QUERY = {"search": "", "sort": "name", "direction": "asc", "filter": "", "value": ""}


class SavedViewError(ValueError):
	"""The view breaks the contract. `code` names the part."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


@dataclass(frozen=True)
class ListFields:
	sortable: set[str]
	filterable: set[str]
	# Allowed values of Select filter fields.
	choices: dict[str, set[str]] = field(default_factory=dict)


def list_fields(schema: dict) -> ListFields:
	"""Return the list fields of a visible schema: "name", the title field and in_list_view fields."""
	sortable = {"name"}
	filterable = set()
	choices = {}
	title_field = schema.get("title_field")
	for source in schema.get("fields") or []:
		name = source.get("fieldname")
		if (
			not isinstance(name, str)
			or not FIELD_NAME.fullmatch(name)
			or source.get("hidden")
			or source.get("fieldtype") == "Password"
			or (not source.get("in_list_view") and name != title_field)
		):
			continue
		sortable.add(name)
		if name != "name" and source.get("in_standard_filter"):
			filterable.add(name)
			if source.get("fieldtype") == "Select" and isinstance(source.get("choices"), list):
				choices[name] = {
					option["value"]
					for option in source["choices"]
					if isinstance(option, dict) and "value" in option
				}
	return ListFields(sortable=sortable, filterable=filterable, choices=choices)


def _text(text: object, code: str, limit: int) -> str:
	if not isinstance(text, str) or len(text) > limit:
		raise SavedViewError(code)
	return text


def _query(query: object, fields: ListFields) -> dict:
	if not isinstance(query, dict) or set(query) - set(DEFAULT_QUERY):
		raise SavedViewError("query")
	merged = {**DEFAULT_QUERY, **query}
	search = _text(merged["search"], "search", MAX_TEXT)
	sort = merged["sort"]
	if not isinstance(sort, str) or sort not in fields.sortable:
		raise SavedViewError("sort")
	direction = merged["direction"]
	if direction not in DIRECTIONS:
		raise SavedViewError("direction")
	filter_field = _text(merged["filter"], "filter", 140)
	filter_value = _text(merged["value"], "value", MAX_TEXT)
	if filter_field and filter_field not in fields.filterable:
		raise SavedViewError("filter")
	if filter_value and (
		not filter_field
		or (filter_field in fields.choices and filter_value not in fields.choices[filter_field])
	):
		raise SavedViewError("value")
	return {
		"search": search,
		"sort": sort,
		"direction": direction,
		"filter": filter_field,
		"value": filter_value,
	}


def normalize_view(view: object, fields: ListFields) -> dict:
	"""Check a view sent by the panel and return it in the stored shape. The id is None for a new view."""
	if not isinstance(view, dict) or set(view) - VIEW_KEYS or not {"label", "query"} <= set(view):
		raise SavedViewError("fields")
	view_id = view.get("id")
	if view_id is not None and (not isinstance(view_id, str) or not VIEW_ID.fullmatch(view_id)):
		raise SavedViewError("id")
	label = view["label"].strip() if isinstance(view["label"], str) else None
	if not label or len(label) > MAX_LABEL:
		raise SavedViewError("label")
	return {"id": view_id, "label": label, "query": _query(view["query"], fields)}


def sanitize_view(view: dict, fields: ListFields) -> dict:
	"""Reset the parts of a stored view whose field is no longer a list field for this user."""
	query = dict(view["query"])
	if query["sort"] not in fields.sortable:
		query["sort"] = DEFAULT_QUERY["sort"]
	if query["filter"] and (
		query["filter"] not in fields.filterable
		or (
			query["value"]
			and query["filter"] in fields.choices
			and query["value"] not in fields.choices[query["filter"]]
		)
	):
		query["filter"] = query["value"] = ""
	return {"id": view["id"], "label": view["label"], "query": query}
