# SPDX-License-Identifier: MIT
"""Membership of the site's own company, checked on every request (CC-10).

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company of
the site. A `PLT Organization Membership` record holds a user's membership of one company (G-160).

1. Sign-in opens a session only when the verified user has an active membership record of the site's
   company (`may_open_session`, CC-22). Sign-in never creates a membership. Then sign-in writes the active membership record of the site's company into the session data.
2. `session_policy.before_request` checks the membership again on every request. The session ends with
   401 `SessionExpired` when the user has no active membership of the site's company.
3. When a membership ends or its record is deleted, `close_membership` voids the saved permissions of
   the member. On the site of that company it also closes the member's sessions.
4. Deleting an active record leaves an ended record of the same user and company
   (`membership_deleted`). So a new sign-in after the deletion is refused too.
5. Each member has a membership version (CC-200). A saved role change and an ended membership give
   the member a new version. The session keeps the version it read together with the roles. A session
   with an older version gets its roles and permissions computed again on the next request.

Only the site's own company counts. A membership of another company is never read or changed here, so
ending the A membership leaves the B site and its data open. Administrator is never refused.

6. A site with `identity_keycloak_only` on needs the company setting (CC-P180). Without it no user
   opens a session, and an open session ends on the next request. A development site without
   `identity_keycloak_only` and without a company setting checks no membership.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from uuid import uuid4

import frappe

MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
ACTIVE = "active"
ENDED = "ended"
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
KEYCLOAK_ONLY_KEY = "identity_keycloak_only"
# Session data field with the active membership record of the site's company at sign-in.
SESSION_FIELD = "platform_membership"
EXEMPT_USERS = frozenset({"", "Guest", "Administrator"})
# CC-200: Redis key of a member's membership version. The value is an opaque random text.
VERSION_KEY = "platform_core:identity:membership_version"
_deferred_session_clears: ContextVar[list[str] | None] = ContextVar(
	"deferred_membership_session_clears", default=None
)


@contextlib.contextmanager
def defer_session_clears():
	"""Defer `clear_sessions` (which commits midway in Frappe) until all transaction writes succeed."""
	queued_users: list[str] = []
	context_token = _deferred_session_clears.set(queued_users)
	try:
		yield queued_users
	finally:
		_deferred_session_clears.reset(context_token)


def _version_key(user: str) -> str:
	return f"{VERSION_KEY}:{user}"


def membership_version(user: str | None) -> str:
	"""The current membership version of `user` (CC-200).

	A missing version gets a new random value. So a lost Redis key only makes every session compute
	its permissions once more. It never lets an old permission stay.
	"""
	if not user or user in EXEMPT_USERS:
		return ""
	version = frappe.cache.get_value(_version_key(user), use_local_cache=False)
	return version or _store_version(user)


def _store_version(user: str) -> str:
	version = uuid4().hex
	frappe.cache.set_value(_version_key(user), version)
	return version


def bump_membership_version(user: str | None) -> None:
	"""Gives `user` a new membership version, at once and again after the commit (CC-200).

	The first value reaches the other requests at once. A request that reads the old roles before the
	commit still stores that first value. The value after the commit makes that request compute again.
	"""
	if not user or user in EXEMPT_USERS:
		return
	_store_version(user)
	after_commit = getattr(frappe.db, "after_commit", None)
	if after_commit is not None:
		after_commit.add(lambda: _store_version(user))


def _role_names(doc) -> set[str]:
	if doc is None:
		return set()
	return {row.get("role") for row in doc.get("roles") or [] if row.get("role")}


def roles_changed(doc, method=None, *args, **kwargs) -> None:
	"""`on_update` event of User: a saved role change gives the member a new version (CC-200)."""
	before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
	if before is None or _role_names(before) != _role_names(doc):
		bump_membership_version(doc.get("name"))


def site_organization() -> str:
	"""The Keycloak organisation id of this site's company, or an empty text."""
	configured = frappe.conf.get(SITE_ORGANIZATION_KEY)
	return configured.strip() if isinstance(configured, str) else ""


def keycloak_only() -> bool:
	"""True when the site accepts only Keycloak sign-in (`identity_keycloak_only`, read like `cint`)."""
	configured = frappe.conf.get(KEYCLOAK_ONLY_KEY)
	try:
		return bool(int(float(configured or 0)))
	except (TypeError, ValueError):
		return False


