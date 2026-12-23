# SPDX-License-Identifier: MIT
"""SA-3: opt-in operations-site staff policy on the existing verified OIDC callback."""

import re

import frappe
from frappe import _

ROLE_MAP = {
	"ops-admin": "PLT Ops Admin",
	"ops-billing": "Sales User",
	"ops-support": "Agent",
	"ops-finance": "Accounts Manager",
}
MANAGED_ROLES = frozenset(ROLE_MAP.values())


def deny() -> None:
	frappe.throw(_("Staff access is denied.", context="platform_core.identity"), frappe.PermissionError)


STAFF_LOGIN_ON = frozenset({"1", "true"})
STAFF_LOGIN_OFF = frozenset({"", "0", "false"})


def login_enabled() -> bool:
	"""Reads the platform_staff_login switch. Every sign-in check uses this one reader."""
	# AJA-3485: site config can store the switch as text, for example "1". An unknown value
	# refuses the sign-in instead of quietly falling back to the tenant login.
	setting = frappe.conf.get("platform_staff_login")
	if setting is None:
		return False
	if isinstance(setting, bool):
		return setting
	if isinstance(setting, int) and setting in (0, 1):
		return setting == 1
	if isinstance(setting, str):
		text = setting.strip().lower()
		if text in STAFF_LOGIN_ON:
			return True
		if text in STAFF_LOGIN_OFF:
			return False
	deny()


def verified_roles(claims: dict) -> set[str]:
	# Keycloak can omit an empty claim. An absent claim means no group or role, so the caller
	# still removes the managed roles. A malformed claim is refused.
	groups = claims.get("groups", [])
	access = claims.get("realm_access", {})
	roles = access.get("roles", []) if isinstance(access, dict) else None
	if not isinstance(groups, list) or not all(isinstance(group, str) for group in groups):
		deny()
	if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
		deny()
	if str(claims.get("preferred_username", "")).startswith("service-account-"):
		deny()
	if "/platform-operator" not in groups:
		return set()
	selected = {ROLE_MAP[role] for role in set(roles) & ROLE_MAP.keys()}
	return selected


def token_issued_at(claims: dict) -> int:
	"""AJA-5483: the iat claim of the verified ID token in Unix seconds. oidc_verify requires it."""
	issued_at = claims.get("iat")
	if type(issued_at) is not int or issued_at <= 0:
		deny()
	return issued_at


def locked_link(user: str, claims: dict):
	"""The identity link of this staff user, locked for this transaction and compared exactly."""
	link = frappe.db.get_value(
		"PLT Identity Link",
		{"issuer": claims.get("iss"), "subject": claims.get("sub"), "user": user},
		["name", "user", "issuer", "subject", "last_token_iat"],
		as_dict=True,
		for_update=True,
	)
	if not link or link.user != user or link.issuer != claims.get("iss") or link.subject != claims.get("sub"):
		deny()
	return link


def resolve_staff_user(issuer: str, claims: dict) -> str:
	"""Sign-ups remain closed; neither email nor token roles can create an account binding."""
	revision = frappe.conf.get("platform_staff_helpdesk_revision")
	if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
		deny()
	if "helpdesk" not in frappe.get_installed_apps() or not frappe.db.exists("DocType", "HD Agent"):
		deny()
	verified_roles(claims)
	accounts = frappe.conf.get("platform_staff_accounts", {})
	if not isinstance(accounts, dict) or claims.get("iss") != issuer:
		deny()
	users = [
		user
		for user, binding in accounts.items()
		if isinstance(binding, dict)
		and binding.get("issuer") == issuer
		and binding.get("subject") == claims.get("sub")
		and binding.get("subject")
	]
	if len(users) != 1 or users[0] in {"Guest", "Administrator"}:
		deny()
	user = users[0]
	# AJA-3485: a database that ignores letter case can return another link. Python compares the
	# stored issuer, subject and user exactly, like operators.exact_link in press_tr.
	link = frappe.db.get_value(
		"PLT Identity Link",
		{"issuer": issuer, "subject": claims["sub"]},
		["user", "issuer", "subject"],
		as_dict=True,
	)
	if not link or link.user != user or link.issuer != issuer or link.subject != claims["sub"]:
		deny()
	if frappe.db.get_value("User", user, ["enabled", "user_type"]) != (1, "System User"):
		deny()
	return user


def save_authorized(doc, *, insert: bool = False) -> None:
	"""Only a verified, prelinked staff account reaches this internal write."""
	previous = doc.flags.ignore_permissions
	try:
		if insert:
			# ignore-permissions: caller verified OIDC, exact issuer/subject prebinding and an enabled System User; writes only that staff record.
			doc.insert(ignore_permissions=True)
		else:
			# ignore-permissions: caller verified OIDC, exact issuer/subject prebinding and an enabled System User; writes only that staff record.
			doc.save(ignore_permissions=True)
	finally:
		doc.flags.ignore_permissions = previous


def synchronize_staff(user: str, claims: dict) -> None:
	_reconcile(user, claims, grant=True)


def revoke_staff(user: str, claims: dict) -> None:
	"""AJA-3446: remove what the verified token no longer carries, but grant nothing.

	A sign-in that must authenticate again still proves the current groups. New roles wait for
	that fresh authentication. The caller holds the identity lock.
	"""
	_reconcile(user, claims, grant=False)
	frappe.db.commit()


def _reconcile(user: str, claims: dict, *, grant: bool) -> None:
	if resolve_staff_user(claims.get("iss"), claims) != user:
		deny()
	roles = verified_roles(claims)
	issued_at = token_issued_at(claims)
	link = locked_link(user, claims)
	if issued_at < (getattr(link, "last_token_iat", None) or 0):
		# AJA-5483: a newer token of this identity was already applied under this lock. An older token
		# that arrives later must not restore a role the newer token removed. Nothing is written.
		deny()
	# The caller holds the identity lock; locking the User row serializes HD Agent creation.
	doc = frappe.get_doc("User", user, for_update=True)
	if getattr(doc, "role_profiles", None) or getattr(doc, "role_profile_name", None):
		deny()
	agent_name = frappe.db.exists("HD Agent", {"user": user})
	for row in list(doc.roles):
		if row.role == "System Manager":
			deny()
		if row.role in MANAGED_ROLES and row.role not in roles:
			doc.remove(row)
	existing = {row.role for row in doc.roles}
	for role in sorted(roles - existing) if grant else ():
		if role == "Agent" and not agent_name:
			# Helpdesk's controller grants the role when the first HD Agent is inserted.
			continue
		doc.append("roles", {"role": role})
	save_authorized(doc)
	if grant and "Agent" in roles and not agent_name:
		# A missing Helpdesk installation fails closed. It must not produce a partial staff session.
		agent = frappe.get_doc(
			{"doctype": "HD Agent", "user": user, "agent_name": doc.full_name or user, "is_active": 1}
		)
		save_authorized(agent, insert=True)
	elif agent_name:
		agent = frappe.get_doc("HD Agent", agent_name, for_update=True)
		active = int("Agent" in roles)
		# Revocation can only switch an agent off. Switching it on waits for a fresh sign-in.
		if agent.is_active != active and (grant or not active):
			agent.is_active = active
			save_authorized(agent)
	# AJA-5483: remember the newest applied token in the same transaction as the role change.
	frappe.db.set_value("PLT Identity Link", link.name, "last_token_iat", issued_at, update_modified=False)

	if not roles:
		# Persist this verified identity revocation despite the callback refusal rollback.
		# The caller holds the identity lock and has not opened a new session.
		frappe.db.commit()
		deny()
