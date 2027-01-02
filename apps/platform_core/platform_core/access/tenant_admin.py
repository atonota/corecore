"""G-62: the “Tenant Admin” role manages the roles and permissions of its own site.

The role has no desk access, so its holders stay Website Users like every panel user.
A tenant is its own Frappe site: the role, the session and every record live on that site only.

The holder can neither give nor change the “System Manager” and “Administrator” roles.
The guards below run for every caller without one of those two roles, not only for this role.
The holder gives permission rows only on business types (`grantable_type`). Framework and
platform types stay closed: a script, sign-in, token or settings type would carry the holder
to System Manager power. The holder gives only plain roles (`grantable_role`): a desk role or
“Script Manager” would make its users System Users and lift the panel's method list.

Frappe reads the permissions of “Custom DocPerm” only from its own definition, so a role
cannot get a stored permission row on it. The holder changes permission rows through the
three permission row functions at the end of this file instead.

Known limit: an Access Rule on a type governs the whole type (decision note 0006).
A System Manager without a rule on that type then loses role access to its records.
The engine warns about such roles when the rule is saved.
"""

import frappe
from frappe import _
from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
from frappe.core.doctype.doctype.doctype import validate_permissions_for_doctype
from frappe.core.doctype.role.role import STANDARD_ROLES
from frappe.modules.utils import get_module_app
from frappe.permissions import add_permission, rights, setup_custom_perms
from frappe.utils import cint

from platform_core.access import rules

ROLE = "Tenant Admin"
PROTECTED_ROLES = frozenset({"Administrator", "System Manager"})

_FULL = ("read", "write", "create", "delete", "report", "export")
# The level 0 permissions the role gets. “User” is read only: the panel's explanation form
# asks about user records, and a user permission points to a user.
GRANTS = {
	"Role": _FULL,
	"Role Profile": _FULL,
	"User Permission": _FULL,
	rules.RULE_DOCTYPE: _FULL,
	"User": ("read", "report"),
	# AJA-947: the AI providers page of the panel. The admin reads and edits, never deletes.
	"PLT AI Provider": ("read", "write", "create"),
	"PLT AI Account": ("read", "write", "create"),
	"PLT AI API": ("read", "write", "create"),
	# G-97 (AJA-2516): the panel's customization page. `guard_custom_field` narrows these rights.
	# “Property Setter” gets no right: only `platform_core.access.customization` writes it.
	"Custom Field": ("read", "write", "create", "delete", "report"),
	# AJA-2633: read only. Frappe lets only a “Workspace Manager” write a shared workspace, and
	# the role does not get that role. `guard_workspace` stays as the second line.
	"Workspace": ("read",),
	# G-138 (AJA-6425): the admin owns the tenant help content. The “PLT Help Topic” controller
	# refuses the application layer to every user without the System Manager role.
	"PLT Help Topic": ("read", "write", "create", "delete"),
}
# Higher level permissions. The role list of a profile is at level 1.
# The credential of an API is at level 1. The admin writes it and never reads it back.
LEVEL_GRANTS = {("Role Profile", 1): ("read", "write"), ("PLT AI API", 1): ("write",)}
# Rights an earlier version gave and a later decision took back. The setup step turns them off.
# AJA-2633: the first version of G-97 let the role write a workspace.
WITHDRAWN = {("Workspace", 0): ("write",)}
# Types of these applications hold scripts, sign-in, tokens, settings and the platform's own
# records. Their permission rows are written by a System Manager only.
CLOSED_APPS = frozenset({"frappe", "platform_core"})
# Only the platform operator gives a reseller role (G-169).
RESELLER_ROLES = frozenset({"Reseller Admin", "Reseller Assistant"})
# press_tr opens this role on the Press site. Only Administrator gives it (AJA-421).
# The name is written here: platform_core does not import press_tr.
RECOVERY_REVIEWER_ROLE = "Recovery Reviewer"
SUPPORT_SESSION_ROLE = "PLT Support Session"
# The holder cannot change these roles, give them to anyone or give them permission rows.
CLOSED_ROLES = (
	frozenset(STANDARD_ROLES)
	| {ROLE, RECOVERY_REVIEWER_ROLE, SUPPORT_SESSION_ROLE}
	| RESELLER_ROLES
)


