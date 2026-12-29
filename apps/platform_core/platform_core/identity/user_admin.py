"""G-98: the “Tenant Admin” invites users and gives them role profiles.

A tenant is its own Frappe site. A user of the tenant is a Website User with an identity link
to the site's Keycloak issuer. Any other user (a user of another tenant, a desk user or a missing
user) gets the same 403, so the answer does not tell whether a person exists.

Invitation (G-16, G-79): the site calls identity-sync `/v1/invitations` with its own service token.
identity-sync creates the Keycloak user, adds the user to the tenant's organization and sends the
password e-mail. The organization comes from the site config (`keycloak_organization_id`), never
from the request. identity-sync checks again that the organization is the tenant's own.
The flow has two steps. The first call is a preview (`dry_run: true`) and only reads. The person
looks at the preview in the panel. The second call carries the preview's digest: this call is the
person's approval. The site gives it a new approval id. identity-sync runs only the approved plan.
The Website User of the invited person is made when the person signs in for the first time.

The access module may not be imported here (`dev/module-boundaries.json`). Its guards still run on
every user save (`tenant_admin.guard_user`): the two protected roles and roles that are not plain
are never given. This module refuses a profile with a desk role before the save.

CC-33: a tenant always keeps one active “Tenant Admin”. A role change that takes the role from the
last enabled holder is refused, so the tenant is never left without a person who manages its users.

CC-203: a “Tenant Admin” gives only rights that the admin holds. The rights of a role are its
DocPerm rows, or its Custom DocPerm rows for a DocType that has them (Frappe `get_valid_perms`).
Every right of the profile roles must be a right of the admin's roles on the same DocType and level.
A right the admin holds only on own records covers only the same owner-only right. A System Manager
and the Administrator are not limited by this rule.

CC-P256: an invitation whose name or e-mail local part mixes Latin letters with Cyrillic or Greek
letters in one word gets 400 before identity-sync is called. A name that looks like another user's
name is sent, and the reply carries the `similar_name` warning.
"""

import re
import uuid

import frappe
from frappe import _
from frappe.utils import validate_email_address

from platform_core.identity import person_name, site_settings
from platform_core.identity.exceptions import (
	IdentityConflict,
	IdentityServiceUnavailable,
	InvalidInput,
)
from platform_core.identity.login_accounts import _TRANSPORT_ERRORS, _identity_sync_origin, _send
from platform_core.identity.service_client import identity_sync_bearer, invalidate_identity_sync_bearer
from platform_core.sdk import PersonName
from platform_core.sdk import idn

LINK = "PLT Identity Link"
WEBSITE_USER = "Website User"
# The role that `tenant_admin.ROLE` of the access module names (G-62).
TENANT_ADMIN = "Tenant Admin"
PROTECTED_ROLES = frozenset({"Administrator", "System Manager"})
INVITATIONS_PATH = "/v1/invitations"
MAX_NAME = 150
MAX_EMAIL = 254
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}")
_RESOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
# The rights of a permission row (Frappe `permissions.std_rights`).
RIGHTS = (
	"select",
	"read",
	"write",
	"create",
	"delete",
	"submit",
	"cancel",
	"amend",
	"print",
	"email",
	"report",
	"import",
	"export",
	"share",
)


class InvitationChanged(frappe.ValidationError):
	"""The plan changed after the preview. A new preview is needed."""

	http_status_code = 409


class LastTenantAdmin(frappe.ValidationError):
	"""The change would take the “Tenant Admin” role from the tenant's last active admin (CC-33)."""

	http_status_code = 409


def require_manager() -> None:
	"""A System Manager or a “Tenant Admin” manages the tenant's users. Nobody else does."""
	roles = set(frappe.get_roles())
	if frappe.session.user != "Administrator" and not roles & {"System Manager", TENANT_ADMIN}:
		frappe.throw(
			_("No permission to manage users.", context="platform_core.identity"), frappe.PermissionError
		)


def _deny(message: str) -> None:
	frappe.throw(message, frappe.PermissionError, title=_("Not permitted", context="platform_core.identity"))


def _deny_user() -> None:
	_deny(_("This user is not a user of this tenant.", context="platform_core.identity"))


def tenant_user(user: object) -> str:
	"""The stored name of the user, if the user is a Website User linked to this tenant. Otherwise 403.

	MariaDB finds a user in any letter case. The stored name is given, not the name in the request.
	"""
	if not isinstance(user, str) or not user or user in ("Administrator", "Guest"):
		_deny_user()
	# A system check of the target user (exception to G-3). The caller was checked before.
	stored_name, user_type = frappe.db.get_value("User", user, ["name", "user_type"]) or (None, None)
	if user_type != WEBSITE_USER or stored_name in ("Administrator", "Guest"):
		_deny_user()
	if not frappe.db.exists(LINK, {"issuer": site_settings.issuer(), "user": stored_name}):
		_deny_user()
	return stored_name


