"""Account deletion on the tenant site (PROJE-KAYDI.md O-27, docs/sozlesmeler.md section 7, anonymization rules).

Three steps, all safe to repeat:

1. `disable_step` closes the account: the user is disabled, API keys and stored secrets are deleted,
   the deletion is recorded and committed. Then every session is closed page by page.
   Frappe commits once per closed session (frappe/sessions.py:96) and returns at most 100 sessions per
   query (frappe/sessions.py:76). Closing them after the commit keeps the record safe.
2. `anonymize_step` removes the personal data, renames the user to an anonymous name and deletes the
   identity link, so the raw `sub` is gone. No session is left, so no Frappe call commits early.
3. `finish_step` replaces the old address in `owner` and `modified_by` of every table, then sets the
   record to “Anonymized”. It can take minutes, so a job runs it. The request waits a short time for it.
   While it is not finished the caller gets 409 `AnonymizationPending` and asks again. Such a request
   also starts a lost job again. Until then the record keeps the old address, because the job needs it.

The deletion record keeps only the HMAC-SHA256 digest of `(iss, sub)` (`identity_hash`). Provisioning,
enabling and e-mail changes check it before altering data. All paths use the same lock order:
existing User first, then the identity link and the deletion record.

Frappe's “Personal Data Deletion Request” is not used. Its engine replaces the full name in every row of
some tables (personal_data_deletion_request.py:317), which could change another person's text.
`kimlik.anonymization_scope` changes only rows bound to the user.
"""

import hashlib
import hmac
import time

import frappe
from frappe import _
from frappe.model.rename_doc import rename_doc
from frappe.sessions import delete_session, get_sessions_to_clear
from frappe.utils import now_datetime
from frappe.utils.password import delete_all_passwords_for

from platform_core.identity import anonymization_scope, keycloak_session, provisioning
from platform_core.identity.exceptions import (
	AnonymizationPending,
	DeletionKeyMissing,
	IdentityConflict,
	IdentityDeleted,
	IdentityNotFound,
)
from platform_core.privacy import legal_hold
from platform_core.session_storage import stored_sid_argument

DELETION = "PLT Identity Deletion"
DISABLED = "Disabled"
RENAMED = "Renamed"
ANONYMIZED = "Anonymized"
ON_LEGAL_HOLD = "On Legal Hold"
PROTECTED_USERS = ("Administrator", "Guest")
KEY_SETTING = "kimlik_deletion_hmac_key"
ANON_DOMAIN = "deleted.invalid"
FINISH_JOB = "platform_core.identity.anonymization.finish_step"
FINISH_TIMEOUT_SECONDS = 36000
# Three pending checks must fit in identity-sync's five-second settlement budget.
FINISH_WAIT_SECONDS = 0.5
FINISH_POLL_SECONDS = 0.1
INSPECT_PAGE_SIZE = 500


def identity_hash(issuer: str, subject: str) -> str:
	key = frappe.conf.get(KEY_SETTING)
	if not key:
		frappe.throw(
			_("The deletion key is not configured: {0}", context="platform_core.identity").format(
				KEY_SETTING
			),
			DeletionKeyMissing,
		)
	message = f"{issuer}\n{subject}".encode()
	return hmac.new(str(key).encode(), message, hashlib.sha256).hexdigest()


def lock_identity(
	issuer: str,
	subject: str,
	*,
	require_key: bool = True,
	candidate_user: str | None = None,
	lock_user_link: bool = False,
) -> tuple[frappe._dict | None, frappe._dict | None]:
	"""Locks the existing User, then the identity link, then the deletion record.

	Frappe renames the User before updating its link fields. Follow the same order.

	Sign-in may skip the deletion record if the deletion key is missing.
	Identity changes still fail with 503 when the key is missing.
	"""
	filters = {"issuer": issuer, "subject": subject}
	linked_user = frappe.db.get_value(provisioning.LINK, filters, "user")
	user = linked_user or candidate_user
	locked_user = None
	if user and (linked_user or frappe.db.exists("User", user)):
		locked_user = frappe.db.get_value("User", user, "name", for_update=True)
	link = frappe.db.get_value(provisioning.LINK, filters, ["name", "user"], as_dict=True, for_update=True)
	if link and link.user != locked_user:
		# The optimistic lookup is only for lock ordering. Do not use a different link under this lock.
		raise frappe.QueryDeadlockError("Identity link changed while acquiring locks")
	if lock_user_link and not link and candidate_user:
		frappe.db.get_value(provisioning.LINK, {"user": candidate_user}, "name", for_update=True)
	if not require_key and not frappe.conf.get(KEY_SETTING):
		return link, None
	record = frappe.db.get_value(
		DELETION, identity_hash(issuer, subject), ["name", "state", "user"], as_dict=True, for_update=True
	)
	return link, record


