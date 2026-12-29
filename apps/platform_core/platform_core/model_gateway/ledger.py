"""Site-scoped quota, budget and attempt records."""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import frappe
from frappe.utils import now_datetime
from pypika.functions import Cast

from platform_core.model_gateway.trace_storage import register_event, store_reference

MILLION = Decimal("1000000")
UNSETTLED = ("pending", "unknown", "upstream", "timeout", "invalid_response", "rejected")
POTENTIALLY_BILLED = (*UNSETTLED, "success", "resolved")
USAGE_PAGE_SIZE = 500


def price(model, input_tokens, output_tokens):
	if not model.prices_known or input_tokens is None or output_tokens is None:
		return None
	return (
		Decimal(str(model.input_price)) * input_tokens + Decimal(str(model.output_price)) * output_tokens
	) / MILLION


def money_as_text(table, field):
	# Frappe's MariaDB driver converts DECIMAL columns to Python float.
	return Cast(table[field], "CHAR").as_(field)


def _usage(filters, *, ignore_permissions=True):
	log = frappe.qb.DocType("PLT AI Usage Log")
	fields = [
		"name",
		"user",
		"account",
		"locale",
		"input_tokens",
		"output_tokens",
		"usage_known",
		money_as_text(log, "cost"),
		"currency",
		"result",
		"cost_known",
		money_as_text(log, "reserved_cost"),
		"reservation_known",
		"reserved_tokens",
	]
	while True:
		page = frappe.qb.get_query(
			"PLT AI Usage Log",
			filters=filters,
			fields=fields,
			order_by="name asc",
			limit=USAGE_PAGE_SIZE,
			ignore_permissions=ignore_permissions,
		).run(as_dict=True)
		yield from page
		if len(page) < USAGE_PAGE_SIZE:
			return
		filters = {**filters, "name": [">", page[-1].name]}


def attempts_since(user, since):
	"""Return the names of the user's gateway attempts recorded at or after `since` (CC-P377)."""
	return [row.name for row in _usage({"user": user, "attempted_at": [">=", since]})]


def remaining(account):
	if not account.has_monthly_budget:
		return None
	month = now_datetime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
	records = _usage(
		{
			"account": account.name,
			"attempted_at": [">=", month],
			"result": ["in", POTENTIALLY_BILLED],
		}
	)
	spent = Decimal(0)
	for item in records:
		if item.currency != account.currency:
			return Decimal(0)
		if item.result not in UNSETTLED and item.cost_known:
			spent += Decimal(str(item.cost))
		elif item.reservation_known:
			spent += Decimal(str(item.reserved_cost))
		else:
			return Decimal(0)
	return Decimal(str(account.monthly_budget)) - spent


def site_quota(user):
	limit = frappe.conf.get("model_gateway_user_requests_per_minute", 30)
	return type(limit) is int and limit > frappe.db.count(
		"PLT AI Usage Log",
		{"user": user, "attempted_at": [">=", now_datetime() - timedelta(minutes=1)]},
	)


def api_quota(api, conservative_tokens):
	if not (api.requests_per_minute or api.tokens_per_minute):
		return True
	filters = {"api": api.name, "attempted_at": [">=", now_datetime() - timedelta(minutes=1)]}
	tokens = conservative_tokens
	if api.tokens_per_minute and tokens > api.tokens_per_minute:
		return False
	for count, item in enumerate(_usage(filters), 1):
		if api.requests_per_minute and count >= api.requests_per_minute:
			return False
		if api.tokens_per_minute and item.result in POTENTIALLY_BILLED:
			if not item.usage_known and not item.reserved_tokens:
				return False
			tokens += item.input_tokens + item.output_tokens if item.usage_known else item.reserved_tokens
			if tokens > api.tokens_per_minute:
				return False
	return True


def begin(
	route,
	api,
	account,
	provider,
	model,
	*,
	cost,
	tokens,
	file_job=None,
	chunk_index=None,
	session_id=None,
	locale=None,
	template_id=None,
	template_version=None,
	template_locale=None,
):
	# This internal audit writer only inserts fields assembled from authorized records.
	# No caller can supply values directly or grant creation rights to their REST identity.
	from platform_core.model_gateway import prompt_templates

	resolved_locale = (
		prompt_templates.normalize_locale(locale, allow_extensions=True)
		if locale is not None
		else prompt_templates.SiteUserLocaleReader.for_current_site().current_locale()
	) or prompt_templates.DEFAULT_LOCALE
	reference = store_reference(session_id)
	log = frappe.get_doc(
		{
			"doctype": "PLT AI Usage Log",
			"name": str(uuid4()),
			"attempted_at": now_datetime(),
			"user": frappe.session.user,
			"session_id": reference,
			"route": route,
			"provider": provider.name,
			"account": account.name,
			"api": api.name,
			"model": model.name,
			"currency": model.cost_currency,
			"result": "pending",
			"usage_known": 0,
			"reserved_cost": cost if cost is not None else 0,
			"reservation_known": int(cost is not None),
			"reserved_tokens": tokens,
			"file_job": file_job,
			"chunk_index": chunk_index,
			"locale": resolved_locale,
			"template_id": template_id,
			"template_version": template_version,
			"template_locale": template_locale,
		}
	)
	log.db_insert()
	register_event(session_id, reference, "PLT AI Usage Log", log.name)
	# Keep the reservation even if a later attempt or the request fails.
	frappe.db.commit()  # nosemgrep
	return log.name


def is_pending(name):
	"""Use a fresh snapshot so a reconciled attempt cannot start another network request."""
	frappe.db.commit()  # nosemgrep
	return frappe.db.get_value("PLT AI Usage Log", name, "result") == "pending"


def finish(name, model, result, duration_ms, usage=None, *, failure_code=None):
	usage = usage or {}
	tokens_in, tokens_out = usage.get("input"), usage.get("output")
	cost = price(model, tokens_in, tokens_out)
	frappe.db.set_value(
		"PLT AI Usage Log",
		{"name": name, "result": "pending"},
		{
			"result": result,
			"duration_ms": duration_ms,
			"failure_code": failure_code,
			"input_tokens": tokens_in or 0,
			"output_tokens": tokens_out or 0,
			"cost": cost or 0,
			"usage_known": int(tokens_in is not None and tokens_out is not None),
			"cost_known": int(cost is not None),
		},
	)
	frappe.db.commit()  # nosemgrep


def has_recorded_call(usage_log_name, *, session_id=None, user=None) -> bool:
	"""Return true when `usage_log_name` is a recorded gateway attempt for `user` and `session_id`."""
	if not isinstance(usage_log_name, str):
		return False
	trimmed_name = usage_log_name.strip()
	if not trimmed_name or trimmed_name != usage_log_name or len(trimmed_name) > 140:
		return False
	expected_user = frappe.session.user if user is None else user
	if not isinstance(expected_user, str) or not expected_user or expected_user == "Guest":
		return False
	stored_rows = frappe.get_all(
		"PLT AI Usage Log",
		filters={"name": trimmed_name},
		fields=["name", "user", "session_id"],
		limit=1,
	)
	if not stored_rows:
		return False
	usage_row = stored_rows[0]
	if usage_row.get("user") != expected_user:
		return False
	stored_reference = usage_row.get("session_id")
	if session_id is None:
		return not stored_reference
	if not isinstance(stored_reference, str) or not stored_reference:
		return False
	from platform_core.model_gateway.trace_storage import audit_references

	return stored_reference in set(audit_references(session_id, "PLT AI Usage Log"))
