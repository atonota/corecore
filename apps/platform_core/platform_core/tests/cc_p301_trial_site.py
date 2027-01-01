# SPDX-License-Identifier: MIT
"""Isolated CC-P301 trial site harness and deterministic local fake model provider."""

from __future__ import annotations

import tempfile
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from platform_core.tests.cc_p301_stand_ins import (
	FIXED_NOW,
	_install_stand_ins_if_needed,
	_TableRef,
)

_install_stand_ins_if_needed()

import frappe

from platform_core.model_gateway import (
	gateway,
	ledger,
	policy,
	prompt_templates,
	providers,
	usage,
)

NO_OAUTH_ADDRESS = ""
PERMITTED_USAGE_FIELDS = (
	"name",
	"user",
	"account",
	"locale",
	"currency",
	"attempted_at",
	"result",
	"usage_known",
	"input_tokens",
	"output_tokens",
	"cost",
	"cost_known",
	"reserved_cost",
	"reservation_known",
)


def _trial_target() -> gateway.Target:
	return gateway.Target(
		SimpleNamespace(
			name="cc-p301-api",
			account="cc-p301-account",
			allowed_models="[]",
			enabled=1,
			health_status="healthy",
			priority=0,
			weight=1,
			modified="cc-p301-rev",
			base_url="https://fake.provider.invalid",
			auth_type="none",
			oauth_client_id="",
			oauth_token_url=NO_OAUTH_ADDRESS,
		),
		SimpleNamespace(name="cc-p301-account", enabled=1, has_monthly_budget=0, currency="USD"),
		SimpleNamespace(name="cc-p301-provider", enabled=1, adapter="ccp301_fake", default_url=""),
		SimpleNamespace(
			name="cc-p301-model",
			provider="cc-p301-provider",
			model_id="cc-p301-fake-v1",
			enabled=1,
			context_size=256,
			prices_known=1,
			input_price="100",
			output_price="200",
			cost_currency="USD",
			capabilities='["text"]',
			output_tokens_per_second=200,
		),
	)


