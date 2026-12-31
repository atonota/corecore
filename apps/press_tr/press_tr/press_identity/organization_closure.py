# SPDX-License-Identifier: AGPL-3.0
"""CC-30: a closed organization stops new sign-ins and its open sessions.

identity-sync calls ``press_tr.api.identity.close_organization``. Press disables the Team. Its sites
stay until the withdrawal period ends (CC-P762), then they are archived after offsite backup. Sessions
of people with no other open organization are revoked. Sign-in and remaining sessions are refused.
People who also belong to another open organization keep those sessions. One record keeps the result.
"""

import json
from contextlib import contextmanager
from datetime import datetime
from importlib import import_module

import frappe
from frappe import _
from frappe.utils import now_datetime

from press_tr.press_identity.closure_periods import (
	CONTRACT_MONTHS,
	WITHDRAWAL_DAYS,
	add_calendar_months,
	deletion_date,
	period_days,
	withdrawal_end,
	withdrawal_end_utc,
)
from press_tr.press_identity.sessions import SESSION_MAPPING_DOCTYPE, session_mapping_pages

CLOSURE_DOCTYPE = "PTR Organization Closure"
# Press reads the selected team from this header (press/utils/__init__.py, get_current_team).
TEAM_HEADER = "X-Press-Team"
LOGOUT_PATHS = frozenset({"/api/method/logout", "/api/v1/method/logout", "/api/v2/method/logout"})
CLOSURE_REASON = "Organization closed"
# Set only while ClosureArchive.finish archives a site with a verified offsite backup.
CLOSURE_ARCHIVE_FLAG = "ptr_closure_archive_site"
# Press v0.154.1 picks at most 15 suspended sites per run of this job (press/press/doctype/site/site.py).
PRESS_ARCHIVE_JOB = "press.press.doctype.site.site.archive_suspended_sites"
# Press v0.154.1 keeps a Site Migration in these statuses while its steps run (site_migration.py).
ONGOING_MIGRATION = ["Pending", "Running"]
# Press v0.154.1 suspends a disabled team's sites with these reasons (press/audit.py:636, team.py:404).
CLOSURE_SUSPEND_REASONS = frozenset({"Disabled Team", "Account disabled"})
WITHDRAWAL_REASON = "Organization closure withdrawn"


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
	teams have no open closure record, so their people keep Press's own reactivation path. A
	withdrawn closure has no deletion date (CC-P762).
	"""
	if not teams:
		return set()
	# list-limit: the closure records of one person's teams.
	recorded = set(
		frappe.get_all(
			CLOSURE_DOCTYPE, filters={"team": ["in", sorted(teams)], "delete_on": ["is", "set"]}, pluck="team"
		)
	)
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
	if user == "Guest":
		return
	if user == "Administrator" or frappe.local.flags.press_identity_sync:
		return guard_backup_request()
	request = getattr(frappe, "request", None)
	if request is not None and request.path.rstrip("/") in LOGOUT_PATHS:
		return
	team = frappe.get_request_header(TEAM_HEADER)
	if isinstance(team, str) and team and closed_teams({team}):
		deny()
	if only_closed_teams(user):
		deny()
	guard_backup_request()


def guard_backup_request() -> None:
	"""CC-P764: protect direct links independently of the filtered list."""
	# request_policy resolves the callable for cmd, overrides and v1/v2 route spellings.
	resolved = getattr(frappe.local, "press_request_target", None)
	if not resolved or getattr(resolved[0], "__module__", "") != "press.api.site":
		return
	if getattr(resolved[0], "__name__", "") != "get_backup_link":
		return
	site = frappe.form_dict.get("name")
	backup = frappe.form_dict.get("backup")
	if not isinstance(backup, str) or not backup:
		deny()
	SiteBackupAccess(site).check_permission(backup)


class SiteBackupAccess:
	"""Apply the same closure restrictions to Press lists and individual backup links."""

	def __init__(self, site: str):
		self.site = site

	def check_permission(self, backup: str | None = None) -> None:
		if not frappe.session.user or frappe.session.user == "Guest":
			deny()
		if not isinstance(self.site, str) or not self.site:
			deny()
		# Press 0.154.1 may return a permanent link. It cannot enforce the deadline.
		if closure_backup_deadline(self.site, backup) is not None:
			deny()

	def visible_copies(self, rows: list[dict]) -> list[dict]:
		"""A transfer can leave copies belonging to a previous team."""
		if not rows:
			return rows
		# list-limit: only the records returned by Press for this site.
		owners = frappe.get_all(
			"Site Backup",
			filters={"site": self.site, "name": ["in", [row["name"] for row in rows]]},
			fields=["name", "team"],
		)
		by_name = {row["name"]: row["team"] for row in owners if row["team"]}
		closed = closed_teams(set(by_name.values()))
		return [row for row in rows if row["name"] in by_name and by_name[row["name"]] not in closed]


@frappe.whitelist(methods=["GET", "POST"])
def site_backups(name: str) -> list[dict]:
	"""Filter the existing Press list without extending the caller's access or its page size."""
	from press.api.site import backups

	from press_tr.press_identity.request_policy import API_PREFIXES

	# Only the original route is public. Press 0.154.1 can include config URLs in these rows.
	if frappe.request.path.rstrip("/") not in {prefix + "press.api.site.backups" for prefix in API_PREFIXES}:
		deny()
	access = SiteBackupAccess(name)
	access.check_permission()
	# Invoke the decorated function directly so Press still checks Site access, applies both
	# limits and chooses the fields and order.
	return access.visible_copies(backups(name=name))


