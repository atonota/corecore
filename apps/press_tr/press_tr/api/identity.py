from contextlib import suppress
from itertools import batched
from typing import Any

import frappe
from frappe import _
from frappe.query_builder.functions import Cast
from redis.exceptions import LockNotOwnedError
from werkzeug.exceptions import Conflict

from press_tr.press_identity.accounts import disable_user as disable_linked_user
from press_tr.press_identity.anonymization import RECORD_PAGE_SIZE, anonymize_linked_user, iter_named_rows
from press_tr.press_identity.identity import IDENTITY_LINK, as_press_user, bind_identity, create_team, find_identity
from press_tr.press_identity.oidc import claim, reject
from press_tr.press_identity.oidc import issuer as configured_issuer
from press_tr.press_identity.organization_closure import OrganizationClosure
from press_tr.press_identity.service import require_service

IDENTITY_PAGE_SIZE = 500
# identity-sync names the Organization of a self-registered person `t-<sub>` (G-79).
PERSONAL_ORGANIZATION_PREFIX = "t-"
# Press Role titles are Data fields.
MAX_ROLE_TITLE = 140
# MariaDB offsets support unsigned 64-bit integers.
MAX_IDENTITY_START = (1 << 64) - 1


def reset_read_snapshot() -> None:
	if frappe.db.transaction_writes:
		raise RuntimeError("Cannot reset a transaction after writes.")
	frappe.db.rollback()


def lock_team(organization_id: str):
	# Authentication opens a read snapshot before the Team lock.
	reset_read_snapshot()
	name = frappe.db.get_value("Team", {"custom_ptr_keycloak_org_id": organization_id}, "name")
	if not name:
		return None
	# The name lookup uses a snapshot too. Start the write transaction with
	# the parent row lock, before controller code can read a consistent snapshot.
	reset_read_snapshot()
	if not frappe.db.get_value("Team", name, "name", for_update=True):
		return None
	doc = frappe.get_doc("Team", name, for_update=True)
	if doc.custom_ptr_keycloak_org_id != organization_id:
		reject()
	return doc


@frappe.whitelist(methods=["POST"])
def ensure_team(
	issuer: str,
	subject: str,
	email: str,
	email_verified: bool,
	organization_id: str,
	organization_name: str | None = None,
	press_role: Any = None,
) -> dict[str, str | bool]:
	require_service(issuer)
	if "press_role" in frappe.form_dict and not (
		isinstance(press_role, str) and press_role.strip() and len(press_role) <= MAX_ROLE_TITLE
	):
		raise_invalid_role()
	organization_id = claim({"organization_id": organization_id}, "organization_id")
	title = organization_name if organization_name is not None else organization_id
	title = claim({"organization_name": title}, "organization_name")
	email = claim({"email": email}, "email")
	lock = frappe.cache.lock(
		frappe.cache.make_key(f"press_tr:provision:{organization_id}"), timeout=60, blocking_timeout=5
	)
	if not lock.acquire():
		raise Conflict(_("Another request is updating this organization. Try again.", context="press_tr"))

	def release_lock():
		with suppress(LockNotOwnedError):
			lock.release()

	try:
		result = provision_team(issuer, subject, email, email_verified, organization_id, title, press_role)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		release_lock()
		raise Conflict(_("Another request is updating this organization. Try again.", context="press_tr"))
	except Exception:
		release_lock()
		raise

	# Hold the lock until the request commits so the next request sees its writes.
	frappe.db.after_commit.add(release_lock)
	frappe.db.after_rollback.add(release_lock)
	return result


def provision_team(
	issuer: str,
	subject: str,
	email: str,
	email_verified: bool,
	organization_id: str,
	title: str,
	press_role: str | None = None,
):
	doc = lock_team(organization_id)
	# Resolve the role before any write, so an invalid role adds no user or member.
	role = team_role(doc, press_role) if press_role is not None else None
	link = bind_identity({"iss": issuer, "sub": subject, "email": email, "email_verified": email_verified})
	if doc is None:
		if title == f"{PERSONAL_ORGANIZATION_PREFIX}{subject}":
			# G-79: identity-sync sets up the team of a self-registered person. The sign-in callback
			# adds a personal team only as a fallback. Both lock the user row first, so one always
			# sees the team of the other. This team takes over that personal team.
			personal = open_personal_team(link.user)
			if personal:
				frappe.db.set_value("Team", personal, "custom_ptr_keycloak_org_id", organization_id)
				return {"team": personal, "created": False}
		return {"team": create_team(link.user, title, organization_id), "created": True}
	owner_disabled = not frappe.db.get_value("User", doc.user, "enabled")
	if not any(member.user == link.user for member in doc.team_members):
		# Provisioning uses the recorded owner context without opening a session.
		# This verified service already checked the team, so Press skips its dashboard checks.
		with as_press_user(doc.user, allow_disabled=owner_disabled):
			doc.create_user_for_member(
				email=link.user, press_roles=[role] if role else None, skip_validations=True
			)
	result = {"team": doc.name, "created": False}
	if owner_disabled:
		result["owner_disabled"] = True
	return result


