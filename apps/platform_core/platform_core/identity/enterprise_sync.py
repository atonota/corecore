"""Export the current corporate provider exceptions for the apply command (G-160, AJA-229).

Frappe never writes Keycloak. The DevOps owner runs two steps by hand:

1. `bench --site <site> execute platform_core.identity.enterprise_sync.export_exceptions
   --kwargs '{"path": "<file>"}'` writes the current grants to a JSON file.
2. `bin/atonota-login apply --from-env --enterprise-exceptions <file>` checks every corporate
   provider against the file.

The file holds only the record fields and no secret. It is written with mode 0600 and must not be
committed to Git. The file is not signed: the apply command checks the rules again, but it cannot
prove from the file alone that the approval was given. Only the DevOps owner carries the file.

The membership roles travel the same way (G-160, design AJA-361):

1. `bench --site <site> execute platform_core.identity.enterprise_sync.export_realm_roles
   --kwargs '{"path": "<file>"}'` writes the realm roles that active memberships need.
2. `bin/atonota-login apply --from-env --realm-roles <file>` gives the roles and takes them back
   from users who no longer need them.

The roles file is `{"organizations": [...], "entries": [...]}`. The platform realm serves every
tenant site, so `organizations` names this site's source organisations by their Keycloak
organisation id (AJA-391). The apply step takes the role back only from their members. Each entry
names a user only by the subject of the identity link of the platform realm. The file holds no
e-mail. A member without such a link has no Keycloak account yet and is not in the file.

The active memberships travel the same way for the comparison command (CC-P183, CC-P346):

1. `bench --site <site> export-organization-memberships --path <file>` writes the list. The same
   list comes from the `active_memberships` endpoint, for `System Manager` only.
2. `bin/atonota-login compare-memberships --from-env --memberships <file>` reads the Keycloak
   organisation members, prints the differences in both directions and produces an approval-gated
   remediation proposal that derives Frappe from idpass through `identity-sync`. It writes nothing.

The membership file is `{"organizations": [...], "members": [...]}`. Each member names the
organisation, the platform realm subject and the membership record. The subject is null when the
member has no identity link yet. The file holds no e-mail. idpass is the single source of truth,
and no difference is fixed without human approval (CC-P346).

No scheduled job runs these exports.
"""

from __future__ import annotations

import json
import os

import frappe
from frappe import _

from platform_core.identity import enterprise_membership, enterprise_rules, site_settings

LINK = "PLT Identity Link"


def current_grants() -> list[dict]:
	"""Every current grant, checked by the rules. A rule break stops the export."""
	# list-limit: the export must hold every provider and organisation pair. A manager adds each pair.
	pairs = frappe.get_all(
		enterprise_membership.DOCTYPE,
		fields=["provider_alias", "organization"],
		distinct=True,
		order_by="provider_alias asc, organization asc",
	)
	records = []
	for pair in pairs:
		doc = enterprise_membership.current_exception(pair.provider_alias, pair.organization)
		if doc is None:
			continue
		record = enterprise_membership.to_record(doc)
		enterprise_membership.check_or_throw(enterprise_rules.check_record, record)
		records.append(record)
	return records


def _write_private(path: str, content) -> None:
	descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
		os.fchmod(handle.fileno(), 0o600)
		json.dump(content, handle, indent=2, sort_keys=True)
		handle.write("\n")


def export_exceptions(path: str) -> int:
	"""Write the current grants to `path` with mode 0600. Returns the number of records."""
	frappe.only_for(enterprise_membership.APPROVER_ROLE)
	records = current_grants()
	_write_private(path, records)
	return len(records)


def _subjects(users: list[str], issuer: str) -> dict[str, str]:
	"""The platform realm subject of each user, read in one query."""
	if not users:
		return {}
	# The identity links are system data. The callers check the caller's role (exception to G-3).
	# list-limit: the export must hold every linked member. A cut list would drop a member.
	links = frappe.get_all(
		LINK,
		filters={"user": ("in", users), "issuer": issuer},
		fields=["user", "subject"],
		order_by="modified desc",
	)
	subjects = {}
	for link in links:
		# The newest link of a user wins, as a single lookup would return it.
		subjects.setdefault(link.user, link.subject)
	return subjects