def ensure_permissions() -> None:
	"""Gives the role its permission rows. Runs after the setup step. Without the role it does nothing."""
	if not frappe.db.exists("Role", ROLE):
		return
	grants = {(doctype, 0): ptypes for doctype, ptypes in GRANTS.items()} | LEVEL_GRANTS
	for (doctype, level), ptypes in grants.items():
		if not frappe.db.exists("DocType", doctype):
			continue
		# The standard rows are copied first, so the other roles keep their permission.
		setup_custom_perms(doctype)
		row = {"parent": doctype, "role": ROLE, "permlevel": level, "if_owner": 0}
		if not frappe.db.exists("Custom DocPerm", row):
			add_permission(doctype, ROLE, level, ptypes[0])
		# Installation reads its own permission row (exception to G-3).
		name = frappe.db.get_value("Custom DocPerm", row)
		missing = {ptype: 1 for ptype in ptypes if not frappe.db.get_value("Custom DocPerm", name, ptype)}
		# Frappe turns read on in every new row. A grant without read keeps it off (AJA-1024).
		if "read" not in ptypes and frappe.db.get_value("Custom DocPerm", name, "read"):
			missing["read"] = 0
		for ptype in WITHDRAWN.get((doctype, level), ()):  # Installation reads its own row (G-3).
			if frappe.db.get_value("Custom DocPerm", name, ptype):
				missing[ptype] = 0
		if missing:
			# The row without “if owner” gets the rights. Each migrate gives back a removed right.
			update_custom_docperm(name, missing)
	frappe.clear_cache()


def _has_password(meta) -> bool:
	"""A password field of the type or of one of its child tables."""
	for field in meta.fields:
		if field.fieldtype == "Password":
			return True
		if field.fieldtype in frappe.model.table_fields and field.options:
			if any(child.fieldtype == "Password" for child in frappe.get_meta(field.options).fields):
				return True
	return False


def grantable_type(doctype: str) -> bool:
	"""A business type: not single, without a password field and outside the closed applications.

	A type a System Manager made on the site (`custom`) belongs to no application and is open.
	Any other type belongs to the application of its module. The dock placement of a module
	(`Module Def.app_name`) is not used: it only says where a custom module is shown.
	"""
	if not doctype or not frappe.db.exists("DocType", doctype):
		return False
	meta = frappe.get_meta(doctype)
	if meta.istable or meta.issingle or _has_password(meta):
		return False
	if meta.custom:
		return True
	try:
		app = get_module_app(meta.module)
	except frappe.DoesNotExistError:
		return False
	return app not in CLOSED_APPS


def grantable_role(role: str) -> bool:
	"""A plain role: not a standard role, not this role and without desk access."""
	if not role or role in CLOSED_ROLES:
		return False
	# The role list is system data (exception to G-3).
	return not frappe.db.get_value("Role", role, "desk_access")


# --- guards ---


def _trusted() -> bool:
	"""Installation, migration and the two protected roles are not limited."""
	flags = frappe.flags
	# The copy of the standard rows below is the framework's own step, not the caller's change.
	if flags.platform_copying_perms:
		return True
	if flags.in_install or flags.in_migrate or flags.in_patch or flags.in_setup_wizard:
		return True
	user = frappe.session.user
	return user == "Administrator" or "System Manager" in frappe.get_roles(user)


def _deny(message: str) -> None:
	frappe.throw(message, frappe.PermissionError, title=_("Not permitted"))


def _protected_message() -> str:
	return _("Only a System Manager can give or change the System Manager and Administrator roles.")


def _role_message(role: str) -> str:
	return _("Only a System Manager can give or change the role {0}.").format(role)


def _before(doc):
	"""The stored version of the record, or `None` for a new record."""
	if doc.is_new():
		return None
	return doc.get_doc_before_save() or frappe.get_doc(doc.doctype, doc.name)


def _child_roles(doc) -> set[str]:
	return {row.role for row in doc.get("roles") or []}


def guard_role(doc, method=None, *args, **kwargs) -> None:
	"""Only a plain role is made, changed, renamed or deleted. A role does not get desk access.

	A desk role is not plain. Turning its desk access or 2FA off, or disabling it, would hit
	every user of the role, a System Manager too.
	"""
	if _trusted():
		return
	# `before_rename` passes the old and the new name.
	names = {doc.name, doc.get("role_name"), *(arg for arg in args if isinstance(arg, str))}
	if names & PROTECTED_ROLES:
		_deny(_protected_message())
	for name in sorted(names & CLOSED_ROLES):
		_deny(_role_message(name))
	before = _before(doc)
	if before is not None and before.desk_access:
		_deny(_role_message(before.name))
	if method == "before_validate" and doc.desk_access:
		_deny(_("Only a System Manager can give a role desk access."))