def open_personal_team(user: str) -> str | None:
	"""Return the team a personal organization may take over, or None."""
	frappe.db.get_value("User", user, "name", for_update=True)
	teams = frappe.db.get_values(
		"Team",
		{"user": user, "custom_ptr_keycloak_org_id": ("is", "not set")},
		["name", "enabled"],
		for_update=True,
		as_dict=True,
	)
	# The lookup counts closed teams too. A closed team stays closed and unlinked.
	# With more than one team the choice is not certain. Then the caller makes a new team.
	if len(teams) == 1 and teams[0].enabled:
		return teams[0].name
	return None


class InvalidTeamRole(frappe.ValidationError):
	http_status_code = 400


def raise_invalid_role():
	frappe.throw(_("Send the title of a role of this team.", context="press_tr"), InvalidTeamRole)


def team_role(doc, title: str) -> str:
	# The role must belong to the organization's own team. A new team has no roles yet.
	if doc is None:
		raise_invalid_role()
	# list-limit: the roles with one title in one team. More than one row means the title is unclear.
	roles = frappe.get_all("Press Role", {"team": doc.name, "title": title}, ["name", "title"])
	# MariaDB compares titles without case, so compare the stored title exactly.
	names = [role.name for role in roles if role.title == title]
	if len(names) != 1:
		raise_invalid_role()
	return names[0]


class InvalidTeamSelector(frappe.ValidationError):
	http_status_code = 400


@frappe.whitelist(methods=["POST"])
def remove_team_member(
	issuer: str, subject: str, organization_id: Any = None, all_organizations: Any = None
) -> dict[str, str | bool | None]:
	require_service(issuer)
	has_organization_id = "organization_id" in frappe.form_dict
	has_all_organizations = "all_organizations" in frappe.form_dict
	if (
		has_organization_id == has_all_organizations
		or (
			has_organization_id
			and (
				not isinstance(organization_id, str)
				or not organization_id.strip()
				or len(organization_id) > 255
			)
		)
		or (has_all_organizations and all_organizations is not True)
	):
		frappe.throw(
			_("Send exactly one valid organization selector.", context="press_tr"), InvalidTeamSelector
		)

	link = find_identity(issuer, claim({"subject": subject}, "subject"))
	if has_all_organizations:
		if link:
			remove_organization_memberships(link.user)
			disable_linked_user(link.user)
		return {"team": None, "member": False}

	doc = lock_team(organization_id)
	if doc and link:
		remove_memberships([doc], link.user)
	return {"team": doc.name if doc else None, "member": False}


def remove_organization_memberships(user: str) -> None:
	# This authenticated system operation must find all candidate memberships.
	reset_read_snapshot()
	candidate_names = {
		row.parent
		for row in iter_named_rows("Team Member", {"user": user, "parenttype": "Team"}, ("parent",))
	}
	if not candidate_names:
		return

	# Keep every lock and write in one transaction. Refresh the snapshot before
	# locking, since the membership lookup above used a consistent read.
	reset_read_snapshot()
	for candidates in batched(sorted(candidate_names), RECORD_PAGE_SIZE, strict=False):
		team_names = frappe.db.get_values(
			"Team",
			{"name": ["in", candidates], "custom_ptr_keycloak_org_id": ["is", "set"]},
			"name",
			order_by="name asc",
			for_update=True,
			pluck=True,
		)
		teams = [frappe.get_doc("Team", name, for_update=True) for name in team_names]
		remove_memberships(teams, user, allow_owner=True)


def remove_memberships(teams, user: str, *, allow_owner: bool = False) -> None:
	# Check owners before the first write so a rejected request has no partial result.
	if not allow_owner and any(team.user == user for team in teams):
		frappe.throw(
			_("Change team ownership before removing the owner.", context="press_tr"), frappe.PermissionError
		)
	for team in teams:
		if any(member.user == user for member in team.team_members):
			# Use the team owner so the Press save retains a valid team context.
			# A deactivated owner may still be the recorded owner of the team.
			# This authorized service operation does not open a user session.
			with as_press_user(team.user, allow_disabled=True):
				team.remove_team_member(user)


