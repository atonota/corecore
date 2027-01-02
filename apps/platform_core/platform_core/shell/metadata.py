"""Effective metadata for the current tenant user."""

from collections import Counter

import frappe
from frappe.model import NO_VALUE_FIELDS
from frappe.permissions import has_permission, is_system_user

from platform_core.label_fallbacks import LabelFallbacks
from platform_core.shell import layout_preferences
from platform_core.shell.cache import permission_version
from platform_core.shell.catalog import CATALOG_VERSION, FIELD_COMPONENTS
from platform_core.shell.field_purpose import (
	DISPLAY_PURPOSE,
	FieldPurposeGuard,
	field_purpose_guard,
)
from platform_core.shell.metadata_policy import MetadataPolicy, load_metadata_policy, verified_mobile_request
from platform_core.shell.schema_version import schema_version
from platform_core.shell.serialization import digest, project_meta
from platform_core.shell.session_locale import IdentityViewMasker, label_translator

TABLE_FIELD_TYPES = {"Table", "Table MultiSelect"}


def _default_purpose_guard() -> FieldPurposeGuard:
	return field_purpose_guard(
		config_reader=lambda: (getattr(frappe, "conf", None) or {}).get("shell_field_purposes")
	)


def get_doctype(
	doctype: str,
	user: str,
	*,
	surface: str = "web",
	purpose: str = DISPLAY_PURPOSE,
	purpose_guard: FieldPurposeGuard | None = None,
) -> dict:
	"""Authorize the current user before returning the parent and visible child schemas."""
	if not user or user == "Guest" or user != frappe.session.user:
		frappe.throw(
			frappe._("You cannot read this DocType.", context="shell.metadata"), frappe.PermissionError
		)
	if not isinstance(doctype, str) or not doctype.strip() or len(doctype) > 140:
		frappe.throw(
			frappe._("A valid DocType name is required.", context="shell.metadata"), frappe.ValidationError
		)
	if surface not in {"web", "mobile"}:
		frappe.throw(
			frappe._("A valid metadata surface is required.", context="shell.metadata"),
			frappe.ValidationError,
		)
	guard = purpose_guard or _default_purpose_guard()
	guard.validate_purpose(purpose)

	mobile = verified_mobile_request(user)
	mobile_requested = surface == "mobile" or getattr(frappe.local, "mobile_identity", None) is not None
	limited = mobile or not is_system_user(user)
	policy = load_metadata_policy()
	canonical_name = frappe.db.exists("DocType", doctype, cache=True)
	meta = frappe.get_meta(canonical_name) if canonical_name else None
	if (
		meta is None
		or meta.istable
		or not has_permission(meta.name, "read", user=user, print_logs=False)
		or (mobile_requested and not mobile)
		or policy.purpose_errors
		or (limited and policy.errors)
		or (mobile and (policy.mobile_errors or not policy.allows_mobile(meta.name)))
	):
		message = frappe._("You cannot read this DocType.", context="shell.metadata")
		frappe.msgprint(message, indicator="red")
		raise frappe.PermissionError(message)

	raw = meta.as_dict()
	schema = visible_schema(
		meta,
		raw,
		user,
		policy,
		limited=limited,
		mobile=mobile,
		purpose=purpose,
		purpose_guard=guard,
	)
	parent_readable = {field["fieldname"] for field in schema["fields"]}
	child_tables = {}
	for field in schema["fields"]:
		child_name = field.get("options")
		if field["fieldtype"] not in TABLE_FIELD_TYPES or not child_name or child_name in child_tables:
			continue
		child = frappe.get_meta(child_name)
		if child.istable:
			child_raw = child.as_dict()
			child_tables[child.name] = visible_schema(
				child,
				child_raw,
				user,
				policy,
				parenttype=meta.name,
				parent_readable=parent_readable,
				limited=limited,
				mobile=mobile,
				purpose=purpose,
				purpose_guard=guard,
			)

	projection = {"schema": schema, "child_tables": child_tables}
	return {
		**projection,
		"meta_hash": digest(projection),
		"catalog_version": CATALOG_VERSION,
		"mobile_cache_allowed": mobile,
		"perm_version": digest([permission_version(), sorted(frappe.get_roles(user))]),
		"layout": layout_preferences.resolve_layout(
			schema["fields"], saved_layout(meta.name), schema_version(meta)
		),
	}


def saved_layout(doctype: str):
	"""The session user's saved form layout (CC-P750), from Frappe's own `User Settings` store."""
	# Imported here: the bench-free tests replace `frappe` with a stub that has no `model.utils`.
	from frappe.model.utils.user_settings import get_user_settings

	settings = frappe.parse_json(get_user_settings(doctype) or "{}")
	return settings.get(layout_preferences.SETTINGS_KEY) if isinstance(settings, dict) else None


