"""Bulk jobs: one result per row, retries of failed rows only, one attachment per file (G-125).

Contract `contracts/idempotency.md`, bulk action type (AJA-1752, CC-P201). The job key is the
`Idempotency-Key` of the shared layer (`platform_core.idempotency.core`). The job row's name is the
layer's `key_name`, so a job is valid together with the organization, the account and the endpoint.
Another organization never sees the job.

Each row carries its own `row_key`. The key does not depend on the interface language.

Order of work:

1. The layer opens the job row, or reopens it for a retry, as `running` and commits it.
2. Rows that already have a result are skipped. Their row records are not written again.
3. Before a row runs, the layer locks the job row and reads the row's result again. A row that
   another request finished meanwhile is skipped. The lock stays until the row's commit, so two
   requests never run the same row at the same time.
4. Each other row runs inside a savepoint. A failed row undoes its own writes only.
5. The layer writes the row's result and commits after each row, so a job that stops half way
   keeps every finished row.
6. The layer marks the job `done` or `partial`.

The row counts come from the row records, so a job that stopped half way reports true counts.

The layer commits in the middle of the request. Use it only on top-level whitelisted endpoints or
in background jobs, never inside another transaction.

A file part that comes twice is stored once: the layer looks for an attachment of the job with the
same content before it saves a new one.

Bulk jobs share the worker slots by company (CC-23, CC-P201). `job_queue` gives a
`CompanyJobQueue` backed by `PLT Bulk Job` records so every worker process sees the active running
counts and waiting jobs without relying on process memory. Site settings `bulk_job_slots` and
`bulk_job_company_limit` replace the defaults of two slots and one slot per company.
"""

import hashlib
from collections.abc import Callable

import frappe
from frappe import _
from frappe.core.doctype.file.utils import get_content_hash
from frappe.model.document import Document
from frappe.utils import get_datetime, now_datetime

from platform_core.idempotency.company_queue import RUNNING, WAITING, CompanyJobQueue
from platform_core.idempotency.core import (
	CONTEXT,
	UUID4,
	IdempotencyKeyMissingError,
	IdempotencyKeyReusedError,
	digest,
	in_progress,
	key_name,
	lock_end,
)

JOB_DOCTYPE = "PLT Bulk Job"
ROW_DOCTYPE = "PLT Bulk Job Row"
DONE = "done"
PARTIAL = "partial"
FAILED = "failed"
ROW_KEY_LENGTH = 140
SAVEPOINT = "bulk_job_row"
BACKGROUND_QUEUE = "long"
DEFAULT_SLOTS = 2
DEFAULT_COMPANY_LIMIT = 1

__all__ = [
	"BulkJobSlotStore",
	"DONE",
	"FAILED",
	"PARTIAL",
	"RUNNING",
	"WAITING",
	"attach_file",
	"checked_scope",
	"inspect_job",
	"job_queue",
	"job_status",
	"lock_end",
	"queue_waiting_job",
	"row_results",
	"run_bulk_job",
]