def realm_role_entries() -> list[dict]:
	"""One entry per linked member who needs a realm role, keyed by the platform realm subject.

	The number of queries does not grow with the number of members.
	"""
	issuer = site_settings.issuer()
	roles_by_user = enterprise_membership.realm_roles_by_user()
	if not roles_by_user:
		return []
	subjects = _subjects(sorted(roles_by_user), issuer)
	entries = [
		{"subject": subjects[user], "realm_roles": roles}
		for user, roles in roles_by_user.items()
		if subjects.get(user)
	]
	return sorted(entries, key=lambda entry: entry["subject"])


def source_organizations() -> list[str]:
	"""Keycloak organisation ids of this site: every organisation of a sign-in policy or a membership.

	An organisation whose memberships all ended stays in the list, so the apply step takes the role
	back from its former members.
	"""
	found = set()
	# The organisation ids are system data. `export_realm_roles` checks the caller's role
	# (exception to G-3).
	for doctype in (enterprise_membership.POLICY_DOCTYPE, enterprise_membership.MEMBERSHIP_DOCTYPE):
		# list-limit: the apply step needs every organisation. A cut list would keep old roles.
		found.update(frappe.get_all(doctype, pluck="organization", distinct=True))
	return sorted(organization for organization in found if organization)


def export_realm_roles(path: str) -> int:
	"""Write the membership realm roles to `path` with mode 0600. Returns the number of entries.

	A site without any organisation writes an empty organisation list. The apply step refuses such
	a file and takes no role back.
	"""
	frappe.only_for(enterprise_membership.APPROVER_ROLE)
	entries = realm_role_entries()
	_write_private(path, {"organizations": source_organizations(), "entries": entries})
	return len(entries)


def membership_entries() -> list[dict]:
	"""Every active membership: organisation, platform realm subject and record name. No e-mail.

	The subject is None when the member has no identity link of the platform realm yet. The number
	of queries does not grow with the number of members.
	"""
	# The memberships are system data. The callers check the caller's role (exception to G-3).
	# list-limit: the comparison needs every active membership. A cut list would hide a difference.
	memberships = frappe.get_all(
		enterprise_membership.MEMBERSHIP_DOCTYPE,
		filters={"status": enterprise_membership.ACTIVE},
		fields=["name", "user", "organization"],
		order_by="organization asc, name asc",
	)
	memberships = [row for row in memberships if row.organization and row.user and row.user != "Guest"]
	if not memberships:
		return []
	subjects = _subjects(sorted({row.user for row in memberships}), site_settings.issuer())
	return [
		{"organization": row.organization, "subject": subjects.get(row.user), "membership": row.name}
		for row in memberships
	]


def membership_report() -> dict:
	"""The list that `atonota-login compare-memberships` compares with Keycloak (CC-P183).

	`organizations` holds every organisation of the site, also one whose memberships all ended. So
	the command also reports Keycloak members of such an organisation.
	"""
	return {"organizations": source_organizations(), "members": membership_entries()}


@frappe.whitelist(methods=["GET"])
def active_memberships() -> dict:
	"""Active organisation memberships for the comparison command. `System Manager` only. Read only."""
	frappe.only_for(enterprise_membership.APPROVER_ROLE)
	if not frappe.has_permission(enterprise_membership.MEMBERSHIP_DOCTYPE, "read"):
		frappe.throw(
			_("You cannot read the organisation memberships.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	return membership_report()


def export_memberships(path: str) -> int:
	"""Write `active_memberships` to `path` with mode 0600. Returns the number of members."""
	frappe.only_for(enterprise_membership.APPROVER_ROLE)
	report = membership_report()
	_write_private(path, report)
	return len(report["members"])
