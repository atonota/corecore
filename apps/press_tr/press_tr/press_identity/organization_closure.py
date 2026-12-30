# SPDX-License-Identifier: AGPL-3.0
"""CC-30: a closed organization stops new sign-ins and its open sessions.

identity-sync calls ``press_tr.api.identity.close_organization``. Press disables the Team. Its sites
stay until the withdrawal period ends (CC-P762), then they are archived after offsite backup. Sessions
of people with no other open organization are revoked. Sign-in and remaining sessions are refused.
People who also belong to another open organization keep those sessions. One record keeps the result.
"""

import json
import frappe
from frappe import _
from frappe.utils import now_datetime

from press_tr.press_identity.closure_periods import deletion_date, withdrawal_end
from press_tr.press_identity.sessions import SESSION_MAPPING_DOCTYPE, session_mapping_pages

CLOSURE_DOCTYPE = "PTR Organization Closure"
# Press reads the selected team from this header (press/utils/__init__.py, get_current_team).
TEAM_HEADER = "X-Press-Team"
LOGOUT_PATHS = frozenset({"/api/method/logout", "/api/v1/method/logout", "/api/v2/method/logout"})
CLOSURE_REASON = "Organization closed"
# Set only while ClosureArchive.finish archives a site with a verified offsite backup.
CLOSURE_ARCHIVE_FLAG = "ptr_closure_archive_site"


def deny() -> None:
	frappe.throw(_("This organization is closed.", context="press_tr"), frappe.PermissionError)


def team_users(team: str) -> set[str]:
	"""The owner and the members of one team."""
	# list-limit: the members of one team.
	members = frappe.get_all("Team Member", filters={"parent": team, "parenttype": "Team"}, pluck="user")
	owner = frappe.db.get_value("Team", team, "user")
	return {user for user in (owner, *members) if user}


def user_teams(user: str) -> set[str]:
	"""Every team the person owns or belongs to, open or closed."""
	# list-limit: the team memberships of one person.
	teams = set(frappe.get_all("Team Member", filters={"user": user, "parenttype": "Team"}, pluck="parent"))
	# list-limit: the teams one person owns.
	teams.update(frappe.get_all("Team", filters={"user": user}, pluck="name"))
	return teams


def open_teams(user: str, *, exclude: frozenset[str] = frozenset()) -> set[str]:
	teams = user_teams(user) - exclude
	if not teams:
		return set()
	# list-limit: the teams of one person.
	return set(frappe.get_all("Team", filters={"name": ["in", sorted(teams)], "enabled": 1}, pluck="name"))


def closed_teams(teams: set[str]) -> set[str]:
	"""The teams that a CC-30 closure closed and that are still disabled.

	Press disables a team for other reasons too, for example its own account disable flow. Those
	teams have no closure record, so their people keep Press's own reactivation path.
	"""
	if not teams:
		return set()
	# list-limit: the closure records of one person's teams.
	recorded = set(frappe.get_all(CLOSURE_DOCTYPE, filters={"team": ["in", sorted(teams)]}, pluck="team"))
	if not recorded:
		return set()
	# list-limit: the teams of one person.
	return set(frappe.get_all("Team", filters={"name": ["in", sorted(recorded)], "enabled": 0}, pluck="name"))


def only_closed_teams(user: str) -> bool:
	"""True when the person belongs to teams and a closure closed every one of them."""
	teams = user_teams(user)
	return bool(teams) and closed_teams(teams) == teams


def require_open_organization(user: str) -> None:
	"""The sign-in callback calls this before it opens a Press session."""
	if only_closed_teams(user):
		deny()


def guard_request() -> None:
	"""Auth hook: a remaining session of a closed organization does not work."""
	user = frappe.session.user
	if user in {"Guest", "Administrator"} or frappe.local.flags.press_identity_sync:
		return
	request = getattr(frappe, "request", None)
	if request is not None and request.path.rstrip("/") in LOGOUT_PATHS:
		return
	team = frappe.get_request_header(TEAM_HEADER)
	if isinstance(team, str) and team and closed_teams({team}):
		deny()
	if only_closed_teams(user):
		deny()