def guard_role_profile(doc, method=None, *args, **kwargs) -> None:
	"""A profile holds only plain roles. A profile that held another role is left alone."""
	if _trusted():
		return
	roles = _child_roles(doc)
	before = _before(doc)
	if before is not None:
		roles |= _child_roles(before)
	if roles & PROTECTED_ROLES:
		_deny(_protected_message())
	for role in sorted(roles):
		if not grantable_role(role):
			_deny(_role_message(role))


def guard_custom_docperm(doc, method=None, *args, **kwargs) -> None:
	"""Only rows of a business type for a role outside the standard roles change."""
	if getattr(frappe.flags, "in_fixtures", False) and method == "before_insert" and doc.parent:
		copy_standard_rows(doc.parent)
	if _trusted():
		return
	before = _before(doc)
	for row in (doc, before):
		if row is None:
			continue
		if row.role in PROTECTED_ROLES:
			_deny(_protected_message())
		if row.role in CLOSED_ROLES:
			_deny(_role_message(row.role))
		if not grantable_type(row.parent):
			_deny(_("Only a System Manager can change the permissions of {0}.").format(row.parent))
	if method == "before_insert" and doc.parent:
		copy_standard_rows(doc.parent)


def copy_standard_rows(doctype: str) -> None:
	"""The first stored row replaces the standard rows of the type. Copy them first,
	so the other roles keep their permission, as the role permission page does."""
	if frappe.flags.platform_copying_perms:
		return
	frappe.flags.platform_copying_perms = True
	try:
		setup_custom_perms(doctype)
	finally:
		frappe.flags.platform_copying_perms = False


def guard_user_permission(doc, method=None, *args, **kwargs) -> None:
	"""The records of a System Manager or the Administrator are not narrowed."""
	if _trusted():
		return
	users = {doc.user}
	before = _before(doc)
	if before is not None:
		users.add(before.user)
	for user in users:
		if user == "Administrator" or set(frappe.get_roles(user)) & PROTECTED_ROLES:
			_deny(_protected_message())


def guard_access_rule(doc, method=None, *args, **kwargs) -> None:
	"""An access rule of a protected role is not written, changed or deleted."""
	if _trusted():
		return
	before = _before(doc)
	if doc.role in PROTECTED_ROLES or (before is not None and before.role in PROTECTED_ROLES):
		_deny(_protected_message())


def guard_user(doc, method=None, *args, **kwargs) -> None:
	"""A protected role is not added or removed. Only a plain role is added to a user."""
	if _trusted():
		return
	before = _before(doc)
	old = _child_roles(before) if before is not None else set()
	new = _child_roles(doc)
	if (old ^ new) & PROTECTED_ROLES:
		_deny(_protected_message())
	for role in sorted(new - old):
		if not grantable_role(role):
			_deny(_role_message(role))
	for role in sorted((old - new) & CLOSED_ROLES):
		_deny(_role_message(role))
	if before is not None and doc.name == "Administrator":
		_deny(_protected_message())


# --- customization (G-97) ---

# Field types a tenant adds. A type that holds a secret, runs code or markup, opens a child table,
# points to any type or holds a file is not on the list.
CUSTOM_FIELD_TYPES = frozenset(
	{
		"Data",
		"Small Text",
		"Text",
		"Long Text",
		"Int",
		"Float",
		"Currency",
		"Percent",
		"Check",
		"Date",
		"Datetime",
		"Time",
		"Select",
		"Link",
	}
)
# These settings stay empty. `fetch_from` copies a value from another record without the field's
# permission check: a new field could copy a level 1 field such as a birth date.
CUSTOM_FIELD_EMPTY = ("fetch_from", "depends_on", "mandatory_depends_on", "read_only_depends_on")
# These settings stay off. An application sets `is_system_generated`. A virtual field runs code.
# `ignore_xss_filter` turns off the markup filter of the field. `ignore_user_permissions` lets the
# link search and the save of a Link field skip the user permissions of its target (CC-P720).
CUSTOM_FIELD_OFF = ("is_system_generated", "is_virtual", "ignore_xss_filter", "ignore_user_permissions")
# G-153 (AJA-7050): the most fields a tenant adds to one type. Every new field is a column of
# the type's table, and the type is shared with the applications' upgrades.
CUSTOM_FIELD_LIMIT = 50
# The only workspace fields the holder changes.
WORKSPACE_FIELDS = frozenset({"is_hidden", "sequence_id"})
# Derived from the link target on every save, so a stale stored value is not a change.
WORKSPACE_DERIVED = frozenset({"report_ref_doctype"})