def closure_backup_deadline(site: str, backup: str | None = None) -> datetime | None:
	"""Return the closed site's exclusive cutoff, or None for ordinary Press permissions.

	This is an eligibility check only. It never returns a file, link, key or site configuration.
	"""
	document = frappe.db.get_value("Site", site, ["team", "status"], as_dict=True)
	if not document or not document.team:
		deny()
	team = document.team
	record = frappe.db.get_value(
		CLOSURE_DOCTYPE,
		{"team": team},
		["closed_at", "withdraw_until", "delete_on", "pending_backups"],
		as_dict=True,
	)
	if not record or not record.delete_on:
		if backup:
			# A direct link can name a copy outside the Press list, even an unavailable one.
			owner = frappe.db.get_value("Site Backup", {"site": site, "name": backup}, "team")
			if not owner or closed_teams({owner}):
				deny()
		return None

	from press.utils import is_admin_user, is_team_owner

	from press_tr.press_identity.customer import signed_in_customer

	user = frappe.session.user
	if user in {"Guest", "Administrator"} or frappe.local.flags.press_identity_sync:
		deny()
	signed_in_customer({"name", "backup", "file"})
	if team not in user_teams(user) or not open_teams(user):
		deny()
	if not (is_team_owner(team) or is_admin_user(team)):
		deny()
	if document.status == "Archived" or frappe.db.get_value("Team", team, "enabled") != 0:
		deny()
	try:
		pending = json.loads(record.pending_backups or "{}")
	except (TypeError, ValueError):
		deny()
	if not isinstance(pending, dict) or site not in pending:
		deny()
	if not isinstance(record.closed_at, datetime) or now_datetime() < record.closed_at:
		deny()
	if not isinstance(record.withdraw_until, datetime):
		deny()
	refuse_late_withdrawal(record.withdraw_until)
	return record.withdraw_until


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
		was_open = bool(frappe.db.get_value("Team", team, "enabled", for_update=True))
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
			["name", "revoked_session_count", "closed_at", "withdraw_until", "delete_on"],
			as_dict=True,
			for_update=True,
		)
		# A withdrawn closure has no deletion date. A later closure starts again from its own day.
		if existing and not was_open and existing.delete_on:
			# A repeated event keeps the first record. It adds only sessions that it revoked now.
			if revoked:
				frappe.db.set_value(
					CLOSURE_DOCTYPE,
					existing.name,
					"revoked_session_count",
					existing.revoked_session_count + revoked,
				)
			end = existing.withdraw_until
			if not end:
				# A broken setting can be repaired after closure. Never restart the clock.
				delete_on, end = closure_dates(existing.closed_at)
				if end:
					frappe.db.set_value(
						CLOSURE_DOCTYPE,
						existing.name,
						{"withdraw_until": end, "delete_on": max(existing.delete_on, delete_on)},
					)
			return self.summary(team, existing.name, revoked, kept, end, repeated=True)
		closed_at = self.clock()
		delete_on, end = closure_dates(closed_at)
		# Two Press Settings periods set the deletion date (CC-P760): the withdrawal period, then
		# the backup erasure period. The date is never earlier than six calendar months after
		# closure. The sites stay in place in the withdrawal period. start_due_archives archives them
		# after it, once their offsite backup is verified. The last archive moves the date (CC-P763).
		# The erasure deletes the backups after the date unless a legal hold keeps them. Each period
		# must be positive. See press_tr.press_identity.closure_periods.
		# list-limit: only sites owned by this team at closure.
		sites = frappe.get_all("Site", filters={"team": team, "status": ["!=", "Archived"]}, pluck="name")
		values = {
			"organization_id": organization_id,
			"closed_at": closed_at,
			"withdraw_until": end,
			"delete_on": delete_on,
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
		return self.summary(team, record, revoked, kept, end, repeated=False)

	@staticmethod
	def summary(team: str, record: str, revoked: int, kept: int, end, *, repeated: bool) -> dict:
		# identity-sync passes withdraw_until to set_company_status, so the site uses Press's period.
		return {
			"withdraw_until": withdrawal_end_utc(end) if end else None,
			"team": team,
			"closed": True,
			"closure": record,
			"revoked_sessions": revoked,
			"kept_members": kept,
			"repeated": repeated,
		}


def closure_dates(closed_at) -> tuple:
	"""The deletion date and the local end of the withdrawal period.

	A broken period must not stop the closure: access still closes. The site gets no end and keeps
	the company out. The backups stay at least until the contract floor. The error is logged.
	"""
	try:
		end = withdrawal_end(closed_at)
		return deletion_date(closed_at, end), end
	except (frappe.ValidationError, OverflowError):
		frappe.log_error(title=_("Organization closure period is invalid", context="press_tr"))
		return add_calendar_months(closed_at.date(), CONTRACT_MONTHS), None


@frappe.whitelist(methods=["POST"])
def reactivate_account() -> str:
	"""Press dashboard: only the signed-in owner can reactivate their own disabled account.

	Press v0.154.1 Team.enable_account unsuspends every site before it saves the team.
	For a pending closure, let on_team_update handle only closure suspensions instead.
	"""
	owner = frappe.session.user
	if not owner or owner in {"Guest", "Administrator"}:
		deny()
	# Press's get_disabled_team_of_user excludes child teams and any owner of an open
	# account. Lock the same owner's root accounts and refuse an ambiguous target too.
	accounts = frappe.db.get_values(
		"Team",
		{"user": owner, "parent_team": ("is", "not set")},
		"name",
		for_update=True,
		pluck=True,
		limit=2,
	)
	if len(accounts) != 1:
		deny()
	name = accounts[0]
	team = frappe.get_doc("Team", name, for_update=True)
	if team.user != owner or team.enabled or team.parent_team:
		deny()
	closure = frappe.db.get_value(
		CLOSURE_DOCTYPE, {"team": name}, ["withdraw_until", "delete_on"], as_dict=True, for_update=True
	)
	closing = closure and closure.delete_on
	if closing:
		refuse_late_withdrawal(closure.withdraw_until)

	# As in press.api.account.reactivate_account, the disabled owner has no Team permissions.
	# The team is already locked and verified. Restore the entire session even on failure.
	session, form = frappe.session.copy(), frappe.form_dict.copy()
	try:
		frappe.set_user("Administrator")
		if closing:
			team.enabled = True
			team.save()
			team.add_comment("Info", "enabled account")
		else:
			team.enable_account()
	finally:
		frappe.set_user(owner)
		frappe.session.update(session)
		frappe.form_dict.update(form)
	return name


def on_team_update(doc, method=None):
	"""CC-P762 (Team on_update): a withdrawal opens the team again and clears its closure.

	The record stays for its legal hold and counts. Without sites and a deletion date it archives
	and erases nothing, and a later closure starts from its own day. After the withdrawal period, or
	with a period that cannot be read, the save is refused: the Team form and Press's
	reactivate_account cannot open the team, and the closure keeps its date. Before the guard goes,
	the sites that Press suspended for the disabled team are unsuspended like Press's enable_account
	does. If that fails, the error rolls the Team save back, so the closure and its guard stay.
	"""
	if not doc.enabled or not doc.has_value_changed("enabled"):
		return
	row = frappe.db.get_value(
		CLOSURE_DOCTYPE,
		{"team": doc.name},
		["name", "withdraw_until", "delete_on"],
		as_dict=True,
		for_update=True,
	)
	if not row:
		return
	if row.delete_on:
		refuse_late_withdrawal(row.withdraw_until)
		# list-limit: the suspended sites of one team.
		suspended = frappe.get_all("Site", filters={"team": doc.name, "status": "Suspended"}, pluck="name")
		now = now_datetime()
		for site in suspended:
			document = frappe.get_doc("Site", site, for_update=True)
			if document.team != doc.name or document.status != "Suspended":
				continue
			if closure_suspension(site):
				document.unsuspend(WITHDRAWAL_REASON)
			else:
				# Press archives a site 21 days after its suspension. The customer, for example with
				# an unpaid invoice, gets that time again from the withdrawal.
				frappe.db.set_value("Site", site, "suspended_at", now, update_modified=False)
	frappe.db.set_value(CLOSURE_DOCTYPE, row.name, {"pending_backups": "{}", "delete_on": None})


def refuse_late_withdrawal(end) -> None:
	try:
		# A broken setting still blocks withdrawal. A valid change affects only new closures.
		period_days(WITHDRAWAL_DAYS)
		ended = not end or now_datetime() >= end
	except frappe.ValidationError:
		ended = True
	if ended:
		frappe.throw(
			_("The withdrawal period has ended. The organization stays closed.", context="press_tr"),
			frappe.PermissionError,
		)


def closure_suspension(site: str) -> bool:
	"""True when the last suspension of the site came from a disabled team.

	The customer may have disabled the account before the closure, so the date does not matter.
	A site suspended for another reason, for example an unpaid invoice, stays suspended.
	"""
	reason = frappe.db.get_value(
		"Site Activity",
		{"site": site, "action": "Suspend Site"},
		"reason",
		order_by="creation desc",
		for_update=True,
	)
	return reason in CLOSURE_SUSPEND_REASONS


def waiting_sites(team: str, pending_backups) -> set[str]:
	"""The sites of a disabled team that wait in its closure. Only the closure archives them."""
	if not team or frappe.db.get_value("Team", team, "enabled") != 0:
		return set()
	return set(json.loads(pending_backups or "{}"))


def closing_sites() -> list[str]:
	# list-limit: the open closures. Each lists only the sites of one team.
	rows = frappe.get_all(
		CLOSURE_DOCTYPE, filters={"delete_on": ["is", "set"]}, fields=["team", "pending_backups"]
	)
	return sorted(set().union(*(waiting_sites(row.team, row.pending_backups) for row in rows)))


@contextmanager
def closing_sites_left_out():
	"""Press's archive job selects 15 suspended sites per run. A refused closing site would come
	first again in every run and block the others, so its Site query leaves them out."""
	closing = closing_sites()
	from_ = frappe.qb.from_

	def press_tr_from(table, *args, **kwargs):
		query = from_(table, *args, **kwargs)
		if closing and getattr(table, "_table_name", None) == "tabSite":
			query = query.where(table.name.notin(closing))
		return query

	frappe.qb.from_ = press_tr_from
	try:
		yield
	finally:
		frappe.qb.from_ = from_


def before_job(method=None, kwargs=None, transaction_type=None, **_hook_arguments) -> None:
	"""CC-P762: run Press's archive job with the closing sites left out. Press code is not changed."""
	if (kwargs or {}).get("job_type") != PRESS_ARCHIVE_JOB:
		return
	module_name, name = PRESS_ARCHIVE_JOB.rsplit(".", 1)
	module = import_module(module_name)
	press_job = getattr(module, name)
	if getattr(press_job, "press_tr_wrapped", False):
		return

	def run_outside_closures():
		with closing_sites_left_out():
			return press_job()

	run_outside_closures.press_tr_wrapped = True
	setattr(module, name, run_outside_closures)


def guard_archive_job(doc, method=None):
	"""CC-P762 (Agent Job before_insert): only the closure archives a closed team's site.

	Press's archive_suspended_sites job and a manual archive both create an "Archive Site" Agent
	Job. While a closed team's site waits in its closure, that job is refused. ClosureArchive.finish
	archives it after the withdrawal period and a verified offsite backup. A site migration archives
	only the old copy on its source bench, so its job goes on and the migration finishes. A failed
	migration removes its half copy on the destination bench. The site's own bench is never archived
	that way.
	"""
	if doc.job_type != "Archive Site" or not doc.site or frappe.flags.get(CLOSURE_ARCHIVE_FLAG) == doc.site:
		return
	team = frappe.db.get_value("Site", doc.site, "team")
	row = (
		frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, ["pending_backups"], as_dict=True)
		if team
		else None
	)
	if row and doc.site in waiting_sites(team, row.pending_backups):
		bench = getattr(doc, "bench", None)
		if bench and migration_copy(doc.site, bench):
			return
		frappe.throw(
			_(
				"This site belongs to a closed organization. It is archived only after the withdrawal "
				"period and a verified offsite backup.",
				context="press_tr",
			),
			frappe.PermissionError,
		)