class BulkJobSlotStore:
	"""Database-backed `JobSlotStore` counting running and waiting jobs from `PLT Bulk Job`."""

	def __init__(self, endpoint: str = "platform_core.api.bulk.start_import") -> None:
		self._endpoint = endpoint

	def _running_filters(self, company: str | None = None) -> dict[str, object]:
		filters: dict[str, object] = {
			"status": RUNNING,
			"lock_expires_at": (">", now_datetime()),
		}
		if company is not None:
			filters["organization"] = company
		return filters

	def has_job(self, job_id: str) -> bool:
		job = frappe.db.get_value(JOB_DOCTYPE, job_id, ["status", "lock_expires_at"], as_dict=True)
		if job is None:
			return False
		if job.status == WAITING:
			return True
		return bool(
			job.status == RUNNING
			and job.lock_expires_at
			and get_datetime(job.lock_expires_at) > now_datetime()
		)

	def count_running(self, company: str | None = None) -> int:
		return int(frappe.db.count(JOB_DOCTYPE, self._running_filters(company)))

	def add_running(self, company: str, job_id: str) -> None:
		if frappe.db.exists(JOB_DOCTYPE, job_id):
			frappe.db.set_value(
				JOB_DOCTYPE,
				job_id,
				{"status": RUNNING, "lock_expires_at": lock_end()},
				update_modified=False,
			)
		else:
			self._insert_slot_row(company=company, job_id=job_id, status=RUNNING, expires_at=lock_end())
		frappe.db.commit()

	def remove_running(self, job_id: str) -> bool:
		job = frappe.db.get_value(
			JOB_DOCTYPE, job_id, ["status", "lock_expires_at", "total_rows"], as_dict=True
		)
		if job is None or job.status == WAITING:
			return False
		if job.status == RUNNING:
			next_status = DONE if not job.total_rows else RUNNING
			frappe.db.set_value(
				JOB_DOCTYPE,
				job_id,
				{"status": next_status, "lock_expires_at": None},
				update_modified=False,
			)
			frappe.db.commit()
			return True
		if job.lock_expires_at is not None:
			frappe.db.set_value(JOB_DOCTYPE, job_id, "lock_expires_at", None, update_modified=False)
			frappe.db.commit()
		return True

	def add_waiting(self, company: str, job_id: str) -> None:
		if frappe.db.exists(JOB_DOCTYPE, job_id):
			frappe.db.set_value(
				JOB_DOCTYPE,
				job_id,
				{"status": WAITING, "lock_expires_at": None},
				update_modified=False,
			)
		else:
			self._insert_slot_row(company=company, job_id=job_id, status=WAITING, expires_at=None)
		frappe.db.commit()

	def remove_waiting(self, job_id: str) -> None:
		del job_id

	def running_jobs(self) -> dict[str, str]:
		# list-limit: at most bulk_job_slots jobs hold an active running lock at once.
		rows = frappe.get_all(
			JOB_DOCTYPE,
			filters=self._running_filters(),
			fields=["name", "organization"],
			order_by="creation asc",
		)
		return {row["name"]: row["organization"] for row in rows}

	def waiting_jobs(self) -> list[tuple[str, str]]:
		# list-limit: waiting bulk jobs are read in arrival order to fill free worker slots.
		rows = frappe.get_all(
			JOB_DOCTYPE,
			filters={"status": WAITING},
			fields=["name", "organization"],
			order_by="creation asc",
		)
		return [(row["name"], row["organization"]) for row in rows]

	def _insert_slot_row(
		self,
		*,
		company: str,
		job_id: str,
		status: str,
		expires_at: object,
	) -> None:
		account = getattr(getattr(frappe, "session", None), "user", None) or "Administrator"
		moment = now_datetime()
		table = frappe.qb.DocType(JOB_DOCTYPE)
		(
			frappe.qb.into(table)
			.columns(
				"name",
				"creation",
				"modified",
				"owner",
				"modified_by",
				"docstatus",
				"organization",
				"account",
				"endpoint",
				"idempotency_key",
				"request_digest",
				"status",
				"lock_expires_at",
				"total_rows",
				"succeeded_rows",
				"failed_rows",
			)
			.insert(
				job_id,
				moment,
				moment,
				account,
				account,
				0,
				company,
				account,
				self._endpoint,
				job_id,
				"",
				status,
				expires_at,
				0,
				0,
				0,
			)
			.run()
		)


def job_queue(method: str) -> CompanyJobQueue:
	"""Queue that runs `method(organization=...)` on the background queue, within the company limit.

	Running counts and waiting jobs come from `PLT Bulk Job` records, never from process memory.
	The caller calls `finish(job_id)` on the queue when the job ends.
	"""

	def start(organization: str, job_id: str) -> None:
		frappe.enqueue(
			method,
			queue=BACKGROUND_QUEUE,
			job_id=job_id,
			enqueue_after_commit=True,
			organization=organization,
		)

	return CompanyJobQueue(
		slots=int(frappe.conf.get("bulk_job_slots") or DEFAULT_SLOTS),
		per_company=int(frappe.conf.get("bulk_job_company_limit") or DEFAULT_COMPANY_LIMIT),
		start=start,
		store=BulkJobSlotStore(endpoint=method),
	)


def inspect_job(
	*,
	endpoint: str,
	key: str | None,
	rows: list[dict],
	organization: str,
	account: str,
) -> dict | None:
	"""Return `{name, status}` of an existing job after verifying its digest and active lock."""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	checked_row_keys(rows)
	name = key_name(**scope)
	if not frappe.db.exists(JOB_DOCTYPE, name):
		return None
	request_digest = digest({"rows": rows})
	job = locked_job(name, ["request_digest", "status", "lock_expires_at"])
	if job.request_digest != request_digest:
		frappe.db.rollback()
		frappe.throw(
			_("This action was sent with different details. Reload the page and try again.", context=CONTEXT),
			IdempotencyKeyReusedError,
		)
	if job.status == RUNNING and job.lock_expires_at and get_datetime(job.lock_expires_at) > now_datetime():
		frappe.db.rollback()
		in_progress()
	frappe.db.commit()
	return {"name": name, "status": job.status}