def _field_message(fieldname: str) -> str:
	return _("Only a System Manager can change the field {0}.").format(fieldname)


def guard_custom_field(doc, method=None, *args, **kwargs) -> None:
	"""A tenant field: on a business type, named `custom_`, of a plain type and at level 0.

	A field an application installed (`is_system_generated`) is neither changed nor deleted.
	A field stored above level 0 is neither changed nor deleted: a request with `permlevel: 0`
	would open it. Frappe keeps the column of a deleted field, so a new field of the same name
	at level 0 would open the old values too.
	"""
	if _trusted():
		return
	before = _before(doc)
	for row in (doc, before):
		if row is not None and not grantable_type(row.dt):
			_deny(_("Only a System Manager can add fields to {0}.").format(row.dt))
	if before is not None and (before.is_system_generated or cint(before.permlevel)):
		_deny(_field_message(before.fieldname))
	if method == "on_trash":
		# A fixture file of an application can install a field without the prefix.
		if not (doc.fieldname or "").startswith("custom_"):
			_deny(_field_message(doc.fieldname))
		# A “Property Setter” record holds the level of a field too (exception to G-3).
		setter = {"doc_type": doc.dt, "field_name": doc.fieldname, "property": "permlevel"}
		if frappe.db.exists("Property Setter", setter):
			_deny(_field_message(doc.fieldname))
		# Frappe deletes the settings of a deleted field. A setting of an application stays.
		from platform_core.access import customization

		if any(key[:2] == (doc.dt, doc.fieldname) for key in customization.fixture_keys()):
			_deny(_field_message(doc.fieldname))
		return
	# The name gets its prefix only after `before_insert` (`CustomField.autoname`).
	if method == "validate" and not (doc.fieldname or "").startswith("custom_"):
		_deny(_field_message(doc.fieldname))
	if doc.fieldtype not in CUSTOM_FIELD_TYPES:
		_deny(_("A tenant cannot add a field of type {0}.").format(doc.fieldtype))
	if doc.fieldtype == "Link" and not grantable_type(doc.options):
		_deny(_("A tenant field cannot link to {0}.").format(doc.options))
	for key in (*CUSTOM_FIELD_EMPTY, *CUSTOM_FIELD_OFF):
		if doc.get(key):
			_deny(_("Only a System Manager can set {0} on a field.").format(key))
	if cint(doc.permlevel):
		_deny(_("Only a System Manager can set {0} on a field.").format("permlevel"))
	if before is None or before.dt != doc.dt:
		_require_room(doc)


def _require_room(doc) -> None:
	"""G-153: a new field, or a field moved to another type, fits under `CUSTOM_FIELD_LIMIT`.

	Only the tenant's own fields count. A field an application installed does not use the room.
	"""
	filters = {"dt": doc.dt, "is_system_generated": 0}
	if doc.name and not doc.is_new():
		filters["name"] = ("!=", doc.name)
	# The count of the type's fields is system data (exception to G-3).
	if frappe.db.count("Custom Field", filters) >= CUSTOM_FIELD_LIMIT:
		_deny(_("A type can have at most {0} custom fields.").format(CUSTOM_FIELD_LIMIT))


class GuardedCustomField:
	"""Extends “Custom Field” (`extend_doctype_class`): the delete guard runs before Frappe's step.

	`CustomField.on_trash` deletes the settings of the field, and a document event runs only
	after it. So the guard runs here first. The flag names the one field whose settings
	`customization.guard_property_setter` lets go, and only during this delete.
	"""

	def on_trash(self):
		guard_custom_field(self, "on_trash")
		previous = frappe.flags.platform_field_delete
		frappe.flags.platform_field_delete = (self.dt, self.fieldname)
		try:
			super().on_trash()
		finally:
			frappe.flags.platform_field_delete = previous


def _workspace_value(doc, df):
	"""The stored meaning of one field. A child table is compared by its rows' values."""
	if df.fieldtype in frappe.model.table_fields:
		child = frappe.get_meta(df.options)
		return [
			{
				field.fieldname: _plain(row.get(field.fieldname))
				for field in child.fields
				if field.fieldname not in WORKSPACE_DERIVED and _stored(field)
			}
			for row in doc.get(df.fieldname) or []
		]
	return _plain(doc.get(df.fieldname))