def _profile_names(value: object) -> list[str]:
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.strip().startswith("[") else value
	if not isinstance(value, list) or not all(isinstance(name, str) and name.strip() for name in value):
		frappe.throw(
			_("role_profiles must be a list of role profile names.", context="platform_core.identity"),
			InvalidInput,
		)
	names = sorted({name.strip() for name in value})
	for name in names:
		if not frappe.db.exists("Role Profile", name):
			frappe.throw(
				_("Role profile {0} not found.", context="platform_core.identity").format(name),
				frappe.DoesNotExistError,
			)
	return names


def _keep_last_tenant_admin(user: str, roles_after: set[str]) -> None:
	"""Refuses the change when it takes the role from the last enabled “Tenant Admin” (CC-33).

	The rows of the role's holders are locked until the transaction ends. Two changes at the same
	time then count the same holders one after the other, so they cannot both remove an admin.
	"""
	if TENANT_ADMIN in roles_after:
		return
	# The holders of the role are system data (exception to G-3). The caller was checked before.
	# `frappe.get_all` takes no lock in Frappe 16, `frappe.db.get_values` does.
	holders = set(
		frappe.db.get_values(
			"Has Role",
			{"parenttype": "User", "parentfield": "roles", "role": TENANT_ADMIN},
			"parent",
			for_update=True,
			pluck=True,
		)
	)
	if user not in holders:
		return
	others = sorted(holders - {user, "Administrator", "Guest"})
	if frappe.db.get_values(
		"User", {"name": ("in", others or [""]), "enabled": 1}, "name", for_update=True, pluck=True
	):
		return
	frappe.throw(
		_(
			"The tenant needs at least one active Tenant Admin. This change would remove the last one.",
			context="platform_core.identity",
		),
		LastTenantAdmin,
	)


def _rights(roles: set[str]) -> set[tuple[str, int, str, int]]:
	"""The rights of the roles: (DocType, level, right, owner only), as Frappe `get_valid_perms` reads them."""
	if not roles:
		return set()
	fields = ["parent", "permlevel", "if_owner", *RIGHTS]
	filters = {"role": ("in", sorted(roles)), "docstatus": 0}
	# Permission rows are system data (exception to G-3). The caller was checked before.
	# list-limit: every permission row of the roles, so no right is missed.
	custom = frappe.get_all("Custom DocPerm", filters=filters, fields=fields, limit=0)
	# list-limit: the DocTypes with own permission rows, one name each.
	replaced = set(frappe.get_all("Custom DocPerm", pluck="parent", distinct=True, limit=0))
	# list-limit: every standard permission row of the roles.
	standard = frappe.get_all("DocPerm", filters=filters, fields=fields, limit=0)
	rows = [*custom, *(row for row in standard if row.parent not in replaced)]
	return {
		(row.parent, int(row.permlevel or 0), right, int(bool(row.if_owner)))
		for row in rows
		for right in RIGHTS
		if getattr(row, right, 0)
	}


def _require_held_rights(roles: set[str]) -> None:
	"""Refuses roles that give a right the “Tenant Admin” lacks (CC-203). A System Manager is not limited."""
	caller = frappe.session.user
	held_roles = set(frappe.get_roles())
	if caller == "Administrator" or "System Manager" in held_roles:
		return
	held = _rights(held_roles)
	for doctype, level, right, owner_only in sorted(_rights(roles - held_roles)):
		if (doctype, level, right, 0) in held or (owner_only and (doctype, level, right, 1) in held):
			continue
		_deny(
			_(
				"You can give only rights you hold. The {0} right on {1} is not yours.",
				context="platform_core.identity",
			).format(right, doctype)
		)