def queue_waiting_job(
	*,
	endpoint: str,
	key: str | None,
	rows: list[dict],
	organization: str,
	account: str,
) -> dict:
	"""Open or keep a bulk job in `waiting` state while the company's running limit is full."""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	checked_row_keys(rows)
	request_digest = digest({"rows": rows})
	name = key_name(**scope)
	table = frappe.qb.DocType(JOB_DOCTYPE)
	moment = now_datetime()
	try:
		(
			frappe.qb.into(table)
			.columns(
				"name",
				"creation",
				"modified",
				"owner",
				"modified_by",
				"docstatus",
				"organization",
				"account",
				"endpoint",
				"idempotency_key",
				"request_digest",
				"status",
				"lock_expires_at",
				"total_rows",
				"succeeded_rows",
				"failed_rows",
			)
			.insert(
				name,
				moment,
				moment,
				scope["account"],
				scope["account"],
				0,
				scope["organization"],
				scope["account"],
				scope["endpoint"],
				scope["key"],
				request_digest,
				WAITING,
				None,
				len(rows),
				0,
				0,
			)
			.run()
		)
	except Exception as error:
		if not frappe.db.is_duplicate_entry(error):
			raise
		job = locked_job(name, ["request_digest", "status", "lock_expires_at"])
		if job.request_digest != request_digest:
			frappe.throw(
				_(
					"This action was sent with different details. Reload the page and try again.",
					context=CONTEXT,
				),
				IdempotencyKeyReusedError,
			)
		if (
			job.status == RUNNING
			and job.lock_expires_at
			and get_datetime(job.lock_expires_at) > now_datetime()
		):
			in_progress()
		if job.status not in (DONE, PARTIAL):
			frappe.db.set_value(
				JOB_DOCTYPE,
				name,
				{"status": WAITING, "lock_expires_at": None},
				update_modified=False,
			)
	frappe.db.commit()
	return job_status(
		endpoint=endpoint,
		key=key,
		organization=organization,
		account=account,
	)


def run_bulk_job(
	*,
	endpoint: str,
	key: str | None,
	rows: list[dict],
	process_row: Callable[[dict], Document],
	organization: str,
	account: str,
	failed_only: bool = False,
) -> dict:
	"""Process each row once. When `failed_only` is true, only rows recorded as `failed` run again.

	`process_row` returns the Document it created for the row, or raises an error.
	Returns the job's state, as `job_status` does.
	"""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	row_keys = checked_row_keys(rows)
	name = open_job(scope, digest({"rows": rows}), len(rows))
	# list-limit: the rows of one job. The request already holds every row, so the count is known.
	finished = set(frappe.get_all(ROW_DOCTYPE, filters={"job": name, "status": DONE}, pluck="row_key"))
	failed_targets: set[str] = set()
	if failed_only:
		# list-limit: the failed rows of one job. A job has at most the rows of one request.
		failed_targets = set(
			frappe.get_all(ROW_DOCTYPE, filters={"job": name, "status": FAILED}, pluck="row_key")
		)
	try:
		for row_key, row in zip(row_keys, rows, strict=True):
			if row_key in finished:
				continue
			if failed_only and row_key not in failed_targets:
				continue
			run_row(name, row_key, row, process_row)
	except BaseException:
		release_job(name)
		raise
	return close_job(name)


def release_job(name: str) -> None:
	"""A run that stops half way undoes its open row and frees the job, so a retry resumes at once.

	The job stays `running` with the results of its finished rows. A worker that dies without this
	step leaves the lock, and the lock ends after `LOCK_SECONDS`.
	"""
	try:
		frappe.db.rollback()
		frappe.db.set_value(JOB_DOCTYPE, name, "lock_expires_at", None, update_modified=False)
		frappe.db.commit()
	except Exception:
		# The original stop matters more. The lock still ends after `LOCK_SECONDS`.
		frappe.log_error(title=_("Bulk job lock was not released", context="platform_core.idempotency"))