def _stored(df) -> bool:
	"""A field that keeps a value. Frappe's `no_value_fields` also names the child tables."""
	return df.fieldtype in frappe.model.table_fields or df.fieldtype not in frappe.model.no_value_fields


def _plain(stored_value):
	"""An empty text, a missing value and 0 are the same stored value."""
	return stored_value if stored_value not in (None, "", 0) else None


def developer_mode() -> bool:
	return bool(cint(frappe.conf.get("developer_mode")))


def guard_workspace(doc, method=None, *args, **kwargs) -> None:
	"""Only the hidden flag and the order of a shared workspace change. No workspace is made,
	renamed or deleted.

	In developer mode Frappe writes a standard workspace to the application folder, which every
	tenant shares, so every write is refused. The role has no write right on the type (AJA-2633),
	so this guard is the second line: it meets a write that skips the permission check too.
	"""
	if _trusted():
		return
	if developer_mode():
		_deny(_("Workspaces cannot be changed while developer mode is on."))
	# A rename does not run `validate`.
	if method == "before_rename":
		_deny(_("Only a System Manager can change the workspace {0}.").format(doc.name))
	before = _before(doc)
	if method == "on_trash" or before is None:
		_deny(_("Only a System Manager can add or delete a workspace."))
	if not (before.public and doc.public):
		_deny(_("Only a System Manager can change the workspace {0}.").format(before.name))
	from frappe.desk.doctype.workspace.workspace import sanitize_content

	for df in doc.meta.fields:
		if df.fieldname in WORKSPACE_FIELDS or not _stored(df):
			continue
		old = _workspace_value(before, df)
		# `Workspace.before_validate` cleans the content before this check runs.
		if df.fieldname == "content" and before.content:
			old = (old, _plain(sanitize_content(before.content)))
		else:
			old = (old,)
		if _workspace_value(doc, df) not in old:
			_deny(_("Only a System Manager can change {0} of a workspace.").format(df.fieldname))


# --- permission rows (G-62) ---

ROW_KEYS = ("role", "permlevel", "if_owner")


def require_manager() -> None:
	"""A System Manager or a “Tenant Admin” manages permission rows. Nobody else does."""
	roles = set(frappe.get_roles())
	if frappe.session.user != "Administrator" and not roles & {"System Manager", ROLE}:
		frappe.throw(_("No permission to manage role permissions."), frappe.PermissionError)


def _require_type(doctype: str) -> None:
	if not doctype or not frappe.db.exists("DocType", doctype):
		frappe.throw(_("Document type {0} not found.").format(doctype), frappe.DoesNotExistError)
	if frappe.get_meta(doctype).istable:
		frappe.throw(_("Child tables take the permissions of their parent type."))


def _row_values(row) -> dict:
	values = {key: row.get(key) for key in ROW_KEYS}
	values.update({right: int(row.get(right) or 0) for right in rights})
	values["if_owner"] = int(values["if_owner"] or 0)
	return values


def list_role_permissions(doctype: str) -> dict:
	"""The permission rows of a type. Stored rows win over the standard rows of the type."""
	require_manager()
	_require_type(doctype)
	if not _trusted() and not grantable_type(doctype):
		_deny(_("Only a System Manager can change the permissions of {0}.").format(doctype))
	stored = frappe.db.exists("Custom DocPerm", {"parent": doctype})
	# The permission rows are system data of the type (exception to G-3).
	# list-limit: the permission rows of one type, a few per role.
	rows = frappe.get_all(
		"Custom DocPerm" if stored else "DocPerm",
		filters={"parent": doctype},
		fields=[*ROW_KEYS, *rights],
		order_by="permlevel asc, role asc, if_owner asc",
		limit=0,
	)
	return {"doctype": doctype, "stored": bool(stored), "rows": [_row_values(row) for row in rows]}


def _require_open(doctype: str, role: str) -> None:
	"""The guards below run on save too. This check comes before the copy of the standard rows."""
	if _trusted():
		return
	if role in PROTECTED_ROLES:
		_deny(_protected_message())
	if role in CLOSED_ROLES:
		_deny(_role_message(role))
	if not grantable_type(doctype):
		_deny(_("Only a System Manager can change the permissions of {0}.").format(doctype))


def _key(doctype: str, role: str, permlevel, if_owner) -> dict:
	try:
		permlevel, if_owner = int(permlevel), int(if_owner)
	except (TypeError, ValueError):
		frappe.throw(_("permlevel and if_owner must be whole numbers."))
	if not 0 <= permlevel <= 9 or if_owner not in (0, 1):
		frappe.throw(_("permlevel must be from 0 to 9 and if_owner must be 0 or 1."))
	if not role or not frappe.db.exists("Role", role):
		frappe.throw(_("Role {0} not found.").format(role), frappe.DoesNotExistError)
	return {"parent": doctype, "role": role, "permlevel": permlevel, "if_owner": if_owner}