class FakeLocaleModelProvider(providers.ModelProvider):
	"""Local fake model provider that counts deterministic tokens without network calls."""

	capabilities = frozenset({providers.TEXT})
	recorded_calls: ClassVar[list[tuple[str, str, list[dict]]]] = []
	token_schedule: ClassVar[dict[str, tuple[int, int]]] = {}

	def send(self, model, request, **options):
		del options
		messages = list(request.messages)
		type(self).recorded_calls.append((self.endpoint.api, model, messages))
		first_content = str(messages[0].get("content", "")) if messages else ""
		for marker, counts in type(self).token_schedule.items():
			if marker in first_content:
				return {"reply_text": f"Ack: {marker}", "in_count": counts[0], "out_count": counts[1]}
		char_length = sum(len(str(entry.get("content", ""))) for entry in messages)
		return {"reply_text": "Synthetic reply.", "in_count": max(1, char_length // 3), "out_count": 6}

	def to_result(self, model, raw_reply):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw_reply["reply_text"],
			tool_calls=(),
			input_tokens=raw_reply["in_count"],
			output_tokens=raw_reply["out_count"],
		)


_UNSET = object()


@contextmanager
def _local_attribute(target_object, attribute_name: str, replacement):
	previous = getattr(target_object, attribute_name, _UNSET)
	setattr(target_object, attribute_name, replacement)
	try:
		yield replacement
	finally:
		if previous is _UNSET:
			delattr(target_object, attribute_name)
		else:
			setattr(target_object, attribute_name, previous)


class _TrialLock:
	def acquire(self, blocking_timeout=None):
		del blocking_timeout
		return True

	def release(self):
		return None


class _TrialCache:
	def __init__(self):
		self.entries: dict[str, object] = {}

	def make_key(self, raw_key: str) -> str:
		return raw_key

	def get(self, cache_key: str):
		return self.entries.get(cache_key)

	def set(self, cache_key: str, stored_entry, ex=None):
		del ex
		self.entries[cache_key] = stored_entry

	def lock(self, lock_key: str, timeout=10):
		del lock_key, timeout
		return _TrialLock()


class _TrialUsageQuery:
	def __init__(self, rows: list[dict]):
		self._rows = rows

	def run(self, as_dict: bool = False):
		if as_dict:
			return [SimpleNamespace(**row) for row in self._rows]
		return self._rows


class CCP301TrialSite:
	"""Isolated cc-p301 trial site with users, prompt templates, usage logs, and fake provider."""

	def __init__(self, site_name: str = "cc-p301.test", *, tenant_language: str | None = None):
		self.site_name = site_name
		self.tenant_language = tenant_language
		self.target = _trial_target()
		self.route = SimpleNamespace(
			name="cc-p301-route",
			enabled=1,
			required_role="CCP301 Caller",
			selection_mode="priority",
			cost_currency="USD",
			required_capabilities="[]",
			data_policy="local_only",
		)
		self.users: dict[str, dict] = {}
		self.template_rows: list[dict] = []
		self.usage_logs: dict[str, dict] = {}
		self.permitted_usage_fields: list[str] = list(PERMITTED_USAGE_FIELDS)
		self.cache = _TrialCache()
		self.stack = ExitStack()
		self.session_state = SimpleNamespace(user="Guest", sid="Guest")
		self.request_state = SimpleNamespace(cookies={"sid": "Guest"})
		self.response_box = SimpleNamespace(http_status_code=200)

	def add_user(
		self,
		email: str,
		*,
		language: str | None = None,
		roles: tuple[str, ...] = ("CCP301 Caller",),
	) -> str:
		self.users[email] = {
			"enabled": 1,
			"language": language,
			"roles": list(roles),
		}
		return email

	def sign_in(self, email: str) -> None:
		self.session_state.user = email
		active_sid = "Guest" if email == "Guest" else f"sid-{email}"
		self.session_state.sid = active_sid
		self.request_state.cookies = {"sid": active_sid}

	def store_template(
		self,
		template_id: str,
		version: int,
		prompt_content: str,
		*,
		locale: str = "en-GB",
		status: str = "published",
		message_role: str = "system",
	) -> dict:
		record = {
			"name": f"{self.site_name}:{template_id}:{locale}:v{version}",
			"template_id": template_id,
			"locale": locale,
			"version": version,
			"status": status,
			"message_role": message_role,
			"prompt_content": prompt_content,
		}
		self.template_rows.append(record)
		return record

	def _only_for(self, allowed_roles) -> None:
		active_roles = set(self._get_roles(self.session_state.user))
		if not (active_roles & set(allowed_roles)):
			raise frappe.PermissionError("Manager role required.")

	def _get_roles(self, user: str | None = None) -> list[str]:
		target_user = self.session_state.user if user is None else user
		account_entry = self.users.get(target_user)
		return list(account_entry["roles"]) if account_entry else ["Guest"]

	def _query_all(self, doctype: str, filters=None, fields=None, limit=None, **kwargs):
		del kwargs
		if doctype != prompt_templates.DOCTYPE:
			return []
		active_filters = filters or {}
		matched = []
		for row in self.template_rows:
			if all(row.get(column) == expected for column, expected in active_filters.items()):
				selected_fields = fields or list(row.keys())
				projection = {field_name: row.get(field_name) for field_name in selected_fields}
				matched.append(SimpleNamespace(**projection))
		if isinstance(limit, int) and limit > 0:
			return matched[:limit]
		return matched

	def _build_doc(self, payload, *args, **kwargs):
		del args, kwargs
		if isinstance(payload, dict) and payload.get("doctype") == "PLT AI Usage Log":
			usage_row = dict(payload)
			trial_site = self

			class _UsageDoc:
				name = usage_row["name"]

				def db_insert(self):
					trial_site.usage_logs[usage_row["name"]] = usage_row

			return _UsageDoc()
		raise frappe.DoesNotExistError(str(payload))

	def _lock_row(self, doctype: str, record_name: str, fields):
		del fields
		if doctype == "User":
			user_record = self.users.get(record_name)
			return SimpleNamespace(name=record_name, enabled=user_record["enabled"] if user_record else 0)
		if doctype == "PLT AI Account" and record_name == self.target.account.name:
			return SimpleNamespace(
				name=self.target.account.name,
				enabled=1,
				has_monthly_budget=0,
				monthly_budget="0",
				currency="USD",
			)
		if doctype == "PLT AI API" and record_name == self.target.api.name:
			return SimpleNamespace(
				name=self.target.api.name,
				account=self.target.account.name,
				modified=self.target.api.modified,
				enabled=1,
				requests_per_minute=0,
				tokens_per_minute=0,
			)
		raise policy.Denied(503, "provider_unavailable")

	def _db_get_value(self, doctype: str, filters, fieldname: str):
		if doctype == "User" and isinstance(filters, str):
			user_record = self.users.get(filters)
			return user_record.get(fieldname) if user_record else None
		if doctype == "PLT AI Usage Log" and isinstance(filters, str):
			stored = self.usage_logs.get(filters)
			return stored.get(fieldname) if stored else None
		return None

	def _db_get_single_value(self, doctype: str, fieldname: str):
		if doctype == "System Settings" and fieldname == "language":
			return self.tenant_language
		return None

	def _db_set_value(self, doctype: str, filters, *remaining, **kwargs):
		del kwargs
		if doctype == "PLT AI Usage Log" and isinstance(filters, dict) and remaining:
			updates = remaining[0]
			log_row = self.usage_logs.get(filters.get("name", ""))
			if isinstance(updates, dict) and log_row and log_row.get("result") == filters.get("result"):
				log_row.update(updates)

	def _qb_get_query(
		self,
		doctype: str,
		*,
		filters: dict | None = None,
		fields: list | None = None,
		order_by: str = "name asc",
		limit: int = 500,
		ignore_permissions: bool = True,
	):
		del order_by, ignore_permissions
		if doctype != "PLT AI Usage Log":
			return _TrialUsageQuery([])
		active_filters = filters or {}
		selected_names = [
			column_spec if isinstance(column_spec, str) else getattr(column_spec, "alias", str(column_spec))
			for column_spec in (fields or [])
		]
		matched_rows: list[dict] = []
		for row in sorted(self.usage_logs.values(), key=lambda entry: entry["name"]):
			if "attempted_at" in active_filters:
				op_pair = active_filters["attempted_at"]
				if op_pair[0] == "between":
					lower_bound, upper_bound = op_pair[1]
					if not (lower_bound <= row["attempted_at"] <= upper_bound):
						continue
			if "name" in active_filters:
				name_op = active_filters["name"]
				if name_op[0] == ">" and not (row["name"] > name_op[1]):
					continue
			projected = {}
			for column_name in selected_names:
				raw_cell = row.get(column_name)
				if column_name in {"cost", "reserved_cost"} and raw_cell is not None:
					projected[column_name] = str(raw_cell)
				else:
					projected[column_name] = raw_cell
			matched_rows.append(projected)
		return _TrialUsageQuery(matched_rows[:limit])

	def __enter__(self):
		FakeLocaleModelProvider.recorded_calls = []
		FakeLocaleModelProvider.token_schedule = {}
		isolated_site_dir = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-p301-"))
		site_conf = {
			"model_gateway_endpoints": {
				"https://fake.provider.invalid": {
					"kind": "local",
					"addresses": ["127.0.0.1"],
				}
			}
		}
		db_stand_in = SimpleNamespace(
			transaction_writes=0,
			commit=lambda: None,
			rollback=lambda chain=False: None,
			get_value=self._db_get_value,
			get_single_value=self._db_get_single_value,
			get_default=lambda *_args, **_kwargs: None,
			set_value=self._db_set_value,
			count=lambda doctype, filters=None: 0,
		)
		qb_stand_in = SimpleNamespace(
			DocType=_TableRef,
			get_query=self._qb_get_query,
		)
		patches = [
			_local_attribute(frappe.local, "site", self.site_name),
			_local_attribute(frappe.local, "site_path", isolated_site_dir),
			_local_attribute(frappe.local, "conf", site_conf),
			_local_attribute(frappe.local, "session", self.session_state),
			_local_attribute(frappe.local, "request", self.request_state),
			_local_attribute(frappe.local, "response", self.response_box),
			_local_attribute(frappe.local, "db", db_stand_in),
			patch.object(frappe, "conf", site_conf),
			patch.object(frappe, "session", self.session_state),
			patch.object(frappe, "db", db_stand_in),
			patch.object(frappe, "qb", qb_stand_in),
			patch.object(frappe, "cache", self.cache),
			patch.object(frappe, "only_for", side_effect=self._only_for),
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(frappe, "get_roles", side_effect=self._get_roles),
			patch.object(frappe, "get_request_header", return_value=None),
			patch.object(frappe, "get_all", side_effect=self._query_all),
			patch.object(frappe, "get_doc", side_effect=self._build_doc),
			patch.object(
				usage,
				"get_permitted_fields",
				side_effect=lambda *args, **kwargs: list(self.permitted_usage_fields),
			),
			patch.object(usage, "now_datetime", return_value=FIXED_NOW),
			patch.object(ledger, "now_datetime", return_value=FIXED_NOW),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "route_targets", return_value=(self.route, [self.target])),
			patch.object(gateway, "_target", return_value=self.target),
			patch.object(gateway, "lock_row", side_effect=self._lock_row),
			patch.object(gateway.plan_quota, "applies", return_value=False),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.dict(providers.BUILT_IN, {"ccp301_fake": FakeLocaleModelProvider}),
		]
		for active_patch in patches:
			self.stack.enter_context(active_patch)
		return self

	def __exit__(self, *exc):
		FakeLocaleModelProvider.token_schedule = {}
		return self.stack.__exit__(*exc)