def refuse_if_deleted(issuer: str, subject: str, *, candidate_user: str | None = None) -> frappe._dict | None:
	"""For provisioning, enabling and e-mail changes. Returns the locked link, or raises 410."""
	link, record = lock_identity(issuer, subject, candidate_user=candidate_user)
	if record:
		frappe.throw(
			_("This identity was deleted and cannot be used again.", context="platform_core.identity"),
			IdentityDeleted,
		)
	return link


def is_deleted(issuer: str, subject: str) -> bool:
	"""Read-only check for the sign-in path. A missing key never blocks sign-in."""
	if not frappe.conf.get(KEY_SETTING):
		return False
	return bool(frappe.db.exists(DELETION, identity_hash(issuer, subject)))


def anonymize_user(data: dict) -> dict:
	issuer = provisioning._issuer(data)
	subject = provisioning._text(data, "subject", provisioning.MAX_SUBJECT)
	held = _legal_hold(issuer, subject)
	if held:
		return held
	record = _with_retry(disable_step, issuer, subject)
	if record is None:
		return {"anonymized": True, "found": False}
	if record.state == ANONYMIZED:
		return _result(record.user)
	if record.state == DISABLED:
		close_sessions(record.user, deletion=record.name)
		_with_retry(anonymize_step, issuer, subject)
		frappe.db.commit()
	if _queue_owner_update(record.name):
		return _result(_anonymous_name(record.name))
	frappe.throw(
		_("The anonymization is not finished yet. Try again later.", context="platform_core.identity"),
		AnonymizationPending,
	)


def _queue_owner_update(record_name: str) -> bool:
	from frappe.utils.background_jobs import get_job, is_job_enqueued

	# Serialize the queue check and the enqueue. An already completed request needs no job.
	state = frappe.db.get_value(DELETION, record_name, "state", for_update=True)
	if state == ANONYMIZED:
		return True
	if state != RENAMED:
		raise RuntimeError("Unexpected deletion phase")
	job_id = f"finish-anonymization-{record_name}"
	job = get_job(job_id)
	if job and job.is_failed:
		# Report the failed attempt before another request can restart it.
		job.delete()
		raise RuntimeError("Owner update failed")
	frappe.enqueue(
		FINISH_JOB,
		queue="long",
		timeout=FINISH_TIMEOUT_SECONDS,
		job_id=job_id,
		deduplicate=True,
		record_name=record_name,
	)
	frappe.db.commit()
	if _wait_for_owner_update(record_name):
		return True
	if is_job_enqueued(job_id):
		return False
	# The job could have committed between our last read and the queue check.
	frappe.db.commit()
	if frappe.db.get_value(DELETION, record_name, "state") != ANONYMIZED:
		raise RuntimeError("Owner update did not finish")
	return True


def _wait_for_owner_update(record_name: str) -> bool:
	deadline = time.monotonic() + FINISH_WAIT_SECONDS
	while True:
		# A new transaction, because the old snapshot does not show what the job commits.
		frappe.db.commit()
		if frappe.db.get_value(DELETION, record_name, "state") == ANONYMIZED:
			return True
		if time.monotonic() >= deadline:
			return False
		time.sleep(FINISH_POLL_SECONDS)


def guard_rename_target(doc, method, old, new, merge=False) -> None:
	"""User.after_rename can close sessions and commit before document hooks run."""
	target = new.strip().lower()
	# Wait for any concurrent rename to release this address before reading deletion state.
	frappe.db.get_value("User", target, "name", for_update=True)
	_check_reserved_address(target)


def guard_reserved_address(doc, method=None, *args, **kwargs) -> None:
	"""The inserted or renamed User row already holds the target lock."""
	_check_reserved_address(doc.name)