def job_status(*, endpoint: str, key: str | None, organization: str, account: str) -> dict:
	"""The last state of a job. A job of another organization or account does not exist."""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	name = key_name(**scope)
	job = frappe.db.get_value(JOB_DOCTYPE, name, ["status", "total_rows"], as_dict=True)
	if job is None:
		frappe.throw(_("Not found"), frappe.DoesNotExistError)
	# list-limit: the failed rows of one job. A job has at most the rows of one request.
	failed_row_keys = frappe.get_all(
		ROW_DOCTYPE, filters={"job": name, "status": FAILED}, pluck="row_key", order_by="row_key asc"
	)
	return {
		"status": job.status,
		"total_rows": job.total_rows,
		"succeeded_rows": frappe.db.count(ROW_DOCTYPE, {"job": name, "status": DONE}),
		"failed_rows": len(failed_row_keys),
		"failed_row_keys": failed_row_keys,
		"attachments": frappe.db.count("File", attachment_filters(name)),
	}


def row_results(*, endpoint: str, key: str | None, organization: str, account: str) -> list[dict]:
	"""The stored result of each row of a job: its key, its status and the record it made."""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	name = key_name(**scope)
	if not frappe.db.exists(JOB_DOCTYPE, name):
		frappe.throw(_("Not found"), frappe.DoesNotExistError)
	# list-limit: the rows of one job. A job has at most the rows of one request.
	return frappe.get_all(
		ROW_DOCTYPE,
		filters={"job": name},
		fields=["row_key", "status", "result_doctype", "result_name"],
		order_by="row_key asc",
	)


def attach_file(
	*, endpoint: str, key: str | None, organization: str, account: str, file_name: str, content: bytes
) -> Document:
	"""Attach a file to the job. The same content sent twice returns the first attachment."""
	scope = checked_scope(endpoint=endpoint, key=key, organization=organization, account=account)
	name = key_name(**scope)
	# The job row lock lets one request at a time look for the content and save it.
	if not frappe.db.get_value(JOB_DOCTYPE, name, "name", for_update=True):
		frappe.throw(_("Not found"), frappe.DoesNotExistError)
	content_hash = get_content_hash(content)
	existing = frappe.db.get_value("File", {**attachment_filters(name), "content_hash": content_hash})
	if existing:
		return frappe.get_doc("File", existing)
	attachment = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			"content": content,
			"is_private": 1,
			"attached_to_doctype": JOB_DOCTYPE,
			"attached_to_name": name,
		}
	)
	attachment.insert()
	frappe.db.commit()
	return attachment


def checked_scope(*, endpoint: str, key: str | None, organization: str, account: str) -> dict:
	if not isinstance(key, str) or not UUID4.fullmatch(key):
		frappe.throw(_("Something went wrong. Reload the page.", context=CONTEXT), IdempotencyKeyMissingError)
	if not isinstance(organization, str) or not organization:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return {"organization": organization, "account": account, "endpoint": endpoint, "key": key}


def checked_row_keys(rows: list[dict]) -> list[str]:
	"""Every row needs its own key: text of 1 to 140 characters, unique in the job."""
	row_keys = [row.get("row_key") if isinstance(row, dict) else None for row in rows]
	valid = all(isinstance(row_key, str) and 0 < len(row_key) <= ROW_KEY_LENGTH for row_key in row_keys)
	if not rows or not valid or len(set(row_keys)) != len(row_keys):
		frappe.throw(_("Each row needs its own key.", context=CONTEXT), frappe.ValidationError)
	return row_keys


def open_job(scope: dict, request_digest: str, total_rows: int) -> str:
	"""Open the job as `running` and commit it. A retry reopens the same job."""
	name = key_name(**scope)
	table = frappe.qb.DocType(JOB_DOCTYPE)
	moment = now_datetime()
	try:
		(
			frappe.qb.into(table)
			.columns(
				"name",
				"creation",
				"modified",
				"owner",
				"modified_by",
				"docstatus",
				"organization",
				"account",
				"endpoint",
				"idempotency_key",
				"request_digest",
				"status",
				"lock_expires_at",
				"total_rows",
				"succeeded_rows",
				"failed_rows",
			)
			.insert(
				name,
				moment,
				moment,
				scope["account"],
				scope["account"],
				0,
				scope["organization"],
				scope["account"],
				scope["endpoint"],
				scope["key"],
				request_digest,
				RUNNING,
				lock_end(),
				total_rows,
				0,
				0,
			)
			.run()
		)
	except Exception as error:
		if not frappe.db.is_duplicate_entry(error):
			raise
		reopen_job(name, request_digest)
	frappe.db.commit()
	return name