def set_user_role_profiles(user: object, role_profiles: object) -> dict:
	"""Gives a tenant user exactly these role profiles. The user's roles follow the profiles.

	Frappe keeps the roles when the list is empty: only the profile links go. A non-empty list
	replaces the roles with the roles of the profiles. The last active “Tenant Admin” keeps the role.
	A “Tenant Admin” gives only rights the admin holds (CC-203).
	"""
	require_manager()
	names = _profile_names(role_profiles)
	user = tenant_user(user)
	# The profile roles are system data (exception to G-3).
	# list-limit: the roles of the given profiles, a few per profile.
	roles = set(
		frappe.get_all(
			"Has Role",
			filters={"parenttype": "Role Profile", "parent": ("in", names or [""])},
			pluck="role",
			limit=0,
		)
	)
	if roles & PROTECTED_ROLES:
		_deny(
			_(
				"Only a System Manager can give or change the System Manager and Administrator roles.",
				context="platform_core.identity",
			)
		)
	# G-16: a panel user never gets a role with desk access.
	desk = frappe.get_all(
		"Role", filters={"name": ("in", sorted(roles) or [""]), "desk_access": 1}, pluck="name", limit=1
	)
	if desk:
		_deny(
			_("Only a System Manager can give the role {0}.", context="platform_core.identity").format(
				desk[0]
			)
		)
	_require_held_rights(roles)
	if names:
		_keep_last_tenant_admin(user, roles)
	doc = frappe.get_doc("User", user)
	doc.set("role_profiles", [{"role_profile": name} for name in names])
	previous = doc.flags.ignore_permissions
	# ignore-permissions: Tenant Admin lacks User write permission; require_manager, tenant_user, role checks, and guard_user enforce scope.
	doc.flags.ignore_permissions = True
	try:
		doc.save()
	finally:
		doc.flags.ignore_permissions = previous
	return {
		"user": doc.name,
		"role_profiles": [row.role_profile for row in doc.role_profiles],
		"roles": sorted(row.role for row in doc.roles),
	}


def get_user_role_profiles(user: object) -> dict:
	"""The role profiles and the roles of a tenant user (AJA-913).

	The two child tables are on level 1 of User. The “Tenant Admin” role gets no level 1 right:
	`api_key`, `restrict_ip` and `login_after` are on that level too. This read gives only the
	two tables, and only for a user of this tenant.
	"""
	require_manager()
	user = tenant_user(user)
	# The caller's right and the target were checked above (exception to G-3: a system read).
	# Each query reads one child table. Another table of User with the same row type is not read.
	owner = {"parenttype": "User", "parent": user}
	# list-limit: read every role profile of one user to avoid reporting incomplete permissions.
	profiles = frappe.get_all(
		"User Role Profile", filters={**owner, "parentfield": "role_profiles"}, pluck="role_profile", limit=0
	)
	# The assigned roles: the rows of the Roles table. Frappe drops a disabled role from the users.
	# list-limit: read every role of the same user to avoid reporting incomplete permissions.
	roles = frappe.get_all("Has Role", filters={**owner, "parentfield": "roles"}, pluck="role", limit=0)
	return {"user": user, "role_profiles": sorted(profiles), "roles": sorted(roles)}


# --- invitation ---


def _unavailable(reason: str) -> IdentityServiceUnavailable:
	# The log names the reason. It never names the person, the address or the token.
	frappe.logger("platform_core.identity").warning("invitation failed: outcome=%s", reason)
	return IdentityServiceUnavailable(
		_("The invitation service is not available. Try again later.", context="platform_core.identity")
	)


def _organization() -> str:
	value = frappe.conf.get("keycloak_organization_id")
	if not isinstance(value, str) or not _RESOURCE_ID.fullmatch(value):
		raise _unavailable("not_configured")
	return value


def _call(payload: dict) -> object:
	"""Calls identity-sync once. A rejected token is dropped and the call is tried once more."""
	try:
		url = _identity_sync_origin() + INVITATIONS_PATH
		bearer = identity_sync_bearer()
	except _TRANSPORT_ERRORS:
		raise _unavailable("not_configured") from None
	failure = "no_answer"
	for attempt in range(2):
		try:
			status, body = _send("POST", url, payload, bearer)
		except _TRANSPORT_ERRORS:
			break
		if status == 200:
			return body
		if status == 403:
			frappe.throw(
				_("This site cannot invite into this organization.", context="platform_core.identity"),
				frappe.PermissionError,
			)
		if status == 409:
			frappe.throw(
				_(
					"The invitation changed after the preview. Preview it again.",
					context="platform_core.identity",
				),
				InvitationChanged,
			)
		if status == 400:
			frappe.throw(
				_("The invitation service refused the invitation fields.", context="platform_core.identity"),
				InvalidInput,
			)
		failure = f"status_{status}"
		if status != 401 or attempt:
			break
		invalidate_identity_sync_bearer(bearer)
		try:
			bearer = identity_sync_bearer()
		except _TRANSPORT_ERRORS:
			failure = "token_refused"
			break
	raise _unavailable(failure)


def _name(value: object, field: str) -> str:
	if value in (None, ""):
		return ""
	if not isinstance(value, str) or len(value) > MAX_NAME:
		frappe.throw(
			_("{0} must be a text of at most {1} characters.", context="platform_core.identity").format(
				field, MAX_NAME
			),
			InvalidInput,
		)
	return value.strip()