def other_provider() -> bool:
	"""True when the site signs in with another OIDC provider than idpass (decision 0046)."""
	from platform_core.identity import site_settings

	return bool(site_settings.other_issuer())


def _membership_skipped(organization: str) -> bool:
	"""True on a site without a company setting that allows local sign-in or uses another provider.

	CC-P180 closes an idpass-only site without a company: the realm holds people of many companies.
	Another provider writes no membership. There the site's own enabled account is the membership,
	because sign-in never creates an account (decision 0046). A configured company is still enforced.
	"""
	return not organization and (not keycloak_only() or other_provider())


def company_missing() -> bool:
	"""True on a Keycloak-only site without a company setting. Sign-in is closed there (CC-P180)."""
	return keycloak_only() and not other_provider() and not site_organization()


def active_membership(user: str | None, organization: str, exclude: str | None = None) -> str | None:
	"""The name of the user's active membership record of `organization`, or None."""
	if not user or user in EXEMPT_USERS or not organization:
		return None
	filters = {"user": user, "organization": organization, "status": ACTIVE}
	if exclude:
		filters["name"] = ("!=", exclude)
	# Membership proof is system data. A member has no read right on the records (exception to G-3).
	return frappe.db.exists(MEMBERSHIP_DOCTYPE, filters) or None


def may_open_session(user: str | None) -> bool:
	"""True when the verified `user` may open a session on this site (CC-22).

	The user needs an active membership record of the site's company. An ended record or a record of
	another company does not count. A site without a company setting checks no membership, unless
	`identity_keycloak_only` is on: then nobody but Administrator opens a session (CC-P180).
	Administrator is never refused. The check only reads: it never creates a membership.
	"""
	if not user or user == "Guest":
		return False
	if user in EXEMPT_USERS:
		return True
	organization = site_organization()
	if _membership_skipped(organization):
		return True
	return active_membership(user, organization) is not None


def session_values(user: str | None) -> dict:
	"""Session data for a new session: the active membership of the site's company, or an empty text."""
	organization = site_organization()
	if _membership_skipped(organization):
		return {}
	return {SESSION_FIELD: active_membership(user, organization) or ""}


def membership_ended(user: str | None, session_data) -> bool:
	"""True when `user` lost the membership of the site's company. Read again on every request."""
	if not user or user in EXEMPT_USERS:
		return False
	configured_support = frappe.conf.get("support_session_user")
	if isinstance(configured_support, str) and configured_support and user == configured_support:
		session = getattr(frappe, "session", None)
		active_sid = getattr(session, "sid", None) if session is not None else None
		if isinstance(active_sid, str) and active_sid and isinstance(
			frappe.cache.get_value(f"plt_support_session:sid:{active_sid}"), dict
		):
			return False
	organization = site_organization()
	if _membership_skipped(organization):
		return False
	# A removed history row never grants access to the current company.
	return not active_membership(user, organization)


def close_membership(doc) -> None:
	"""Voids the saved permissions of a membership that ended or is deleted.

	Called by the membership record on update (when the status is not active) and on trash. The cached
	roles and permissions of the member are cleared, and so is the member's shell bootstrap cache. On the
	site of the record's company the member's sessions close, unless the member still has another active
	membership of that company. Other companies' memberships are left as they are.
	"""
	user = doc.get("user")
	if not user or user in EXEMPT_USERS:
		return
	frappe.clear_cache(user=user)
	# CC-200: every open session of the member computes its permissions again.
	bump_membership_version(user)
	from platform_core.shell.api import forget_user_bootstrap

	forget_user_bootstrap(user)
	organization = doc.get("organization")
	if organization and organization == site_organization():
		if not active_membership(user, organization, exclude=doc.get("name")):
			deferred = _deferred_session_clears.get()
			if deferred is not None:
				if user not in deferred:
					deferred.append(user)
			else:
				from frappe.sessions import clear_sessions

				clear_sessions(user=user, keep_current=False, force=True)


def membership_deleted(doc) -> None:
	"""Called by the membership record on trash, before Frappe removes the row.

	A deleted active record leaves an ended record, so the membership stays ended for the next sign-in.
	Deleting an ended record leaves nothing: an administrator then clears the history on purpose.
	"""
	if doc.get("status") == ACTIVE and doc.get("user") and doc.get("organization"):
		frappe.get_doc(
			{
				"doctype": MEMBERSHIP_DOCTYPE,
				"organization": doc.get("organization"),
				"user": doc.get("user"),
				"status": ENDED,
			}
		).insert()
	close_membership(doc)