def locked_job(name: str, fields: list[str]) -> dict:
	"""Read the job row under a row lock. A lock that does not come in time answers "in progress"."""
	try:
		return frappe.db.get_value(JOB_DOCTYPE, name, fields, as_dict=True, for_update=True)
	except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
		frappe.db.rollback()
		in_progress()


def reopen_job(name: str, request_digest: str) -> None:
	job = locked_job(name, ["request_digest", "status", "lock_expires_at"])
	if job.request_digest != request_digest:
		frappe.throw(
			_("This action was sent with different details. Reload the page and try again.", context=CONTEXT),
			IdempotencyKeyReusedError,
		)
	if job.status == RUNNING and job.lock_expires_at and get_datetime(job.lock_expires_at) > now_datetime():
		in_progress()
	frappe.db.set_value(
		JOB_DOCTYPE, name, {"status": RUNNING, "lock_expires_at": lock_end()}, update_modified=False
	)


def run_row(job: str, row_key: str, row: dict, process_row: Callable[[dict], Document]) -> None:
	"""Run one row in a savepoint, write its result and commit.

	The job row lock is held from the result check to the commit, so no other request runs the row.
	"""
	locked_job(job, ["name"])
	if frappe.db.get_value(ROW_DOCTYPE, row_name(job, row_key), "status") == DONE:
		frappe.db.commit()
		return
	frappe.db.savepoint(SAVEPOINT)
	try:
		record = process_row(row)
		if not isinstance(record, Document):
			raise TypeError("process_row must return the Document it created.")
		outcome = {
			"status": DONE,
			"result_doctype": record.doctype,
			"result_name": record.name,
			"error_type": None,
		}
	except Exception as error:
		frappe.db.rollback(save_point=SAVEPOINT)
		outcome = {
			"status": FAILED,
			"result_doctype": None,
			"result_name": None,
			"error_type": type(error).__name__,
		}
	write_row(job, row_key, outcome)
	frappe.db.set_value(JOB_DOCTYPE, job, "lock_expires_at", lock_end(), update_modified=False)
	frappe.db.commit()


def write_row(job: str, row_key: str, outcome: dict) -> None:
	name = row_name(job, row_key)
	moment = now_datetime()
	if frappe.db.exists(ROW_DOCTYPE, name):
		frappe.db.set_value(ROW_DOCTYPE, name, {**outcome, "modified": moment}, update_modified=False)
		return
	table = frappe.qb.DocType(ROW_DOCTYPE)
	(
		frappe.qb.into(table)
		.columns(
			"name",
			"creation",
			"modified",
			"owner",
			"modified_by",
			"docstatus",
			"job",
			"row_key",
			"status",
			"result_doctype",
			"result_name",
			"error_type",
		)
		.insert(
			name,
			moment,
			moment,
			frappe.session.user,
			frappe.session.user,
			0,
			job,
			row_key,
			outcome["status"],
			outcome["result_doctype"],
			outcome["result_name"],
			outcome["error_type"],
		)
		.run()
	)


def close_job(name: str) -> dict:
	succeeded = frappe.db.count(ROW_DOCTYPE, {"job": name, "status": DONE})
	failed = frappe.db.count(ROW_DOCTYPE, {"job": name, "status": FAILED})
	frappe.db.set_value(
		JOB_DOCTYPE,
		name,
		{
			"status": PARTIAL if failed else DONE,
			"lock_expires_at": None,
			"succeeded_rows": succeeded,
			"failed_rows": failed,
		},
		update_modified=False,
	)
	frappe.db.commit()
	job = frappe.db.get_value(
		JOB_DOCTYPE, name, ["organization", "account", "endpoint", "idempotency_key"], as_dict=True
	)
	return job_status(
		endpoint=job.endpoint, key=job.idempotency_key, organization=job.organization, account=job.account
	)


def row_name(job: str, row_key: str) -> str:
	"""Row record name. The job and the row key together are unique, so the name is their digest."""
	return hashlib.sha256(f"{job}\n{row_key}".encode()).hexdigest()


def attachment_filters(job: str) -> dict:
	return {"attached_to_doctype": JOB_DOCTYPE, "attached_to_name": job}