def shared_schema(payload: dict) -> dict:
	"""Convert authorized metadata to the fixed-key definition object.

	Field order follows the DocType. Hidden fields, such as system fields, never appear.
	`schema_version` names the stored field definition. The form sends it back with a save (CC-85).
	`reqd` is the required flag, and `read_only` is true when the user may not write the field.
	"""
	schema = payload["schema"]
	return {
		"doctype": schema["name"],
		"schema_version": schema_version(frappe.get_meta(schema["name"])),
		"fields": [
			{
				"fieldname": field["fieldname"],
				"fieldtype": field["fieldtype"],
				"label": field.get("label") or "",
				# Validation and permission of the field for this user (CC-P755).
				"reqd": bool(field.get("reqd")),
				"read_only": bool(field.get("read_only")),
			}
			for field in schema["fields"]
			if not field.get("hidden")
		],
	}


def check_required(payload: dict, values: dict) -> dict:
	"""Check the required flag of each visible field against the form values (CC-79).

	The required flag comes from the authorized DocType definition. A missing value, None and
	text that holds only spaces count as empty. Nothing is saved. Hidden fields, layout fields and
	child tables are not checked, because the form cannot fill them.
	"""
	schema = payload["schema"]
	errors = []
	for field in schema["fields"]:
		fieldtype = field["fieldtype"]
		if (
			not field.get("reqd")
			or field.get("hidden")
			or fieldtype in TABLE_FIELD_TYPES
			or fieldtype in NO_VALUE_FIELDS
		):
			continue
		field_value = values.get(field["fieldname"])
		if field_value is None or (isinstance(field_value, str) and not field_value.strip()):
			label = field.get("label") or field["fieldname"]
			errors.append(
				{
					"fieldname": field["fieldname"],
					"label": label,
					"message": frappe._("{0} is required.", context="shell.metadata").format(label),
				}
			)
	return {"doctype": schema["name"], "valid": not errors, "errors": errors}


def compact_metadata(payload: dict) -> dict:
	"""Keep the DocType identity without exposing an incomplete form."""
	schema = payload["schema"]
	projection = {
		"schema": {
			"name": schema["name"],
			"module": schema["module"],
			"fields": [],
			"title_field": None,
			"search_fields": "",
			"sort_field": None,
			"sensitivity": schema["sensitivity"],
		},
		"child_tables": {},
	}
	return {
		**projection,
		"meta_hash": digest(projection),
		"catalog_version": payload["catalog_version"],
		"mobile_cache_allowed": False,
		"perm_version": payload["perm_version"],
		"truncated": True,
	}


def visible_schema(
	meta,
	raw: dict,
	user: str,
	policy: MetadataPolicy,
	*,
	parenttype: str | None = None,
	parent_readable: set[str] | None = None,
	limited: bool = True,
	mobile: bool = False,
	purpose: str = DISPLAY_PURPOSE,
	purpose_guard: FieldPurposeGuard | None = None,
) -> dict:
	"""Project fields for the session user, whose permissions Frappe uses for masks."""
	if user != frappe.session.user:
		frappe.throw(
			frappe._("You cannot read this DocType.", context="shell.metadata"), frappe.PermissionError
		)
	guard = purpose_guard or _default_purpose_guard()
	readable, restricted = shown_fieldnames(
		meta,
		user,
		policy,
		parenttype=parenttype,
		limited=limited,
		mobile=mobile,
		purpose=purpose,
		purpose_guard=guard,
	)
	restricted_doctype = meta.name in policy.restricted_doctypes
	writable = writable_fieldnames(meta, user, readable, parenttype=parenttype)
	schema = project_meta(raw, readable, writable, parent_readable=parent_readable)
	schema["sensitivity"] = "restricted" if restricted_doctype else "standard"
	misses = Counter()
	translate = label_translator(user, misses=misses)
	for field in schema["fields"]:
		field["component"] = FIELD_COMPONENTS.get(field["fieldtype"])
		field["sensitivity"] = "restricted" if field["fieldname"] in restricted else "standard"
		# Frappe's own label for a field without one: the field name in title case (CC-159).
		source_title = field["fieldname"].replace("_", " ").title()
		for key in ("label", "description"):
			if field.get(key):
				field[key] = translate(
					field[key],
					context=meta.name,
					is_label=key == "label",
					fallback_title=source_title if key == "label" else "",
				)
		options = field.get("options")
		if field["fieldtype"] == "Select" and isinstance(options, str):
			field["choices"] = [
				{"value": option, "label": translate(option, context=meta.name)}
				for option in options.split("\n")
			]
		if field["component"] is None:
			field.pop("options", None)
			field.pop("default", None)
	for language, count in misses.items():
		LabelFallbacks(getattr(frappe, "cache", None)).record(language, meta.name, count)
	return schema