def _check_reserved_address(address: str) -> None:
	if frappe.flags.in_install or (frappe.flags.in_migrate and not frappe.db.table_exists(DELETION)):
		return
	if frappe.db.get_value(
		DELETION, {"user": address, "state": ("in", [DISABLED, RENAMED])}, "name", for_update=True
	):
		frappe.throw(
			_("This e-mail is already linked to a different identity.", context="platform_core.identity"),
			IdentityConflict,
		)


def _legal_hold(issuer: str, subject: str) -> dict | None:
	"""CC-P323: a person under legal hold keeps every record. The request is accepted, nothing changes.

	The order is legal hold, statutory retention, erasure (`platform_core.privacy.legal_hold`).
	Account deletion already keeps business records and only masks the person's fields, so the
	statutory retention step needs nothing more here.
	"""
	user = frappe.db.get_value(provisioning.LINK, {"issuer": issuer, "subject": subject}, "user")
	if not user and frappe.conf.get(KEY_SETTING):
		record = frappe.db.get_value(
			DELETION, identity_hash(issuer, subject), ["name", "state", "user"], as_dict=True
		)
		if record and record.state == DISABLED:
			user = record.user
	if not user:
		return None
	decision = legal_hold.decide_for_person(user)
	if decision.action != legal_hold.HOLD:
		return None
	return {
		"user": user,
		"anonymized": False,
		"found": True,
		"status": ON_LEGAL_HOLD,
		**decision.as_dict(),
	}


def _with_retry(step, *args):
	"""Run a repeatable identity change in a fresh transaction.

	MariaDB can refuse a locking read if a row changed after the transaction's snapshot
	(error 1020, exposed as QueryDeadlockError by Frappe). Starting a fresh transaction
	before the step lets the next attempt see the other call's committed changes.
	Native Frappe hooks can commit during the step. A later error must stay visible to the caller.
	"""
	committed = False

	def record_commit():
		nonlocal committed
		committed = True

	for attempt in range(3):
		frappe.db.commit()
		committed = False
		frappe.db.after_commit.add(record_commit)
		try:
			return step(*args)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if committed or attempt == 2:
				raise


def _lock_identity_with_retry(
	issuer: str, subject: str, *, candidate_user: str | None = None, require_key: bool = True
) -> tuple[frappe._dict | None, frappe._dict | None]:
	"""Retry a changed snapshot before any write or irreversible side effect."""
	for attempt in range(3):
		try:
			return lock_identity(issuer, subject, candidate_user=candidate_user, require_key=require_key)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if attempt == 2:
				raise


def disable_step(issuer: str, subject: str) -> frappe._dict | None:
	"""Step 1. Records the deletion and closes the account. Commits before any session is closed."""
	link, record = lock_identity(issuer, subject)
	if record:
		if record.state == DISABLED and not record.user and link:
			if link.user in PROTECTED_USERS:
				frappe.throw(
					_("This account cannot be anonymized.", context="platform_core.identity"),
					IdentityConflict,
				)
			frappe.db.set_value(DELETION, record.name, "user", link.user, update_modified=False)
			_close_account(link.user)
			record = frappe._dict(record, user=link.user)
		frappe.db.commit()
		return record
	if not link:
		return None
	if link.user in PROTECTED_USERS:
		frappe.throw(
			_("This account cannot be anonymized.", context="platform_core.identity"), IdentityConflict
		)
	doc = frappe.new_doc(DELETION)
	doc.update(
		{
			"identity_hash": identity_hash(issuer, subject),
			"state": DISABLED,
			"user": link.user,
			"deleted_at": now_datetime(),
		}
	)
	# G-4: the request runs as the administrator through the identity-sync service token; the target
	# comes from the verified identity link, not from client input.
	doc.insert()
	_close_account(link.user)
	frappe.db.commit()
	return frappe._dict(name=doc.name, state=DISABLED, user=link.user)


def _close_account(user: str) -> None:
	# V-1 exception: direct writes avoid `User.on_update`, which closes sessions and commits midway
	# (frappe/sessions.py:96). Sessions are closed after the commit by `close_sessions`.
	frappe.db.set_value("User", user, {"enabled": 0, "api_key": None}, update_modified=False)
	# Deletes the API secret and the password (table `__Auth`, frappe/utils/password.py:163).
	delete_all_passwords_for("User", user)
	frappe.cache.delete_key("enabled_users")
	frappe.cache.delete_key("users_for_mentions")
	frappe.cache.hdel("user_doc", user)


