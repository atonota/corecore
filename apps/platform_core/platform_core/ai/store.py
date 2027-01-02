"""The only place that writes the layer's own records.

`ignore_permissions` and direct database reads exist only in this file (G-4).
Reason: "AI Action Log" and "AI Action Proposal" are system records. The end user has no
permission on these types. The user does not choose the target record. Rows returned to
the user are filtered here by the `user` field. A test checks that this exception does not
spread to another file.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from time import time

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, now_datetime
from frappe.utils.password import get_encryption_key

from platform_core.ai.employee_monitoring import EmployeeMonitoring

LOG = "PLT AI Action Log"
ACTION_COUNT = "PLT AI Action Count"
PROPOSAL = "PLT AI Action Proposal"
MCP_BUDGET = "PLT MCP Call Budget"
MCP_ADMISSION_PREFIX = "mcp_oauth_admitted:"
MCP_BUDGET_RETENTION_SECONDS = 86400


@contextmanager
def _as_system(doc: Document) -> Iterator[Document]:
	"""Write one of the layer's own records without the user's permission, for this write only.

	The flag stays on the document object otherwise and would skip later permission checks (G-4).
	It is put back in `finally`, also when the write fails.
	"""
	previous = doc.flags.ignore_permissions
	# ignore-permissions: AI Action Log and AI Action Proposal are internal system records not chosen or writable by end users.
	doc.flags.ignore_permissions = True  # nosemgrep: frappe-ignore-permissions
	try:
		yield doc
	finally:
		doc.flags.ignore_permissions = previous


def _insert_traced(doctype: str, values: dict) -> Document:
	from platform_core.model_gateway.api import register_event, store_reference

	digest = values.get("session_id")
	reference = store_reference(digest)
	with _as_system(frappe.get_doc({"doctype": doctype, **values, "session_id": reference})) as doc:
		doc.insert()
	register_event(digest, reference, doctype, doc.name)
	return doc


def insert_log(values: dict) -> str:
	doc = _insert_traced(LOG, values)
	if values.get("principal") == "human_session" and values.get("stage") == "call":
		_count_employee_call(values.get("user"))
	return doc.name


def _count_employee_call(user: str | None) -> None:
	if not user or not frappe.conf.get("employee_monitoring"):
		return
	try:
		counter = _monitoring().counter(user)
		if not counter:
			return
		frappe.db.savepoint("employee_call")
		try:
			_increment_calls(counter[0])
		except Exception:
			frappe.db.rollback(save_point="employee_call")
			raise
		else:
			frappe.db.release_savepoint("employee_call")
	except Exception:
		# Optional reporting must not interrupt the security log or include employee data in errors.
		frappe.logger("platform_core").error("Could not count an AI call")


def _monitoring() -> EmployeeMonitoring:
	return EmployeeMonitoring(frappe.conf.get("employee_monitoring"), frappe.local.site, get_encryption_key)


def _increment_calls(name: str) -> None:
	# An atomic increment avoids lost updates and never stores the document creator or IP.
	table = frappe.qb.DocType(ACTION_COUNT)
	insert = frappe.qb.into(table).columns(table.name, table.calls).insert(name, 1)
	if frappe.db.db_type == "postgres":
		insert.on_conflict(table.name).do_update(table.calls, table.calls + 1).run()
	else:
		insert.on_duplicate_key_update(table.calls, table.calls + 1).run()


def employee_action_report() -> list[dict]:
	"""Return only currently permitted counters, never reconstruct activity from security logs."""
	frappe.only_for("System Manager")
	policy = _monitoring()
	labels = {}
	for user in policy.locations:
		if counter := policy.counter(user):
			labels[counter[0]] = counter[1]
	if not labels:
		return []
	rows = frappe.get_list(
		ACTION_COUNT,
		fields=["name", "calls"],
		filters={"name": ["in", list(labels)]},
		order_by="name asc",
		limit_page_length=len(labels),
	)
	return [{"user": labels[row.name], "calls": row.calls} for row in rows]


def insert_proposal(values: dict) -> Document:
	return _insert_traced(PROPOSAL, values)


def load_proposal(name: str, *, for_update: bool = False) -> Document | None:
	if not isinstance(name, str) or not frappe.db.exists(PROPOSAL, name):
		return None
	return frappe.get_doc(PROPOSAL, name, for_update=for_update)


def save_proposal(doc: Document) -> None:
	with _as_system(doc):
		doc.save()


PROPOSAL_LIST_FIELDS = (
	"name",
	"creation",
	"status",
	"result",
	"tool",
	"target_doctype",
	"target_name",
	"destructive",
	"billable",
	"risk_level",
	"source_proposal",
	"preview_json",
	"digest",
	"expires_at",
	"result_document",
	"error",
	"first_approved_at",
	"second_approver",
	"second_approved_at",
)
AWAITING = "awaiting_second_approval"


def proposals_without_risk_level() -> list[dict]:
	"""Proposals opened before the risk level existed (AJA-1001). Only the migration patch reads them."""
	table = frappe.qb.DocType(PROPOSAL)
	return (
		frappe.qb.from_(table)
		.select(table.name, table.tool_class, table.destructive, table.billable)
		.where(table.risk_level.isnull() | (table.risk_level == ""))
		.run(as_dict=True)
	)


def backfill_risk_level(name: str, level: str) -> None:
	"""Write the level of an old proposal. The save path refuses it, because the level is frozen."""
	frappe.db.set_value(PROPOSAL, name, "risk_level", level, update_modified=False)


def proposals_of(user: str, status: str | None, start: int, limit: int) -> list[dict]:
	"""Return the user's proposals in one bounded query, newest first.

	A pending proposal past its time counts as expired, so the time is part of the query.
	"""
	filters: dict = {"user": user}
	or_filters = None
	now = now_datetime()
	if status in ("pending", AWAITING):
		filters.update(status=status, expires_at=(">=", now))
	elif status == "expired":
		filters["status"] = ("in", ("pending", AWAITING, "expired"))
		or_filters = [["status", "=", "expired"], ["expires_at", "<", now]]
	elif status:
		filters["status"] = status
	return frappe.get_all(
		PROPOSAL,
		filters=filters,
		or_filters=or_filters,
		fields=list(PROPOSAL_LIST_FIELDS),
		order_by="creation desc, name desc",
		limit_start=start,
		limit=limit,
	)


def awaiting_second_approval(other_than: str, limit: int) -> list[dict]:
	"""R3 proposals of other users that wait for a second approval and have not expired (AJA-1003).

	Newest first. The caller keeps only the rows the reader may approve.
	"""
	return frappe.get_all(
		PROPOSAL,
		filters={"status": AWAITING, "expires_at": (">=", now_datetime()), "user": ("!=", other_than)},
		fields=[*PROPOSAL_LIST_FIELDS, "user"],
		order_by="creation desc, name desc",
		limit=limit,
	)


def user_enabled(user: str) -> bool:
	"""Is this an enabled user of this site? A user of another site has no row here."""
	return bool(frappe.db.get_value("User", user, "enabled"))


def document_exists(doctype: str, name: str) -> bool:
	return bool(frappe.db.exists(doctype, name))


def unresolved_unknown_exists(target_key: str, *, exclude: str | None = None) -> bool:
	"""Is there an execution with an unknown result on the same target?"""
	filters = {"target_key": target_key, "status": "consumed", "result": "unknown"}
	if exclude:
		filters["name"] = ("!=", exclude)
	return bool(frappe.db.exists(PROPOSAL, filters))


def lock_target(target_key: str) -> list[dict]:
	"""Read all proposals of the same target with a row lock.

	If two approvals race on the same target, the second waits here. When the `unknown` write
	of the first is committed, the second sees it. The lock is in the database, so it also
	works across several servers.
	"""
	return frappe.db.get_values(
		PROPOSAL, {"target_key": target_key}, ["name", "status", "result"], for_update=True, as_dict=True
	)


def lock_row(doctype: str, name: str) -> bool:
	"""Lock the row of a system record. Return false if the row does not exist.

	Admin tools lock the real target with this just before they write it. No value is read.
	"""
	return bool(frappe.db.get_value(doctype, name, "name", for_update=True))


def field_property_rows(doctype: str, fieldname: str, property: str, *, for_update: bool) -> list:
	"""The stored rows behind one field property: "Property Setter" rows, then the field's own rows.

	Each row gives its name, the property's value and `modified`. A standard field is a "DocField"
	row of the DocType, a custom one is a "Custom Field" record. `property` is a known column
	name: the caller checks it against its allow list.

	With `for_update` these are locking reads. They return the latest committed rows and lock
	the gap too, so no other transaction can add the first setter row until this one ends.
	"""
	key = {"doc_type": doctype, "field_name": fieldname, "property": property}
	setters = frappe.db.get_values(
		"Property Setter", key, ["name", "value", "modified"], for_update=for_update, as_dict=True
	)
	found = []
	for table, filters in (
		("DocField", {"parent": doctype, "parenttype": "DocType", "fieldname": fieldname}),
		("Custom Field", {"dt": doctype, "fieldname": fieldname}),
	):
		rows = frappe.db.get_values(table, filters, ["name", property, "modified"], for_update=for_update)
		found += sorted([table, row[0], row[1], str(row[2])] for row in rows)
	return [sorted([row.name, row.value, str(row.modified)] for row in setters), found]


def row_stamp(doctype: str, name: str) -> str | None:
	"""The `modified` value of a target row, read by the layer itself. None if the row does not exist."""
	value = frappe.db.get_value(doctype, name, "modified")
	return str(value) if value else None


def locked_row_stamp(doctype: str, name: str) -> str | None:
	"""Lock a target row and return its `modified` value from that same locking read.

	A locking read returns the latest committed row even under repeatable read. An unlocked
	read after the lock could still answer from the older snapshot of the transaction.
	"""
	value = frappe.db.get_value(doctype, name, "modified", for_update=True)
	return str(value) if value else None


def latest_version(doctype: str | None, name: str | None) -> str | None:
	"""Name of the "Version" record the write produced. Written only as a link in the log."""
	if not doctype or not name:
		return None
	return frappe.db.get_value(
		"Version", {"ref_doctype": doctype, "docname": name}, "name", order_by="creation desc"
	)


def _delete_for_good(doctype: str, name: str) -> None:
	"""Delete one of the layer's own records and keep no copy of it (decision O-32).

	`delete_permanently` stops Frappe from writing a "Deleted Document" copy. `force` skips the
	link check: a log row may still point at the proposal. The log's controller refuses every
	other delete, so the retention flag is set for this one delete only.
	"""
	with _as_system(frappe.get_doc(doctype, name)) as doc:
		doc.flags.retention_purge = True
		doc.delete(force=True, delete_permanently=True)


class SelectionChanged(frappe.ValidationError):
	"""A record chosen for deletion is no longer there. The human saw another set of records."""


def select_expired(days: int, proposal_days: int, batch: int) -> dict:
	"""Choose the records one delete run takes, and count all records past their period.

	A log row is past its period `days` after it was written. A proposal is past it
	`proposal_days` after its decision or its expiry, whichever comes first. Every proposal has
	an expiry, so none stays forever. One run takes at most `batch` records of each kind, oldest
	first.

	`logs` and `proposals` are the names chosen. `logs_waiting` and `proposals_waiting` are all
	records past their period now. Nothing is deleted here.
	"""
	now = now_datetime()
	cutoff = add_days(now, -proposal_days)
	old_logs = {"creation": ("<", add_days(now, -days))}
	# A filter on an empty `decided_at` alone would match every undecided proposal, because the
	# database layer reads an empty date as a very old one. The three groups below do not
	# overlap, so their counts add up.
	groups = (
		[["decided_at", "is", "set"], ["decided_at", "<", cutoff]],
		[["decided_at", "is", "not set"], ["expires_at", "<", cutoff]],
		# Closed late by a human: decided lately, but expired long ago.
		[["decided_at", "is", "set"], ["decided_at", ">=", cutoff], ["expires_at", "<", cutoff]],
	)
	oldest_first = "creation asc, name asc"
	proposals = []
	for filters in groups:
		if len(proposals) < batch:
			proposals += frappe.get_all(
				PROPOSAL, filters=filters, pluck="name", order_by=oldest_first, limit=batch - len(proposals)
			)
	return {
		"logs": frappe.get_all(LOG, filters=old_logs, pluck="name", order_by=oldest_first, limit=batch),
		"logs_waiting": frappe.db.count(LOG, old_logs),
		"proposals": proposals,
		"proposals_waiting": sum(frappe.db.count(PROPOSAL, filters) for filters in groups),
	}


def delete_selected(logs: list[str], proposals: list[str]) -> None:
	"""Delete exactly the chosen records for good. No record is chosen again here.

	Each record is locked first. If one is gone, the set the human saw has changed and nothing
	more is deleted: the caller rolls back and asks for a new preview.
	Only `retention.purge` calls this path. That function checks the admin role.
	"""
	for doctype, names in ((LOG, logs), (PROPOSAL, proposals)):
		for name in names:
			if not frappe.db.get_value(doctype, name, "name", for_update=True):
				raise SelectionChanged
			_delete_for_good(doctype, name)


def select_old_sessions(days: int, batch: int, skip: list[str]) -> dict:
	"""Choose the log rows whose conversation digest one run clears (AJA-5650). Nothing is written.

	A row's `session_id` is past its period `days` after the row was written. The row itself
	stays until its own period is over. `skip` names the rows this run deletes anyway.
	`names` are the rows chosen, at most `batch`, oldest first. `waiting` counts all of them now.
	"""
	filters = [["creation", "<", add_days(now_datetime(), -days)], ["session_id", "is", "set"]]
	if skip:
		filters.append(["name", "not in", skip])
	return {
		"names": frappe.get_all(
			LOG, filters=filters, pluck="name", order_by="creation asc, name asc", limit=batch
		),
		"waiting": frappe.db.count(LOG, filters),
	}


def clear_sessions(names: list[str]) -> int:
	"""Empty the conversation digest of exactly the chosen log rows. Return how many were cleared.

	The rows are locked first. If one is gone or has no digest any more, the set the human saw has
	changed and nothing is cleared: the caller rolls back and asks for a new preview.
	The log is append-only for documents. This one statement is its only change, and only
	`retention.purge` calls it. That function checks the admin role.
	"""
	if not names:
		return 0
	locked = frappe.qb.get_query(
		LOG,
		filters=[["name", "in", names], ["session_id", "is", "set"]],
		fields=["name"],
		for_update=True,
	).run(pluck=True)
	if set(locked) != set(names):
		raise SelectionChanged
	frappe.db.set_value(LOG, {"name": ["in", names]}, "session_id", None, update_modified=False)
	return len(names)


def charge_mcp_call(name: str, expires_at: int, max_calls: int) -> str | None:
	"""Lock a site counter and keep a separate admission marker in Redis until token expiry."""
	if expires_at <= time():
		return "token_expired"

	table = frappe.qb.DocType(MCP_BUDGET)
	insert = (
		frappe.qb.into(table).columns(table.name, table.calls, table.expires_at).insert(name, 0, expires_at)
	)
	# The no-op update acquires an exclusive lock on MariaDB. A plain duplicate insert may
	# acquire shared locks and deadlock when multiple callers try to upgrade them together.
	if frappe.db.db_type == "postgres":
		insert.on_conflict(table.name).do_nothing().run()
	else:
		insert.on_duplicate_key_update(table.name, table.name).run()

	calls = frappe.db.get_value(MCP_BUDGET, name, "calls", for_update=True)
	now = int(time())
	if expires_at <= now:
		return "token_expired"

	# Write the marker while the database row stays locked. A lost Redis key is repaired using
	# the surviving count. A surviving marker with a fresh database row refuses the token.
	marker = frappe.cache.make_key(MCP_ADMISSION_PREFIX + name)
	first_admission = frappe.cache.set(marker, 1, nx=True, ex=expires_at - now + 1)
	if calls == 0 and not first_admission:
		return "token_call_state_lost"
	if calls >= max_calls:
		return "token_call_limit"
	frappe.db.set_value(MCP_BUDGET, name, "calls", calls + 1, update_modified=False)

	# A row becomes eligible only well after its token has expired.
	expired = frappe.qb.get_query(
		MCP_BUDGET,
		filters={"expires_at": ("<=", now - MCP_BUDGET_RETENTION_SECONDS)},
		fields=["name"],
		order_by="expires_at asc, name asc",
		limit=20,
		for_update=True,
		skip_locked=True,
	).run(pluck=True)
	if expired:
		frappe.db.delete(MCP_BUDGET, {"name": ("in", expired)})
	return None


def count_usage_logs(user: str) -> int:
	"""How many model gateway calls of this user are recorded."""
	return frappe.db.count("PLT AI Usage Log", {"user": user})


def stored_fields(doctype: str, name: str, fields: list[str]) -> dict | None:
	"""The saved values of a row, read by the layer itself. None if the row does not exist.

	A permission hook gets the document as the caller changed it. It compares with these values.
	The caller of this function must not return them to the user.
	"""
	return frappe.db.get_value(doctype, name, fields, as_dict=True)


def insert_page_release(doctype: str, name: str, key: str, entry: dict) -> str:
	"""Record one publish or restore of a page as a Frappe "Version" row (CC-P438).

	The caller has write rights on the page. The row is a system record: the user does not write
	"Version" rows and cannot change them later.
	"""
	version = {"doctype": "Version", "ref_doctype": doctype, "docname": name, "data": json.dumps({key: entry})}
	with _as_system(frappe.get_doc(version)) as doc:
		doc.insert()
	return doc.name


def page_releases(doctype: str, name: str, key: str) -> list[dict]:
	"""Publish and restore rows of one page, newest first. Other "Version" rows are skipped."""
	# list-limit: the release history of one page; restore must find any earlier release by its id.
	rows = frappe.get_all(
		"Version",
		filters={"ref_doctype": doctype, "docname": name, "data": ("like", f'%"{key}"%')},
		fields=["name", "data"],
		order_by="creation desc",
	)
	releases = [(row.name, json.loads(row.data)) for row in rows]
	return [{"id": name, **changes[key]} for name, changes in releases if key in changes]