class FrappeSessionStore:
	"""Open Frappe sessions of one person and their Keycloak session mappings."""

	PAGE_SIZE = 100

	def revoke_all(self, user: str) -> int:
		"""Delete the person's sessions in the closure transaction.

		frappe.sessions.delete_session commits after each session. That would commit the closure
		halfway and release the Team lock. Like anonymization.close_account, this deletes the
		rows in the open transaction and clears the session cache after the commit.
		"""
		from press_tr.press_identity.anonymization import clear_session_cache

		table = frappe.qb.DocType("Sessions")
		count = 0
		while sessions := (
			frappe.qb.from_(table)
			.select(table.sid)
			.where(table.user == user)
			.orderby(table.sid)
			.limit(self.PAGE_SIZE)
			.run(pluck=True)
		):
			frappe.db.delete("Sessions", {"sid": ["in", sessions]})
			frappe.db.after_commit.add(lambda sids=tuple(sessions): clear_session_cache(user, sids))
			count += len(sessions)
		frappe.db.after_commit.add(lambda: clear_session_cache(user, ()))
		return count

	def forget_mappings(self, user: str) -> None:
		# list-limit: the identity links of one person.
		for link in frappe.get_all("PTR Identity Link", filters={"user": user}, pluck="name"):
			for names in session_mapping_pages({"identity_link": link}):
				for name in names:
					# ignore-permissions: a verified identity-sync closure removes the internal session mappings of a person whose every organization is closed.
					frappe.delete_doc(SESSION_MAPPING_DOCTYPE, name, ignore_permissions=True)


class OrganizationClosure:
	"""Closes one organization's Team and records the result."""

	def __init__(self, sessions: FrappeSessionStore | None = None, clock=now_datetime):
		self.sessions = sessions or FrappeSessionStore()
		self.clock = clock

	def close(self, team: str, organization_id: str) -> dict:
		was_open = bool(frappe.db.get_value("Team", team, "enabled"))
		frappe.db.set_value("Team", team, "enabled", 0)
		revoked, kept = 0, 0
		closed = frozenset({team})
		for user in sorted(team_users(team)):
			if open_teams(user, exclude=closed):
				# The person still works in another open organization. Press refuses this
				# team for that session, and guard_request refuses its header.
				kept += 1
				continue
			revoked += self.sessions.revoke_all(user)
			self.sessions.forget_mappings(user)
		return self.record(team, organization_id, revoked, kept, was_open=was_open)

	def record(self, team: str, organization_id: str, revoked: int, kept: int, *, was_open: bool) -> dict:
		existing = frappe.db.get_value(
			CLOSURE_DOCTYPE,
			{"team": team},
			["name", "revoked_session_count", "kept_member_count", "closed_at"],
			as_dict=True,
		)
		if existing and not was_open:
			# A repeated event keeps the first record. It adds only sessions that it revoked now.
			if revoked:
				frappe.db.set_value(
					CLOSURE_DOCTYPE,
					existing.name,
					"revoked_session_count",
					existing.revoked_session_count + revoked,
				)
			return self.summary(team, existing.name, revoked, kept, existing.closed_at, repeated=True)
		closed_at = self.clock()
		# Two Press Settings periods set the deletion date (CC-P760): the withdrawal period, then
		# the backup erasure period. The date is never earlier than six calendar months after
		# closure. The sites stay in place in the withdrawal period. start_due_archives archives them
		# after it, once their offsite backup is verified. The erasure deletes the backups after
		# the date unless a legal hold keeps them. Each period must be positive.
		# See press_tr.press_identity.closure_periods.
		# list-limit: only sites owned by this team at closure.
		sites = frappe.get_all("Site", filters={"team": team, "status": ["!=", "Archived"]}, pluck="name")
		values = {
			"organization_id": organization_id,
			"closed_at": closed_at,
			"delete_on": deletion_date(closed_at),
			"pending_backups": json.dumps(dict.fromkeys(sites)),
			"revoked_session_count": revoked,
			"kept_member_count": kept,
		}
		if existing:
			# Reopening must not lift a legal hold.
			frappe.db.set_value(CLOSURE_DOCTYPE, existing.name, values)
			record = existing.name
		else:
			doc = frappe.get_doc({"doctype": CLOSURE_DOCTYPE, "team": team, "legal_hold": 0, **values})
			# ignore-permissions: verified identity-sync writes an internal closure record.
			doc.insert(ignore_permissions=True)
			record = doc.name
		return self.summary(team, record, revoked, kept, closed_at, repeated=False)

	@staticmethod
	def summary(team: str, record: str, revoked: int, kept: int, closed_at, *, repeated: bool) -> dict:
		# identity-sync passes withdraw_until to set_company_status, so the site uses Press's period.
		return {
			"withdraw_until": withdrawal_end(closed_at).isoformat(),
			"team": team,
			"closed": True,
			"closure": record,
			"revoked_sessions": revoked,
			"kept_members": kept,
			"repeated": repeated,
		}