@frappe.whitelist(methods=["POST"])
def close_organization(issuer: str, organization_id: Any = None) -> dict[str, Any]:
	"""CC-30: identity-sync reports that a Keycloak organization is closed."""
	require_service(issuer)
	organization_id = claim({"organization_id": organization_id}, "organization_id")
	doc = lock_team(organization_id)
	if doc is None:
		return {"team": None, "closed": False}
	try:
		return OrganizationClosure().close(doc.name, organization_id)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise Conflict(_("Another request is updating this organization. Try again.", context="press_tr"))


@frappe.whitelist(methods=["POST"])
def anonymize_user(issuer: str, subject: str) -> dict[str, bool]:
	require_service(issuer)
	subject = claim({"subject": subject}, "subject")
	reset_read_snapshot()
	try:
		found = anonymize_linked_user(issuer, subject)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise Conflict(_("This account is being updated. Try again.", context="press_tr"))
	return {"anonymized": True, "found": found}


class InvalidIdentityPage(frappe.ValidationError):
	http_status_code = 400


def parse_page_number(value: Any) -> int | None:
	if type(value) is int:
		return value
	if isinstance(value, str) and value.isascii() and value.isdecimal():
		digits = value.lstrip("0") or "0"
		if len(digits) <= len(str(MAX_IDENTITY_START)):
			return int(digits)
	return None


@frappe.whitelist(methods=["GET"])
def list_identities(start: Any = 0, page_length: Any = IDENTITY_PAGE_SIZE) -> dict:
	issuer = configured_issuer()
	require_service(issuer)
	start = parse_page_number(start)
	page_length = parse_page_number(page_length)
	if (
		start is None
		or not 0 <= start <= MAX_IDENTITY_START
		or page_length is None
		or not 1 <= page_length <= IDENTITY_PAGE_SIZE
	):
		frappe.throw(
			_("Send a valid identity page start and length.", context="press_tr"), InvalidIdentityPage
		)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	links = frappe.qb.DocType(IDENTITY_LINK)
	users = frappe.qb.DocType("User")
	# This verified service operation inventories one issuer and excludes anonymous tombstones.
	# Keep the indexed lookup, then compare the issuer exactly despite MariaDB's collation.
	rows = (
		frappe.qb.from_(links)
		.left_join(users)
		.on(users.name == links.user)
		.select(links.issuer, links.subject, links.user, users.enabled, users.email)
		.where(links.issuer == issuer)
		.where(Cast(links.issuer, "BINARY") == issuer)
		.orderby(links.subject)
		.limit(page_length + 1)
		.offset(start)
		.run(as_dict=True)
	)
	has_next_page = len(rows) > page_length
	rows = rows[:page_length]
	organizations = organization_ids_by_user([row["user"] for row in rows if row["user"]])
	return {
		"identities": [
			{
				"issuer": row["issuer"],
				"subject": row["subject"],
				"enabled": bool(row["enabled"]),
				"email": row["email"] or "",
				"organization_ids": organizations.get(row["user"], []),
			}
			for row in rows
		],
		"has_next_page": has_next_page,
	}


def organization_ids_by_user(users: list[str]) -> dict[str, list[str]]:
	"""CC-P184: the Keycloak organization ids of the open teams of each user, sorted.

	A team without `custom_ptr_keycloak_org_id` has no organization, so it is left out. A closed
	team (CC-30) keeps its members only as a record, so it is left out too.
	"""
	if not users:
		return {}
	members = frappe.qb.DocType("Team Member")
	teams = frappe.qb.DocType("Team")
	# This verified service operation reads at most one page of users.
	rows = (
		frappe.qb.from_(members)
		.inner_join(teams)
		.on(teams.name == members.parent)
		.select(members.user, teams.custom_ptr_keycloak_org_id)
		.distinct()
		.where(members.parenttype == "Team")
		.where(members.user.isin(users))
		.where(teams.enabled == 1)
		.where(teams.custom_ptr_keycloak_org_id.isnotnull())
		.where(teams.custom_ptr_keycloak_org_id != "")
		.run(as_dict=True)
	)
	organizations: dict[str, set[str]] = {}
	for row in rows:
		organizations.setdefault(row["user"], set()).add(row["custom_ptr_keycloak_org_id"])
	return {user: sorted(ids) for user, ids in organizations.items()}
