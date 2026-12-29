"""Human-operated usage reconciliation and retention."""

import re
from datetime import timedelta
from decimal import Decimal
from secrets import token_hex
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import now_datetime

from platform_core.model_gateway import gateway, ledger, policy
from platform_core.model_gateway.doctype.plt_ai_api.plt_ai_api import clear_api_credential as clear_credential

RETENTION_DAYS = 365
# Decision AJA-5650: the conversation digest of a usage record goes after this many days.
# The site can extend usage retention without extending the lifetime of the digest.
SESSION_DAYS = 90
DELETE_BATCH_SIZE = 500
PREVIEW_TTL_SECONDS = 300
USAGE_LOG = "PLT AI Usage Log"


def _cost(value):
	if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:[.][0-9]{1,9})?", value):
		raise policy.Denied(400, "invalid_cost")
	return Decimal(value)


def _usage_log(name, *, for_update=False):
	if not isinstance(name, str) or not 0 < len(name) <= 140:
		raise policy.Denied(400, "invalid_request")
	try:
		return frappe.get_doc(USAGE_LOG, name, for_update=for_update)
	except frappe.DoesNotExistError:
		raise frappe.PermissionError from None


def resolve_usage(log, cost, currency, note=None):
	policy.require_user(managers_only=True)
	verified_cost = _cost(cost)
	if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
		raise policy.Denied(400, "invalid_currency")
	if note is None:
		note = ""
	if not isinstance(note, str) or len(note) > 240 or (note and not note.isprintable()):
		raise policy.Denied(400, "invalid_note")
	initial = _usage_log(log)
	initial.check_permission("read")
	with gateway.scoped_lock("account", initial.account):
		frappe.db.commit()  # nosemgrep
		gateway.lock_row("PLT AI Account", initial.account, ("name",))
		current = _usage_log(log, for_update=True)
		if currency != current.currency:
			raise policy.Denied(400, "currency_mismatch")
		if current.result == "pending":
			# A live attempt may still settle. Reconcile only after its lease is stale.
			if current.attempted_at > now_datetime() - timedelta(seconds=gateway.STALE_ATTEMPT_SECONDS):
				raise policy.Denied(409, "attempt_in_progress")
		elif current.result not in ledger.UNSETTLED and (current.result != "success" or current.cost_known):
			raise policy.Denied(409, "attempt_already_settled")
		frappe.db.set_value(
			"PLT AI Usage Log",
			log,
			{
				"result": "resolved",
				"cost": verified_cost,
				"cost_known": 1,
				"resolved_by": frappe.session.user,
				"resolved_at": now_datetime(),
				"previous_result": current.result,
				"resolution_note": note.strip() or "Cost verified by a manager.",
			},
		)
		# Commit before releasing the account lock so a new reservation sees the cost.
		frappe.db.commit()  # nosemgrep
	return {"name": log, "result": "resolved", "cost": format(verified_cost, "f"), "currency": currency}


def _pending_cutoff():
	return now_datetime() - timedelta(seconds=gateway.STALE_ATTEMPT_SECONDS)


def preview_pending_recovery(name):
	"""Load an eligible, readable reservation for a single-record approval."""
	policy.require_user(managers_only=True)
	log = _usage_log(name)
	log.check_permission("read")
	if log.result != "pending" or log.attempted_at > _pending_cutoff():
		raise frappe.ValidationError
	return log


def reconcile_stale_pending(*, name=None):
	"""Close a batch, or just the record named in an AI approval."""
	policy.require_user(managers_only=True)
	filters = {"result": "pending", "attempted_at": ["<=", _pending_cutoff()]}
	if name is not None:
		filters["name"] = name
	targets = frappe.qb.get_query(
		USAGE_LOG,
		filters=filters,
		fields=["name"],
		order_by="attempted_at asc, name asc",
		limit=DELETE_BATCH_SIZE,
		for_update=True,
	).run(pluck=True)
	if targets:
		# The locking read excludes attempts already settled by the request owner.
		# A late finisher will only update rows whose result is still pending.
		frappe.db.set_value(
			USAGE_LOG,
			{**filters, "name": ["in", targets]},
			{"result": "unknown", "failure_code": "pending_recovery"},
		)
	return {"closed": len(targets), "targets": targets}