def _flag(value: object) -> bool:
	"""`dry_run` must be written. JSON gives true and false. A form gives "1" and "0"."""
	if isinstance(value, bool):
		return value
	if value in ("1", "true", 1):
		return True
	if value in ("0", "false", 0):
		return False
	frappe.throw(_("dry_run must be true or false.", context="platform_core.identity"), InvalidInput)


def _previews(value: object) -> list[dict]:
	if not isinstance(value, list):
		raise _unavailable("invalid_reply")
	rows = []
	for row in value:
		if isinstance(row, dict) and isinstance(row.get("operation"), str):
			rows.append({key: row[key] for key in ("operation", "target", "destructive") if key in row})
	return rows


def invite_user(
	email: object,
	first_name: object = None,
	last_name: object = None,
	dry_run: object = None,
	preview_digest: object = None,
	*,
	second_last_name: object = None,
	title: object = None,
	pronunciation: object = None,
	language: object = None,
	name_order: object = None,
) -> dict:
	"""Previews or runs the invitation of one person into the tenant's organization."""
	require_manager()
	if not isinstance(email, str) or len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email.strip()):
		frappe.throw(_("email must be an e-mail address.", context="platform_core.identity"), InvalidInput)
	# CC-P278: the domain is stored in Punycode (IDNA2008). A user account needs an ASCII local part.
	try:
		address = idn.parse_email(email)
	except idn.InvalidEmailError:
		address = None
	if address is None or address.smtputf8:
		frappe.throw(_("email must be an e-mail address.", context="platform_core.identity"), InvalidInput)
	email = f"{address.local.lower()}@{address.domain}"
	if validate_email_address(email) != email:
		frappe.throw(_("email must be an e-mail address.", context="platform_core.identity"), InvalidInput)
	run = not _flag(dry_run)
	if run and (not isinstance(preview_digest, str) or not _DIGEST.fullmatch(preview_digest)):
		frappe.throw(
			_("A run needs the preview_digest of its preview.", context="platform_core.identity"),
			InvalidInput,
		)
	person_name.check_email(email)
	locale = _name(language, "language")
	try:
		name = PersonName(
			first_name=_name(first_name, "first_name"),
			last_name=_name(last_name, "last_name"),
			second_last_name=_name(second_last_name, "second_last_name"),
			title=_name(title, "title"),
			pronunciation=_name(pronunciation, "pronunciation"),
			name_order="auto" if name_order is None else _name(name_order, "name_order"),
		)
	except ValueError:
		frappe.throw(_("Invalid name order.", context="platform_core.identity"), InvalidInput)
	if (
		not locale
		and name.name_order == "auto"
		and name.first_name
		and (name.last_name or name.second_last_name)
	):
		locale = frappe.local.lang or ""
	# CC-P256: every name part gets the look-alike check, the new parts too.
	for field in ("first_name", "last_name", "second_last_name", "title", "pronunciation"):
		person_name.check_name(getattr(name, field), field)
	display_name = name.display_name(locale)
	# G-16: a desk account is never made a panel user (exception to G-3: a system check).
	user_type = frappe.db.get_value("User", {"name": email}, "user_type")
	if user_type and user_type != WEBSITE_USER:
		frappe.throw(
			_("This e-mail belongs to a desk user and cannot be invited.", context="platform_core.identity"),
			IdentityConflict,
		)
	payload = {"email": email}
	for field in ("first_name", "last_name", "second_last_name", "title", "pronunciation"):
		if name_part := getattr(name, field):
			payload[field] = name_part
	if locale:
		payload["language"] = locale
	if name.name_order != "auto":
		payload["name_order"] = name.name_order
	payload.update({"organization_id": _organization(), "dry_run": not run})
	if run:
		# The person's second call is the approval. Each run has a new, single-use approval id.
		approval = "tenant-admin-" + uuid.uuid4().hex
		payload.update({"preview_digest": preview_digest, "approval_id": approval})
	reply = _call(payload)
	if not isinstance(reply, dict):
		raise _unavailable("invalid_reply")
	subject = reply.get("subject")
	if subject is not None and (not isinstance(subject, str) or len(subject) > 128):
		raise _unavailable("invalid_reply")
	result = {
		"display_name": display_name,
		"dry_run": not run,
		"subject": subject,
		"previews": _previews(reply.get("previews")),
		"warnings": person_name.similar_name_warnings(
			person_name.full_name(name.first_name, name.last_name, name.second_last_name), email
		),
	}
	if run:
		frappe.logger("platform_core.identity").info("invitation executed: approval=%s", approval)
		return result
	digest = reply.get("preview_digest")
	if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
		raise _unavailable("invalid_reply")
	return {**result, "preview_digest": digest}