def shown_fieldnames(
	meta,
	user: str,
	policy: MetadataPolicy,
	*,
	parenttype: str | None = None,
	limited: bool = True,
	mobile: bool = False,
	purpose: str = DISPLAY_PURPOSE,
	purpose_guard: FieldPurposeGuard | None = None,
) -> tuple[set[str], set[str]]:
	"""Return the field names the user may see and the restricted field names of the DocType.

	This is the one permitted field source. The form, list, export and AI schemas read from it.
	"""
	guard = purpose_guard or _default_purpose_guard()
	readable = permitted_fields(meta, user, "read", parenttype=parenttype)
	restricted_doctype = meta.name in policy.restricted_doctypes
	restricted = {
		field.fieldname
		for field in meta.fields
		if restricted_doctype
		or field.fieldtype == "Password"
		or int(field.permlevel or 0) > 0
		or getattr(field, "mask", None)
	}
	restricted |= policy.restricted_fields.get(meta.name, set())
	if limited:
		readable -= restricted
	if mobile:
		readable -= {
			field.fieldname
			for field in meta.fields
			if field.fieldtype in TABLE_FIELD_TYPES and not policy.allows_mobile(field.options)
		}
	return guard.permitted_fieldnames(meta, readable, purpose), restricted


def user_shown_fieldnames(meta, user: str, *, parenttype: str | None = None) -> set[str]:
	"""Return the field names that the web metadata shows the user for this DocType (CC-P718).

	Other schemas, such as the AI schema, use this set, so a field hidden from a role stays
	hidden everywhere. An invalid site policy shows no field, as the metadata endpoint does.
	A child table has no permission of its own, so its fields need the parent DocType.
	"""
	if not user or user == "Guest":
		return set()
	policy = load_metadata_policy()
	limited = not is_system_user(user)
	if policy.purpose_errors or (limited and policy.errors):
		return set()
	readable, _restricted = shown_fieldnames(meta, user, policy, parenttype=parenttype, limited=limited)
	return readable


def writable_fieldnames(meta, user: str, readable: set[str], *, parenttype: str | None = None) -> set[str]:
	"""Return the shown fields the user may also write. A masked or read-only field is not written."""
	writable = permitted_fields(meta, user, "write", parenttype=parenttype)
	writable -= {field.fieldname for field in meta.fields if field.get("read_only") in (True, 1, "1")}
	writable -= {item.fieldname for item in meta.get_masked_fields(parenttype)}
	writable -= IdentityViewMasker().masked_fields_for_view(meta.name, writable, user)
	return writable & readable


def user_writable_fieldnames(meta, user: str, *, parenttype: str | None = None) -> set[str]:
	"""Return the fields that the web metadata marks writable for the user (CC-P756).

	The table import and the bulk import read this set, so a field the metadata hides or
	shows read-only is not imported either.
	"""
	shown = user_shown_fieldnames(meta, user, parenttype=parenttype)
	return writable_fieldnames(meta, user, shown, parenttype=parenttype)


def user_secret_fieldnames(meta, user: str, *, parenttype: str | None = None) -> set[str]:
	"""Return the `Password` fields that a system user's role may read.

	No metadata shows them, and a website user never learns of them. The AI schema names them
	as secret, without a value, so the AI does not ask the user for one.
	"""
	if not is_system_user(user):
		return set()
	permitted = permitted_fields(meta, user, "read", parenttype=parenttype)
	return {field.fieldname for field in meta.fields if field.fieldtype == "Password"} & permitted


def parents_showing_table(child_doctype: str, user: str) -> list[str]:
	"""Return the DocTypes that show the user a table of `child_doctype`.

	A child table takes its field permissions from its parent. A parent closed to the user, or one
	that hides the table from the user's role, does not open the rows.
	"""
	table_field = {"fieldtype": ["in", sorted(TABLE_FIELD_TYPES)], "options": child_doctype}
	# list-limit: a child table has a few parents, and a cut list would hide readable fields.
	candidates = set(frappe.get_all("DocField", filters=table_field, pluck="parent"))
	# list-limit: the same reason as above, for tables added on the site.
	candidates.update(frappe.get_all("Custom Field", filters=table_field, pluck="dt"))
	parents = []
	for parenttype in sorted(candidates):
		if not has_permission(parenttype, "read", user=user, print_logs=False):
			continue
		parent_meta = frappe.get_meta(parenttype)
		shown = user_shown_fieldnames(parent_meta, user)
		if any(
			field.options == child_doctype and field.fieldname in shown
			for field in parent_meta.get_table_fields()
		):
			parents.append(parenttype)
	return parents


def permitted_fields(meta, user: str, permission_type: str, *, parenttype: str | None = None) -> set[str]:
	"""Include structural fields at the levels Frappe permits."""
	if user == "Administrator":
		return {field.fieldname for field in meta.fields}
	names = set(
		meta.get_permitted_fieldnames(parenttype=parenttype, user=user, permission_type=permission_type)
	)
	levels = set(meta.get_permlevel_access(permission_type=permission_type, parenttype=parenttype, user=user))
	if permission_type == "read":
		levels.update(int(field.permlevel or 0) for field in meta.fields if field.fieldname in names)
	names.update(
		field.fieldname
		for field in meta.fields
		if field.fieldtype in NO_VALUE_FIELDS and int(field.permlevel or 0) in levels
	)
	return names