def _purge_batch(filters, *, for_update=False):
	return frappe.qb.get_query(
		USAGE_LOG,
		filters=filters,
		fields=["name", "modified"],
		order_by="attempted_at asc, name asc",
		limit=DELETE_BATCH_SIZE,
		for_update=for_update,
	).run(as_dict=True)


def _purge_preview_key(token):
	return f"model_gateway:purge_preview:{token}"


def _require_retention_manager():
	policy.require_user()
	if "System Manager" not in frappe.get_roles():
		raise frappe.PermissionError


def _usage_retention_days():
	if "model_gateway_usage_retention_days" not in frappe.conf:
		return RETENTION_DAYS
	days = frappe.conf["model_gateway_usage_retention_days"]
	if isinstance(days, str) and re.fullmatch(r"[0-9]{1,5}", days):
		days = int(days)
	if type(days) is not int or not RETENTION_DAYS <= days <= 36_500:
		raise frappe.ValidationError(
			_("The retention period is between {0} and {1} days.", context="platform_core.ai").format(
				RETENTION_DAYS, 36_500
			)
		)
	return days


def _retention_filters(cutoff):
	return {
		"attempted_at": ["<", cutoff],
		"result": ["not in", ledger.UNSETTLED],
	}


def _load_purge_preview(token):
	if token is None:
		raise policy.Denied(400, "preview_required")
	if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
		raise policy.Denied(409, "preview_invalid")
	preview = frappe.cache.get_value(_purge_preview_key(token), expires=True, use_local_cache=False)
	if not preview or preview["user"] != frappe.session.user or preview["days"] != _usage_retention_days():
		raise policy.Denied(409, "preview_invalid")
	return preview


def purge_usage_logs(*, dry_run: bool = False, names: list[str] | None = None) -> dict[str, int | list[str]]:
	"""Preview expired logs or permanently delete the approved names."""
	_require_retention_manager()
	if type(dry_run) is not bool:
		raise frappe.ValidationError(_("Expected a boolean dry_run value."))
	now = now_datetime()
	filters = _retention_filters(now - timedelta(days=_usage_retention_days()))
	if dry_run:
		return {
			"eligible": frappe.db.count(USAGE_LOG, filters),
			"deleted": 0,
			"names": [row.name for row in _purge_batch(filters)],
		}
	_check_preview_names(names)
	if not names:
		return {"eligible": frappe.db.count(USAGE_LOG, filters), "deleted": 0, "names": []}

	point = f"gateway_purge_{uuid4().hex}"
	frappe.db.savepoint(point)
	commit_callbacks = len(frappe.db.after_commit)
	try:
		rows = _purge_batch({**filters, "name": ["in", names]}, for_update=True)
		if {row.name for row in rows} != set(names):
			raise frappe.ValidationError(_("Purge eligibility changed. Preview the records again."))
		deleted = _delete_usage_batch([(row.name, row.modified) for row in rows], now)
		eligible = deleted + frappe.db.count(USAGE_LOG, filters)
	except frappe.QueryDeadlockError:
		# MariaDB already aborted the transaction and discarded the savepoint.
		frappe.db.rollback()
		raise
	except Exception:
		# Rolling back to a savepoint does not discard queued file and link cleanup.
		frappe.db.after_commit.truncate(commit_callbacks)
		frappe.db.rollback(save_point=point)
		frappe.db.release_savepoint(point)
		raise
	frappe.db.release_savepoint(point)
	return {"eligible": eligible, "deleted": deleted, "names": names}


def _session_filters(cutoff):
	return {"attempted_at": ["<", cutoff], "session_id": ["is", "set"]}


def _check_preview_names(names):
	if (
		not isinstance(names, list)
		or len(names) > DELETE_BATCH_SIZE
		or any(not isinstance(name, str) or not name for name in names)
		or len(set(names)) != len(names)
	):
		raise frappe.ValidationError(_("Provide the unique record names from the purge preview."))