def close_sessions(user: str | None, *, deletion: str | None = None) -> None:
	"""Closes every session page by page. Frappe returns at most 100 per query (frappe/sessions.py:76)."""
	if not user:
		return
	while sids := get_sessions_to_clear(user=user, force=True):
		# Another request may have finished the rename since the last page. Never close a
		# replacement user's sessions. Check after reading the page, before touching its IDs.
		if deletion and frappe.db.get_value(DELETION, deletion, "state", for_update=True) != DISABLED:
			return
		for sid in sids:
			delete_session(user=user, reason="Account deleted", **stored_sid_argument(sid))
			keycloak_session.forget(sid, stored=True)


def anonymize_step(issuer: str, subject: str) -> None:
	"""Step 2. Removes personal data, renames the user and deletes the identity link (raw `sub`)."""
	candidate_user = (
		frappe.db.get_value(DELETION, identity_hash(issuer, subject), "user")
		if frappe.conf.get(KEY_SETTING)
		else None
	)
	link, record = lock_identity(issuer, subject, candidate_user=candidate_user, lock_user_link=True)
	if not record:
		frappe.throw(
			_("No user is linked to this identity.", context="platform_core.identity"), IdentityNotFound
		)
	if record.state in (RENAMED, ANONYMIZED):
		return  # A second call finished this step while we waited for the lock.
	if not link and record.state == DISABLED and record.user != candidate_user:
		raise frappe.QueryDeadlockError("Deletion user changed while acquiring locks")
	if record.state != DISABLED or not record.user:
		frappe.throw(
			_("No user is linked to this identity.", context="platform_core.identity"), IdentityNotFound
		)
	if link:
		if link.user != record.user:
			frappe.throw(
				_("No user is linked to this identity.", context="platform_core.identity"), IdentityNotFound
			)
	else:
		if record.user in PROTECTED_USERS:
			frappe.throw(
				_("This account cannot be anonymized.", context="platform_core.identity"), IdentityConflict
			)
		if frappe.db.exists(provisioning.LINK, {"user": record.user}):
			frappe.throw(
				_("This e-mail is already linked to a different identity.", context="platform_core.identity"),
				IdentityConflict,
			)
		if frappe.db.exists("User", record.user):
			_close_account(record.user)
	user = record.user
	anon = _anonymous_name(record.name)
	anonymization_scope.anonymize(user, anon, deletion=record.name)
	if frappe.db.exists("User", user):
		_rename_user(user, anon)
		# The Frappe rename writes an Edit comment that names the old address.
		anonymization_scope.scrub_after_rename(user, anon)
	if link:
		_forget_link(link.name)
	# Frappe 16.56 through 16.61 updates both owner fields in User.after_rename itself.
	if _inline_owner_update():
		frappe.db.set_value(DELETION, record.name, {"state": ANONYMIZED, "user": anon}, update_modified=False)
		return
	# Persist the phase in the same transaction. The anonymous User can later be removed.
	frappe.db.set_value(DELETION, record.name, "state", RENAMED, update_modified=False)


def _inline_owner_update() -> bool:
	from frappe.core.doctype.user import user

	if hasattr(user, "rewrite_owner_fields"):
		return False
	major, minor = frappe.__version__.split(".")[:2]
	if major == "16" and 56 <= int(minor) < 62:
		return True
	raise RuntimeError("Unsupported User.after_rename implementation")


def _rename_user(user: str, anon: str) -> None:
	doc = frappe.get_doc("User", user)
	# Frappe refuses the reserved `.invalid` domain for users. The anonymous address needs it: nobody can
	# ever own it. Every other check of the rename stays.
	validate_domain = getattr(doc, "validate_email_domain", None)
	if validate_domain:
		doc.validate_email_domain = lambda email: None if email == anon else validate_domain(email)
	flags = frappe.flags
	kept_flag = flags.in_personal_data_deletion
	# Frappe then neither queues its own owner update nor writes the address to a Contact. `finish_step`
	# does the owner update, because only our own job can record that it ended.
	flags.in_personal_data_deletion = True
	try:
		rename_doc(doc=doc, new=anon, force=True, show_alert=False)
	finally:
		flags.in_personal_data_deletion = kept_flag


