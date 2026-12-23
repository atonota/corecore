import json
from urllib.parse import quote

import frappe
import requests
from frappe import _
from frappe.utils.password import remove_encrypted_password

from press_tr.press_identity.recovery import REVIEWER_ROLE


def revoke_disabled_user_keys(doc, method=None) -> None:
	if not doc.enabled:
		remove_encrypted_password("User", doc.name, "api_secret")
		if doc.api_key:
			doc.db_set("api_key", None, update_modified=False)


def _has_reviewer_role(user) -> bool:
	return user is not None and any(row.role == REVIEWER_ROLE for row in user.roles)


def guard_reviewer_role(doc, method=None) -> None:
	# AJA-421: only Administrator gives or takes the reviewer role. Frappe applies the role
	# profile earlier in User.validate, so this compares the final role list with the stored one.
	if _has_reviewer_role(doc) == _has_reviewer_role(doc.get_doc_before_save()):
		return
	if frappe.session.user != "Administrator":
		frappe.throw(
			_("Only Administrator can give or take the Recovery Reviewer role.", context="press_tr"),
			frappe.PermissionError,
		)


def save_authorized_document(doc) -> None:
	previous = doc.flags.ignore_permissions
	try:
		# ignore-permissions: internal callers save only the linked account or site already authorized for disablement or anonymization.
		doc.save(ignore_permissions=True)
	finally:
		doc.flags.ignore_permissions = previous


def disable_user(user: str) -> None:
	# Identity Sync has already authorized this specific linked account.
	doc = frappe.get_doc("User", user, for_update=True)
	if doc.enabled:
		doc.enabled = 0
		save_authorized_document(doc)
	else:
		revoke_disabled_user_keys(doc)


class AccountRequestPolicy:
	def before_insert(self) -> None:
		if self.invited_by:
			frappe.throw(
				_("Press team invitations are disabled.", context="press_tr"), frappe.PermissionError
			)
		super().before_insert()


# CC-05: the trial setup opens the first admin account of the new site.
# "Tenant Admin" is the admin role of one tenant site (platform_core/setup/role.json).
# It is the only role the job gives. It never gives a Press role or a platform role.
TENANT_ADMIN_ROLE = "Tenant Admin"
TRIAL_REQUEST_DONE = "Site Created"
TENANT_TIMEOUT = (10, 30)


def on_trial_request_update(doc, method=None) -> None:
	"""Product Trial Request hook: once the site is ready, queue the first admin job.

	Frappe may save the request more than once in this status. The job is safe to repeat.
	"""
	if doc.status != TRIAL_REQUEST_DONE or not doc.site or not doc.team:
		return
	frappe.enqueue(
		"press_tr.press_identity.accounts.open_first_admin",
		queue="short",
		enqueue_after_commit=True,
		job_id=f"press_tr:first-admin:{doc.site}",
		deduplicate=True,
		site=doc.site,
		team=doc.team,
	)


def open_first_admin(site: str, team: str) -> dict[str, str | bool]:
	"""Background job: the owner of the company of the trial becomes the first admin of its site."""
	owner = frappe.db.get_value("Team", team, "user")
	return FirstSiteAdmin().ensure(site, team, owner)


class TenantUsers:
	"""Reads and writes the users of one tenant site through the site's own REST API.

	Press signs in with the site's Administrator session. `SiteSupportPolicy` allows that only
	in a background job or for a member of the site's own team.
	"""

	def __init__(self, site_doc, http=None):
		self.base = f"https://{site_doc.host_name or site_doc.name}"
		self.cookies = {"sid": site_doc.get_login_sid()}
		self.http = http or requests

	@classmethod
	def for_site(cls, site: str) -> TenantUsers:
		return cls(frappe.get_doc("Site", site))

	def _user_url(self, email: str) -> str:
		return f"{self.base}/api/resource/User/{quote(email, safe='@')}"

	def _call(self, verb: str, url: str, **kwargs):
		return getattr(self.http, verb)(
			url, cookies=self.cookies, timeout=TENANT_TIMEOUT, allow_redirects=False, **kwargs
		)

	def admins(self) -> list[str]:
		response = self._call(
			"get",
			f"{self.base}/api/resource/User",
			params={
				"filters": json.dumps([["Has Role", "role", "=", TENANT_ADMIN_ROLE]]),
				"fields": json.dumps(["name"]),
				"limit_page_length": 0,
			},
		)
		response.raise_for_status()
		return sorted({row["name"] for row in response.json()["data"]})

	def add_admin(self, email: str) -> None:
		roles = [TENANT_ADMIN_ROLE]
		response = self._call("get", self._user_url(email))
		if response.status_code == 404:
			body = {
				"email": email,
				"first_name": email.split("@", 1)[0],
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
			self._call("post", f"{self.base}/api/resource/User", json=body).raise_for_status()
			return
		response.raise_for_status()
		current = [row["role"] for row in response.json()["data"].get("roles", [])]
		if TENANT_ADMIN_ROLE in current:
			return
		roles = [*current, TENANT_ADMIN_ROLE]
		body = {"roles": [{"role": role} for role in roles]}
		self._call("put", self._user_url(email), json=body).raise_for_status()


class FirstSiteAdmin:
	"""CC-05: the owner of the site's company becomes its only first admin, on that site only."""

	def __init__(self, tenant_for=None):
		self.tenant_for = tenant_for or TenantUsers.for_site

	def ensure(self, site: str, team: str, user: str) -> dict[str, str | bool]:
		self._require_owner(site, team, user)
		lock = frappe.cache.lock(
			frappe.cache.make_key(f"press_tr:first-admin:{site}"), timeout=60, blocking_timeout=5
		)
		if not lock.acquire():
			frappe.throw(_("Another request is opening this site. Try again.", context="press_tr"))
		try:
			tenant = self.tenant_for(site)
			admins = tenant.admins()
			if admins:
				# The site has its first admin. A repeated setup result adds nobody.
				return {"site": site, "user": user if user in admins else admins[0], "created": False}
			tenant.add_admin(user)
			return {"site": site, "user": user, "created": True}
		finally:
			lock.release()

	@staticmethod
	def _require_owner(site: str, team: str, user: str) -> None:
		# The site, its company and the company owner all come from Press records, never from the request.
		site_team = frappe.db.get_value("Site", site, "team")
		owner = frappe.db.get_value("Team", team, "user") if team else None
		if not site_team or site_team != team or not user or user != owner:
			frappe.throw(
				_("Only the owner of this site's company can become its first admin.", context="press_tr"),
				frappe.PermissionError,
			)