def clear_usage_sessions(
	*, dry_run: bool = False, names: list[str] | None = None
) -> dict[str, int | list[str]]:
	"""Preview usage records whose conversation digest is past 90 days, or clear the approved names.

	Only `session_id` is emptied. The record stays until its site retention period ends (AJA-5650).
	The preview skips the records the purge preview would delete: the delete removes them anyway.
	The clear takes back exactly the previewed names. If one of them changed, nothing is cleared.
	"""
	_require_retention_manager()
	if type(dry_run) is not bool:
		raise frappe.ValidationError(_("Expected a boolean dry_run value."))
	now = now_datetime()
	filters = _session_filters(now - timedelta(days=SESSION_DAYS))
	if dry_run:
		cutoff = now - timedelta(days=_usage_retention_days())
		doomed = [row.name for row in _purge_batch(_retention_filters(cutoff))]
		if doomed:
			filters["name"] = ["not in", doomed]
		return {
			"eligible": frappe.db.count(USAGE_LOG, filters),
			"cleared": 0,
			"names": [row.name for row in _purge_batch(filters)],
		}
	_check_preview_names(names)
	if not names:
		return {"eligible": frappe.db.count(USAGE_LOG, filters), "cleared": 0, "names": []}
	rows = _purge_batch({**filters, "name": ["in", names]}, for_update=True)
	if {row.name for row in rows} != set(names):
		raise frappe.ValidationError(_("Purge eligibility changed. Preview the records again."))
	# One statement for all names, so the clear is all or nothing. The record is not changed
	# otherwise, so its `modified` time stays.
	frappe.db.set_value(USAGE_LOG, {"name": ["in", names]}, "session_id", None, update_modified=False)
	cleared = len(names)
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"name": uuid4().hex,
			"reference_doctype": USAGE_LOG,
			"subject": "Model gateway usage conversation digests cleared",
			"content": f"Cleared usage records: {cleared}",
			"status": "Success",
			"user": frappe.session.user,
			"communication_date": now,
		}
	).db_insert()
	return {"eligible": cleared + frappe.db.count(USAGE_LOG, filters), "cleared": cleared, "names": names}


def _delete_usage_batch(batch, now):
	for name, _modified in batch:
		# ignore-permissions: System Manager check and locking retention query restrict this O-32 permanent deletion of immutable usage logs.
		frappe.delete_doc(  # nosemgrep: frappe-ignore-permissions
			USAGE_LOG, name, ignore_permissions=True, ignore_missing=False, delete_permanently=True
		)
	deleted = len(batch)
	frappe.get_doc(
		{
			"doctype": "Activity Log",
			"name": uuid4().hex,
			"reference_doctype": USAGE_LOG,
			"subject": "Model gateway usage logs purged",
			"content": f"Deleted usage records: {deleted}",
			"status": "Success",
			"user": frappe.session.user,
			"communication_date": now,
		}
	).db_insert()
	return deleted


def purge_usage(dry_run=True, preview_token=None):
	_require_retention_manager()
	if type(dry_run) is not bool or (dry_run and preview_token is not None):
		raise policy.Denied(400, "invalid_request")
	if dry_run:
		days = _usage_retention_days()
		cutoff = now_datetime() - timedelta(days=days)
		filters = _retention_filters(cutoff)
		batch = [(row.name, row.modified) for row in _purge_batch(filters)]
		eligible = frappe.db.count(USAGE_LOG, filters)
		deleted = 0
		preview_token = token_hex(32)
		frappe.cache.set_value(
			_purge_preview_key(preview_token),
			{"user": frappe.session.user, "days": days, "cutoff": cutoff, "batch": batch},
			expires_in_sec=PREVIEW_TTL_SECONDS,
		)
	else:
		preview = _load_purge_preview(preview_token)
		filters = _retention_filters(preview["cutoff"])
		batch = [(row.name, row.modified) for row in _purge_batch(filters, for_update=True)]
		if preview["batch"] != batch:
			raise policy.Denied(409, "preview_invalid")
		# Claim at most once, including empty batches with no database rows to lock.
		key = _purge_preview_key(preview_token)
		if frappe.cache.getdel(frappe.cache.make_key(key)) is None:
			raise policy.Denied(409, "preview_invalid")
		deleted = _delete_usage_batch(batch, now_datetime())
		eligible = deleted + frappe.db.count(USAGE_LOG, filters)
		preview_token = None
	return {
		"eligible": eligible,
		"deleted": deleted,
		"dry_run": dry_run,
		"targets": [name for name, _modified in batch],
		"preview_token": preview_token,
	}


def clear_api_credential(api):
	policy.require_user(managers_only=True)
	target = gateway._document("PLT AI API", api)
	clear_credential(target.name)
	target.add_comment("Info", "Model gateway API credential cleared.")
	return {"name": target.name, "cleared": True}