def guard_archive_job(doc, method=None):
	"""CC-P762 (Agent Job before_insert): only the closure archives a closed team's site.

	Press's archive_suspended_sites job and a manual archive both create an "Archive Site" Agent
	Job. While a closed team's site waits in its closure, that job is refused. ClosureArchive.finish
	archives it after the withdrawal period and a verified offsite backup.
	"""
	if doc.job_type != "Archive Site" or not doc.site or frappe.flags.get(CLOSURE_ARCHIVE_FLAG) == doc.site:
		return
	team = frappe.db.get_value("Site", doc.site, "team")
	if not team or frappe.db.get_value("Team", team, "enabled") != 0:
		return
	row = frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, ["pending_backups"], as_dict=True)
	if row and doc.site in json.loads(row.pending_backups or "{}"):
		frappe.throw(
			_(
				"This site belongs to a closed organization. It is archived only after the withdrawal "
				"period and a verified offsite backup.",
				context="press_tr",
			),
			frappe.PermissionError,
		)


def on_remote_file(doc, method=None):
	"""Press links Remote Files with db.set_value, after insertion and before commit."""
	if doc.site:
		queue_completion(doc.site)


def on_backup_update(doc, method=None):
	if doc.status == "Failure":
		queue_completion(doc.site)


def queue_completion(site):
	team = frappe.db.get_value("Site", site, "team")
	if team:
		row = frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, ["pending_backups"], as_dict=True)
		if row and json.loads(row.pending_backups or "{}").get(site):
			frappe.enqueue(process_site, team=team, site=site, enqueue_after_commit=True)


def start_due_archives() -> list[str]:
	"""Start the offsite backup of every closed team whose withdrawal period has ended.

	A backup that a closure started before CC-P762 is checked again, so its site is archived after
	the period. A repeated run starts no second backup.
	"""
	now = now_datetime()
	cutoff = now - (withdrawal_end(now) - now)
	# list-limit: the closures whose withdrawal period ended.
	rows = frappe.get_all(
		CLOSURE_DOCTYPE, filters={"closed_at": ["<=", cutoff]}, fields=["team", "pending_backups"]
	)
	queued = []
	for row in rows:
		for site, backup in json.loads(row.pending_backups or "{}").items():
			frappe.enqueue(process_site, team=row.team, site=site, start=backup is None, enqueue_after_commit=True)
			queued.append(site)
	return queued


def process_site(team: str, site: str, start: bool = False):
	"""Serialize with reopen and other file notifications. Only consume our own backup."""
	if frappe.db.get_value("Team", team, "enabled", for_update=True) != 0:
		return
	fields = ["name", "pending_backups", "closed_at"]
	row = frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, fields, as_dict=True, for_update=True)
	if not row or now_datetime() < withdrawal_end(row.closed_at):
		# The customer may still withdraw. The site and its data stay in place, also for a backup
		# that a closure started before CC-P762.
		return
	pending = json.loads(row.pending_backups or "{}")
	if site not in pending or start != (pending[site] is None):
		return
	document = frappe.get_doc("Site", site, for_update=True)
	if document.team != team or document.status == "Archived":
		return
	# The identity-sync account cannot create Site Backup records. Run Press operations
	# only inside this private worker, after locking the closed team and its site.
	previous = frappe.session.user
	try:
		frappe.set_user("Administrator")
		archive = ClosureArchive(document)
		if start:
			pending[site] = archive.request_offsite_copy()
		elif archive.finish(frappe.get_doc("Site Backup", pending[site])):
			del pending[site]
		else:
			return
		frappe.db.set_value(CLOSURE_DOCTYPE, row.name, "pending_backups", json.dumps(pending))
	finally:
		frappe.set_user(previous)


class ClosureArchive:
	"""Use Press's Site API. A submitted backup is not yet a verified copy."""

	def __init__(self, site):
		self.site = site

	def request_offsite_copy(self) -> str:
		try:
			return self.site.backup(with_files=True, offsite=True, force=True).name
		except Exception:
			# Let the worker roll back any partially created Press records.
			frappe.log_error(
				title=_("Organization closure backup failed", context="press_tr"), message=self.site.name
			)
			raise

	def finish(self, backup) -> bool:
		if backup.status in ("Pending", "Running"):
			return False
		if (
			backup.site == self.site.name
			and backup.status == "Success"
			and backup.offsite
			and backup.with_files
			and backup.files_availability == "Available"
			and backup.remote_database_file
			and backup.remote_private_file
			and backup.remote_public_file
		):
			frappe.flags[CLOSURE_ARCHIVE_FLAG] = self.site.name
			try:
				self.site.archive(reason=CLOSURE_REASON, create_offsite_backup=False)
			finally:
				frappe.flags.pop(CLOSURE_ARCHIVE_FLAG, None)
		else:
			frappe.log_error(
				title=_("Organization closure backup failed", context="press_tr"),
				message=f"{self.site.name}: {backup.name}",
			)
		return True