def finish_step(record_name: str) -> None:
	"""Prevent the worker error log from capturing an address or a query containing it."""
	try:
		_finish_owner_update(record_name)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError, frappe.RetryBackgroundJobError):
		raise frappe.RetryBackgroundJobError("Retry owner update") from None
	except Exception:
		raise RuntimeError("Owner update failed") from None


def _finish_owner_update(record_name: str) -> None:
	from frappe.core.doctype.user.user import rewrite_owner_fields

	# The job is queued under the deletion row lock. Never reprocess a completed record.
	record = frappe.db.get_value(DELETION, record_name, ["state", "user"], as_dict=True)
	if not record or record.state != RENAMED:
		return
	anon = _anonymous_name(record_name)
	# Rows that a new user of the old address wrote stay theirs (`rewrite_owner_fields`).
	rewrite_owner_fields(record.user, anon, commit=True)
	frappe.db.set_value(DELETION, record_name, {"state": ANONYMIZED, "user": anon}, update_modified=False)
	frappe.db.commit()


def _forget_link(name: str) -> None:
	"""Deletes the identity link and its history, so the raw `sub` is gone (G-15, contract rule 2).

	V-1 exception: `frappe.delete_doc` would keep a full copy in “Deleted Document”, raw `sub` included.
	The link has no controller hooks that must run on deletion, so a direct delete is used. The link tracks
	changes, so its Version rows and comments are deleted too.
	"""
	frappe.db.delete("Version", {"ref_doctype": provisioning.LINK, "docname": name})
	frappe.db.delete("Comment", {"reference_doctype": provisioning.LINK, "reference_name": name})
	frappe.db.delete(provisioning.LINK, {"name": name})


def _anonymous_name(record_name: str) -> str:
	# Derived from the record, so a retry chooses the same name. The record name is a keyed digest.
	return f"deleted-user-{record_name[:16]}@{ANON_DOMAIN}"


def _result(user: str) -> dict:
	return {"user": user, "enabled": False, "status": ANONYMIZED, "anonymized": True, "found": True}


def _paged_rows(doctype: str, filters: dict, fields: list[str]):
	last = None
	while True:
		page_filters = dict(filters)
		if last is not None:
			page_filters["name"] = (">", last)
		rows = frappe.get_all(
			doctype, filters=page_filters, fields=fields, order_by="name asc", limit=INSPECT_PAGE_SIZE
		)
		yield from rows
		if len(rows) < INSPECT_PAGE_SIZE:
			return
		last = rows[-1].name


def inspect_disabled_deletions() -> list[dict]:
	"""List `Disabled` deletion records and flag missing or conflicting links without personal data."""
	disabled = list(_paged_rows(DELETION, {"state": DISABLED}, ["name", "user", "deleted_at"]))
	if not disabled:
		return []
	targets = {row.name for row in disabled}
	linked_by_hash: dict[str, str] = {}
	owners_by_user: dict[str, set[str]] = {}
	has_key = bool(frappe.conf.get(KEY_SETTING))
	for link in _paged_rows(provisioning.LINK, {}, ["name", "issuer", "subject", "user"]):
		digest = identity_hash(link.issuer, link.subject) if has_key else link.name
		if digest in targets:
			linked_by_hash[digest] = link.user
		if link.user:
			owners_by_user.setdefault(link.user, set()).add(digest)
	report = []
	for row in disabled:
		matched_user = linked_by_hash.get(row.name)
		has_user = bool(row.user)
		has_matching_link = matched_user is not None and (not has_user or matched_user == row.user)
		foreign_owners = owners_by_user.get(row.user, set()) - {row.name} if has_user else set()
		conflicting_link = bool(
			(matched_user and has_user and matched_user != row.user)
			or (not has_matching_link and foreign_owners)
		)
		effective_user = matched_user if has_matching_link else row.user
		stuck = bool(conflicting_link or not effective_user or effective_user in PROTECTED_USERS)
		report.append(
			{
				"identity_hash": row.name,
				"deleted_at": row.deleted_at,
				"has_user": has_user,
				"has_matching_link": has_matching_link,
				"conflicting_link": conflicting_link,
				"stuck": stuck,
			}
		)
	return report