def migration_copy(site: str, bench: str) -> bool:
	"""True for a copy that an ongoing Site Migration of the site removes on its own bench."""
	ongoing = {"site": site, "status": ["in", ONGOING_MIGRATION]}
	if frappe.db.exists("Site Migration", {**ongoing, "source_bench": bench}):
		return True
	# Press v0.154.1 archives the destination copy when a migration fails (site_migration.py:449-462
	# and :679-684). It must not be the copy that the Site record names.
	return frappe.db.get_value("Site", site, "bench") != bench and bool(
		frappe.db.exists("Site Migration", {**ongoing, "destination_bench": bench})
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
	period_days(WITHDRAWAL_DAYS)
	# list-limit: the closures whose withdrawal period ended.
	rows = frappe.get_all(
		CLOSURE_DOCTYPE,
		filters={"withdraw_until": ["<=", now], "delete_on": ["is", "set"]},
		fields=["team", "pending_backups"],
	)
	queued = []
	for row in rows:
		for site, backup in json.loads(row.pending_backups or "{}").items():
			frappe.enqueue(
				process_site, team=row.team, site=site, start=backup is None, enqueue_after_commit=True
			)
			queued.append(site)
	return queued


def process_site(team: str, site: str, start: bool = False):
	"""Serialize with reopen and other file notifications. Only consume our own backup."""
	if frappe.db.get_value("Team", team, "enabled", for_update=True) != 0:
		return
	fields = ["name", "pending_backups", "closed_at", "withdraw_until", "delete_on"]
	row = frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, fields, as_dict=True, for_update=True)
	if not row or not row.delete_on or not row.withdraw_until or now_datetime() < row.withdraw_until:
		# The customer may still withdraw. The site and its data stay in place, also for a backup
		# that a closure started before CC-P762.
		return
	period_days(WITHDRAWAL_DAYS)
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
		else:
			outcome = archive.finish(frappe.get_doc("Site Backup", pending[site]))
			if outcome == ClosureArchive.WAITING:
				return
			if outcome == ClosureArchive.ARCHIVED:
				del pending[site]
			else:
				# No verified closure backup: the site stays listed and guarded. The next
				# start_due_archives run takes a new offsite backup.
				pending[site] = None
		values = {"pending_backups": json.dumps(pending)}
		if not pending:
			values["delete_on"] = deletion_after_archive(row)
		frappe.db.set_value(CLOSURE_DOCTYPE, row.name, values)
	finally:
		frappe.set_user(previous)


def deletion_after_archive(row):
	"""CC-P763: the last site is archived today, so the backup erasure period starts today.

	A broken period keeps the current date and logs the error. The archive itself stays done.
	"""
	from press_tr.press_identity.closure_periods import archived_deletion_date

	try:
		return archived_deletion_date(row.closed_at, now_datetime().date(), row.delete_on)
	except (frappe.ValidationError, OverflowError):
		frappe.log_error(title=_("Organization closure period is invalid", context="press_tr"))
		return row.delete_on


class ClosureArchive:
	"""Use Press's Site API. A submitted backup is not yet a verified copy."""

	WAITING, ARCHIVED, FAILED = "waiting", "archived", "failed"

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

	def finish(self, backup) -> str:
		if backup.status in ("Pending", "Running"):
			return self.WAITING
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
			return self.ARCHIVED
		frappe.log_error(
			title=_("Organization closure backup failed", context="press_tr"),
			message=f"{self.site.name}: {backup.name}",
		)
		return self.FAILED