def set_role_permission(doctype: str, role: str, permissions: dict, permlevel=0, if_owner=0) -> dict:
	"""Creates or changes the stored permission row of a role. The guards above still run."""
	require_manager()
	_require_type(doctype)
	key = _key(doctype, role, permlevel, if_owner)
	_require_open(doctype, role)
	if not isinstance(permissions, dict) or not permissions or set(permissions) - set(rights):
		frappe.throw(_("permissions must name only these rights: {0}").format(", ".join(rights)))
	# JSON gives true and false. A form gives the text "0" or "1".
	values = {
		right: int(given) if isinstance(given, bool) else 1 if cint(given) else 0
		for right, given in permissions.items()
	}
	copy_standard_rows(doctype)
	# The caller's right was checked by `require_manager` (exception to G-3).
	name = frappe.db.get_value("Custom DocPerm", key)
	doc = frappe.get_doc("Custom DocPerm", name) if name else frappe.new_doc("Custom DocPerm")
	doc.update({**key, **values})
	# The caller's right was checked above. The guards of this module run on save.
	if name:
		# ignore-permissions: Tenant Admin lacks Custom DocPerm write permission; require_manager, _require_open, and guard_custom_docperm enforce scope.
		doc.save(ignore_permissions=True)
	else:
		# ignore-permissions: Tenant Admin lacks Custom DocPerm create permission; require_manager, _require_open, and guard_custom_docperm enforce scope.
		doc.insert(ignore_permissions=True)
	validate_permissions_for_doctype(doctype)
	frappe.clear_cache(doctype=doctype)
	return {"doctype": doctype, **_row_values(frappe.get_doc("Custom DocPerm", doc.name))}


def remove_role_permission(doctype: str, role: str, permlevel=0, if_owner=0) -> dict:
	"""Deletes the stored permission row of a role. The guards above still run."""
	require_manager()
	_require_type(doctype)
	key = _key(doctype, role, permlevel, if_owner)
	_require_open(doctype, role)
	copy_standard_rows(doctype)
	# The caller's right was checked by `require_manager` (exception to G-3).
	name = frappe.db.get_value("Custom DocPerm", key)
	if not name:
		frappe.throw(_("The role has no permission row at this level."), frappe.DoesNotExistError)
	# ignore-permissions: Tenant Admin lacks Custom DocPerm delete permission; require_manager, _require_open, and guard_custom_docperm enforce scope.
	frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
	validate_permissions_for_doctype(doctype, for_remove=True)
	frappe.clear_cache(doctype=doctype)
	return {"doctype": doctype, "role": role, "permlevel": key["permlevel"], "if_owner": key["if_owner"]}


class GuardedRoleProfile:
	"""Extends “Role Profile” (`extend_doctype_class`): the profile change reaches its users.

	Frappe saves each user of the profile as the session user. A “Tenant Admin” has no write
	permission on users, so the save would fail. The user's roles change only through the
	profile, so the save skips the permission check. `guard_user` still runs on each save.
	A user who holds a role that is not plain is skipped: the sync would take that role away.
	"""

	def update_all_users(self):
		if _trusted():
			return super().update_all_users()
		# The profile's own users, read for the sync (exception to G-3). A profile is small.
		# list-limit: every user of the profile must be synced. Only the names are read.
		users = frappe.get_all(
			"User Role Profile", filters={"role_profile": self.name}, pluck="parent", limit=0
		)
		skipped = []
		for name in users:
			user = frappe.get_doc("User", name)
			# The sync drops every role outside the profile. A role that is not plain stays.
			if name == "Administrator" or any(not grantable_role(row.role) for row in user.roles):
				skipped.append(name)
				continue
			previous = user.flags.ignore_permissions
			# ignore-permissions: Tenant Admin lacks User write permission when syncing a guarded Role Profile; non-plain users are skipped and guard_user runs on save.
			user.flags.ignore_permissions = True
			try:
				user.save()
			finally:
				user.flags.ignore_permissions = previous
		if skipped:
			frappe.logger("platform_core.access").info(
				"Role Profile %s: %s users kept their roles; a System Manager saves them.",
				self.name,
				len(skipped),
			)
