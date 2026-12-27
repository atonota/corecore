# SPDX-License-Identifier: MIT
"""CC-P301: select prompt templates by user locale and separate usage totals by locale.

Each acceptance case runs in its own isolated cc-p301 trial site with synthetic users,
stored prompt templates, usage logs, and a local fake model provider. No request contacts
an external network service.

- CC-P301-A: a tr-TR user calls completion on a site that only has a published tr template.
  The gateway selects and pins the tr template.
- CC-P301-B: a user whose language has no template calls completion. The gateway falls back
  to the published en-GB template.
- CC-P301-C: the same request is sent in two languages. The usage log records the locale of
  each attempt and the usage summary separates token counts by locale.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE_ROOT.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
FIXED_NOW = datetime(2026, 12, 26, 12, 0, 0)


def _stand_in_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	vars(created).update(attributes)
	return created


class _PermissionError(Exception):
	http_status_code = 403


class _DoesNotExistError(Exception):
	pass


class _ValidationError(Exception):
	pass


class _RedisError(Exception):
	pass


class _LockError(_RedisError):
	pass


class _CastColumn:
	def __init__(self, field_name: str):
		self.field_name = field_name

	def as_(self, alias: str) -> str:
		return alias or self.field_name


class _TableRef:
	def __init__(self, doctype_name: str):
		self.doctype_name = doctype_name
		self.name = "name"

	def __getitem__(self, field_name: str) -> str:
		return field_name


class _StandInDocument:
	def __init__(self, fields: dict | None = None):
		if fields:
			for field_name, field_value in fields.items():
				setattr(self, field_name, field_value)

	def get_doc_before_save(self):
		return getattr(self, "_before_save", None)


def _install_stand_ins_if_needed() -> None:
	if REAL_FRAPPE:
		return

	whitelisted_functions: list = []

	def translate(message: str, context: str | None = None, **kwargs) -> str:
		del context, kwargs
		return message

	def throw(message: str, exc=_ValidationError, **kwargs):
		del kwargs
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise _ValidationError(message)

	def whitelist(methods=None, **kwargs):
		del methods, kwargs

		def decorator(function):
			whitelisted_functions.append(function)
			return function

		return decorator

	local_state = SimpleNamespace(
		site="cc-p301.test",
		conf={},
		request=None,
		response=SimpleNamespace(http_status_code=200),
		flags=SimpleNamespace(mute_messages=False),
	)
	frappe_module = _stand_in_module(
		"frappe",
		_=translate,
		throw=throw,
		whitelist=whitelist,
		whitelisted=whitelisted_functions,
		only_for=lambda roles: None,
		has_permission=lambda *args, **kwargs: True,
		PermissionError=_PermissionError,
		DoesNotExistError=_DoesNotExistError,
		ValidationError=_ValidationError,
		local=local_state,
		conf={},
		session=SimpleNamespace(user="Guest", sid="Guest"),
		db=SimpleNamespace(),
		cache=SimpleNamespace(),
		qb=SimpleNamespace(DocType=_TableRef),
		get_roles=lambda user=None: [],
		get_request_header=lambda header_name, default=None: default,
		get_doc=lambda *args, **kwargs: None,
		get_all=lambda *args, **kwargs: [],
		_dict=lambda *args, **kwargs: SimpleNamespace(**dict(*args, **kwargs)),
	)
	frappe_utils = _stand_in_module(
		"frappe.utils",
		cint=lambda raw=0: int(raw or 0),
		now_datetime=lambda: FIXED_NOW,
		now=lambda: FIXED_NOW.isoformat(),
		add_to_date=lambda moment, **kwargs: moment,
		add_days=lambda moment, days: moment,
		get_url=lambda path="": f"https://cc-p301.test{path}",
	)
	frappe_password = _stand_in_module(
		"frappe.utils.password",
		get_decrypted_password=lambda *args, **kwargs: "",
		set_encrypted_password=lambda *args, **kwargs: None,
		remove_encrypted_password=lambda *args, **kwargs: None,
	)
	frappe_model = _stand_in_module(
		"frappe.model",
		get_permitted_fields=lambda *args, **kwargs: [],
	)
	frappe_document = _stand_in_module("frappe.model.document", Document=_StandInDocument)
	frappe_doctype = _stand_in_module("frappe.core.doctype")
	frappe_rate_limiter = _stand_in_module(
		"frappe.rate_limiter",
		rate_limit=lambda *args, **kwargs: (lambda function: function),
	)
	frappe_module.utils = frappe_utils
	frappe_module.model = frappe_model
	frappe_module.__path__ = []
	frappe_utils.__path__ = []
	frappe_model.__path__ = []

	api_pkg = _stand_in_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE_ROOT / "api")]

	sys.modules.setdefault("platform_core.api", api_pkg)
	sys.modules.setdefault("frappe", frappe_module)
	sys.modules.setdefault("frappe.rate_limiter", frappe_rate_limiter)
	sys.modules.setdefault("frappe.utils", frappe_utils)
	sys.modules.setdefault("frappe.utils.password", frappe_password)
	sys.modules.setdefault("frappe.model", frappe_model)
	sys.modules.setdefault("frappe.model.document", frappe_document)
	sys.modules.setdefault("frappe.core", _stand_in_module("frappe.core", doctype=frappe_doctype))
	sys.modules.setdefault("frappe.core.doctype", frappe_doctype)

	if importlib.util.find_spec("redis") is None:
		redis_exceptions = _stand_in_module(
			"redis.exceptions",
			RedisError=_RedisError,
			LockError=_LockError,
			ConnectionError=_RedisError,
			ReadOnlyError=_RedisError,
		)
		sys.modules["redis"] = _stand_in_module("redis", exceptions=redis_exceptions)
		sys.modules["redis.exceptions"] = redis_exceptions

	if importlib.util.find_spec("pypika") is None:
		pypika_functions = _stand_in_module(
			"pypika.functions",
			Cast=lambda column, target_type: _CastColumn(str(column)),
		)
		sys.modules["pypika"] = _stand_in_module("pypika", functions=pypika_functions)
		sys.modules["pypika.functions"] = pypika_functions

	if importlib.util.find_spec("pypdf") is None:
		sys.modules["pypdf"] = _stand_in_module("pypdf", PdfReader=object, PdfWriter=object)

	if importlib.util.find_spec("urllib3") is None:
		urllib3_connection = _stand_in_module(
			"urllib3.connection",
			HTTPConnection=object,
			HTTPSConnection=object,
		)
		urllib3_pool = _stand_in_module(
			"urllib3.connectionpool",
			HTTPConnectionPool=object,
			HTTPSConnectionPool=object,
		)
		urllib3_exceptions = _stand_in_module(
			"urllib3.exceptions",
			HTTPError=OSError,
			ConnectTimeoutError=TimeoutError,
			MaxRetryError=OSError,
			NewConnectionError=OSError,
			ReadTimeoutError=TimeoutError,
		)
		urllib3_root = _stand_in_module(
			"urllib3",
			connection=urllib3_connection,
			connectionpool=urllib3_pool,
			exceptions=urllib3_exceptions,
		)
		urllib3_root.__path__ = []
		sys.modules["urllib3"] = urllib3_root
		sys.modules["urllib3.connection"] = urllib3_connection
		sys.modules["urllib3.connectionpool"] = urllib3_pool
		sys.modules["urllib3.exceptions"] = urllib3_exceptions

	if importlib.util.find_spec("requests") is None:
		requests_adapters = _stand_in_module("requests.adapters", HTTPAdapter=object)
		requests_exceptions = _stand_in_module(
			"requests.exceptions",
			InvalidURL=ValueError,
			InvalidHeader=ValueError,
			RequestException=OSError,
		)

		class _StandInRequestsSession:
			def __init__(self):
				self.headers = {}

			def __enter__(self):
				return self

			def __exit__(self, *exc):
				return False

			def request(self, *args, **kwargs):
				return None

			def post(self, *args, **kwargs):
				return None

			def mount(self, *args, **kwargs):
				return None

		requests_root = _stand_in_module(
			"requests",
			Session=_StandInRequestsSession,
			adapters=requests_adapters,
			exceptions=requests_exceptions,
			RequestException=OSError,
			ConnectionError=ConnectionError,
			ConnectTimeout=TimeoutError,
			ReadTimeout=TimeoutError,
			Timeout=TimeoutError,
		)
		requests_root.__path__ = []
		sys.modules["requests"] = requests_root
		sys.modules["requests.adapters"] = requests_adapters
		sys.modules["requests.exceptions"] = requests_exceptions


_install_stand_ins_if_needed()

import frappe  # noqa: E402

from platform_core.api import model as model_endpoint  # noqa: E402
from platform_core.model_gateway import (  # noqa: E402
	api as gateway_api,
	gateway,
	ledger,
	policy,
	prompt_templates,
	providers,
	usage,
)
from platform_core.model_gateway.doctype.plt_ai_prompt_template.plt_ai_prompt_template import (  # noqa: E402
	PLTAIPromptTemplate,
)

USER_MESSAGES = [{"role": "user", "content": "Order 4820 arrives on Thursday."}]
COMPLETE_PATH = "/api/method/platform_core.api.model.complete"
USAGE_SUMMARY_PATH = "/api/method/platform_core.api.model.usage_summary"
NO_OAUTH_ADDRESS = ""
TEMPLATE_SCHEMA_PATH = (
	PACKAGE_ROOT
	/ "model_gateway"
	/ "doctype"
	/ "plt_ai_prompt_template"
	/ "plt_ai_prompt_template.json"
)
USAGE_LOG_SCHEMA_PATH = (
	PACKAGE_ROOT / "model_gateway" / "doctype" / "plt_ai_usage_log" / "plt_ai_usage_log.json"
)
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
			set_value=self._db_set_value,
			count=lambda doctype, filters=None: 0,
		)
		qb_stand_in = SimpleNamespace(
			DocType=_TableRef,
			get_query=self._qb_get_query,
		)
		patches = [
			_local_attribute(frappe.local, "site", self.site_name),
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


class LocalizedPromptTemplateAndUsageTests(unittest.TestCase):
	def _validate_contract_if_available(
		self,
		endpoint_path: str,
		status_code: int,
		body: dict,
		request_body: dict | None = None,
	) -> None:
		if any(importlib.util.find_spec(pkg) is None for pkg in ("jsonschema", "referencing", "yaml")):
			return
		from platform_core.model_gateway.tests.contract_validation import GatewayContract

		contract = GatewayContract()
		if request_body is not None:
			contract.validate_request(endpoint_path, "POST", request_body)
		contract.validate_response(endpoint_path, "POST", status_code, {"message": body})

	def test_prompt_template_doctype_declares_locale_field_with_description(self):
		template_schema = json.loads(TEMPLATE_SCHEMA_PATH.read_text(encoding="utf-8"))
		self.assertIn("locale", template_schema["field_order"])
		template_fields = {entry["fieldname"]: entry for entry in template_schema["fields"]}
		self.assertIn("locale", template_fields)
		locale_field = template_fields["locale"]
		self.assertIsInstance(locale_field.get("description"), str)
		self.assertTrue(locale_field["description"].strip())

		usage_schema = json.loads(USAGE_LOG_SCHEMA_PATH.read_text(encoding="utf-8"))
		self.assertIn("locale", usage_schema["field_order"])
		usage_fields = {entry["fieldname"]: entry for entry in usage_schema["fields"]}
		self.assertIn("locale", usage_fields)
		self.assertTrue(usage_fields["locale"].get("description", "").strip())

	def test_cc_p301_a_tr_tr_user_selects_tr_template_when_only_tr_exists(self):
		with CCP301TrialSite("cc-p301-a.test") as trial_site:
			caller = trial_site.add_user("ayse@cc-p301-a.test", language="tr-TR")
			trial_site.sign_in(caller)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Sevkiyat notunu {department} ekibi icin ozetleyin.",
				locale="tr",
				status="published",
			)
			request_payload = {
				"route": "cc-p301-route",
				"messages": USER_MESSAGES,
				"limit": 64,
				"template_id": "shipment-brief",
				"template_variables": {"department": "depo"},
			}
			reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="shipment-brief",
				template_variables={"department": "depo"},
			)

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self.assertEqual(reply["template_id"], "shipment-brief")
		self.assertEqual(reply["template_version"], 1)
		self.assertEqual(reply["template_locale"], "tr")
		self.assertEqual(len(FakeLocaleModelProvider.recorded_calls), 1)
		outbound_messages = FakeLocaleModelProvider.recorded_calls[0][2]
		self.assertEqual(
			outbound_messages[0],
			{"role": "system", "content": "Sevkiyat notunu depo ekibi icin ozetleyin."},
		)
		self.assertEqual(len(trial_site.usage_logs), 1)
		recorded_log = next(iter(trial_site.usage_logs.values()))
		self.assertEqual(recorded_log["locale"], "tr-TR")
		self.assertEqual(recorded_log["template_locale"], "tr")
		self._validate_contract_if_available(COMPLETE_PATH, 200, reply, request_payload)

	def test_cc_p301_b_missing_user_language_falls_back_to_en_gb_template(self):
		with CCP301TrialSite("cc-p301-b.test") as trial_site:
			caller = trial_site.add_user("claire@cc-p301-b.test", language="de-DE")
			trial_site.sign_in(caller)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Summarise the shipment note for {department} in British English.",
				locale="en-GB",
				status="published",
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Sevkiyat notunu {department} ekibi icin ozetleyin.",
				locale="tr",
				status="published",
			)
			reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="shipment-brief",
				template_variables={"department": "warehouse"},
			)

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self.assertEqual(reply["template_id"], "shipment-brief")
		self.assertEqual(reply["template_version"], 1)
		self.assertEqual(reply["template_locale"], "en-GB")
		self.assertEqual(len(FakeLocaleModelProvider.recorded_calls), 1)
		self.assertEqual(
			FakeLocaleModelProvider.recorded_calls[0][2][0]["content"],
			"Summarise the shipment note for warehouse in British English.",
		)
		recorded_log = next(iter(trial_site.usage_logs.values()))
		self.assertEqual(recorded_log["locale"], "de-DE")
		self.assertEqual(recorded_log["template_locale"], "en-GB")
		self._validate_contract_if_available(COMPLETE_PATH, 200, reply)

	def test_selection_order_prefers_exact_tag_then_language_root_then_en_gb(self):
		with CCP301TrialSite("cc-p301-order.test") as trial_site:
			tr_region_user = trial_site.add_user("tr.region@cc-p301-order.test", language="tr-TR")
			tr_root_user = trial_site.add_user("tr.root@cc-p301-order.test", language="tr")
			unset_user = trial_site.add_user("default@cc-p301-order.test", language=None)
			trial_site.store_template(
				"dispatch-check",
				3,
				"British English fallback v3.",
				locale="en-GB",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				2,
				"Turkish root template v2.",
				locale="tr",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				1,
				"Turkish regional template v1.",
				locale="tr-TR",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				4,
				"Unpublished regional draft v4.",
				locale="tr-TR",
				status="draft",
			)

			trial_site.sign_in(tr_region_user)
			regional_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

			trial_site.sign_in(tr_root_user)
			root_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

			trial_site.sign_in(unset_user)
			default_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

		self.assertEqual(
			(regional_reply["template_locale"], regional_reply["template_version"]),
			("tr-TR", 1),
		)
		self.assertEqual(
			(root_reply["template_locale"], root_reply["template_version"]),
			("tr", 2),
		)
		self.assertEqual(
			(default_reply["template_locale"], default_reply["template_version"]),
			("en-GB", 3),
		)
		sent_prompts = [call[2][0]["content"] for call in FakeLocaleModelProvider.recorded_calls]
		self.assertEqual(
			sent_prompts,
			[
				"Turkish regional template v1.",
				"Turkish root template v2.",
				"British English fallback v3.",
			],
		)

	def test_cc_p301_c_same_request_in_two_languages_separates_tokens_in_usage_summary(self):
		with CCP301TrialSite("cc-p301-c.test") as trial_site:
			FakeLocaleModelProvider.token_schedule = {
				"[TR]": (28, 11),
				"[EN-GB]": (16, 6),
			}
			turkish_caller = trial_site.add_user("deniz@cc-p301-c.test", language="tr-TR")
			british_caller = trial_site.add_user("oliver@cc-p301-c.test", language="en-GB")
			ai_supervisor = trial_site.add_user(
				"supervisor@cc-p301-c.test",
				language="en-GB",
				roles=("PLT AI Manager",),
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"[TR] Sevkiyat ozetini {department} icin hazirla.",
				locale="tr",
				status="published",
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"[EN-GB] Prepare the shipment brief for {department}.",
				locale="en-GB",
				status="published",
			)

			for active_caller in (turkish_caller, british_caller):
				trial_site.sign_in(active_caller)
				completion_reply = model_endpoint.complete(
					"cc-p301-route",
					USER_MESSAGES,
					limit=64,
					template_id="shipment-brief",
					template_variables={"department": "logistics"},
				)
				self.assertEqual(trial_site.response_box.http_status_code, 200)
				self.assertIn("usage", completion_reply)

			trial_site.sign_in(ai_supervisor)
			summary_payload = model_endpoint.usage_summary()

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self._validate_contract_if_available(USAGE_SUMMARY_PATH, 200, summary_payload, {})
		by_locale = {entry["locale"]: entry for entry in summary_payload["locales"]}
		self.assertEqual(set(by_locale), {"en-GB", "tr-TR"})
		self.assertEqual(
			(
				by_locale["tr-TR"]["requests"],
				by_locale["tr-TR"]["input_tokens"],
				by_locale["tr-TR"]["output_tokens"],
			),
			(1, 28, 11),
		)
		self.assertEqual(
			(
				by_locale["en-GB"]["requests"],
				by_locale["en-GB"]["input_tokens"],
				by_locale["en-GB"]["output_tokens"],
			),
			(1, 16, 6),
		)
		self.assertEqual(len(summary_payload["team"]), 1)
		team_total = summary_payload["team"][0]
		self.assertEqual(
			(team_total["requests"], team_total["input_tokens"], team_total["output_tokens"]),
			(2, 44, 17),
		)

	def test_usage_summary_enforces_manager_role_and_locale_field_permission(self):
		with CCP301TrialSite("cc-p301-auth.test") as trial_site:
			regular_caller = trial_site.add_user("caller@cc-p301-auth.test", language="tr-TR")
			ai_supervisor = trial_site.add_user(
				"supervisor@cc-p301-auth.test",
				language="en-GB",
				roles=("PLT AI Manager",),
			)
			trial_site.sign_in(regular_caller)
			with self.assertRaises(frappe.PermissionError):
				model_endpoint.usage_summary()

			trial_site.sign_in(ai_supervisor)
			trial_site.permitted_usage_fields = [
				field_name for field_name in PERMITTED_USAGE_FIELDS if field_name != "locale"
			]
			with self.assertRaises(frappe.PermissionError):
				model_endpoint.usage_summary()

	def test_doctype_validation_and_constructor_injected_locale_service(self):
		existing_rows: list[SimpleNamespace] = []
		with patch.object(
			frappe,
			"get_all",
			side_effect=lambda _dt, filters=None, **kw: [
				row
				for row in existing_rows
				if row.template_id == filters["template_id"]
				and row.locale == filters["locale"]
				and row.version == filters["version"]
				and row.name != filters["name"][1]
			][:1],
		):
			turkish_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "tr",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Siparis notunu ozetleyin.",
				}
			)
			turkish_doc.validate()
			existing_rows.append(
				SimpleNamespace(name="tpl-tr-1", template_id="order-note", locale="tr", version=1)
			)

			# Same template_id and version in another locale is valid.
			british_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-gb-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "en-GB",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Summarise the order note.",
				}
			)
			british_doc.validate()

			# Same template_id, locale, and version is rejected.
			duplicate_tr = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-dup",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "tr",
					"version": 1,
					"status": "draft",
					"message_role": "system",
					"prompt_content": "Duplicate Turkish version.",
				}
			)
			with self.assertRaises(frappe.ValidationError):
				duplicate_tr.validate()

			bad_locale_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-bad-locale",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "invalid locale!",
					"version": 2,
					"status": "draft",
					"message_role": "system",
					"prompt_content": "Malformed locale tag.",
				}
			)
			with self.assertRaises(frappe.ValidationError):
				bad_locale_doc.validate()

			mutated_locale_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "en-GB",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Siparis notunu ozetleyin.",
					"_before_save": SimpleNamespace(
						template_id="order-note",
						locale="tr",
						version=1,
						status="published",
						message_role="system",
						prompt_content="Siparis notunu ozetleyin.",
					),
				}
			)
			with self.assertRaises(frappe.ValidationError):
				mutated_locale_doc.validate()

		class StaticLocaleReader(prompt_templates.UserLocaleReader):
			def __init__(self, active_tag: str):
				self._active_tag = active_tag

			def current_locale(self) -> str:
				return self._active_tag

		store = prompt_templates.InMemoryPromptTemplateStore(
			[
				prompt_templates.PromptTemplate(
					template_id="greeting",
					locale="en-GB",
					version=1,
					content="Good morning, {person}.",
					status="published",
				),
				prompt_templates.PromptTemplate(
					template_id="greeting",
					locale="tr",
					version=1,
					content="Gunaydin, {person}.",
					status="published",
				),
			]
		)
		injected_service = prompt_templates.PromptTemplateService(
			store,
			locale_reader=StaticLocaleReader("tr-TR"),
		)
		with CCP301TrialSite("cc-p301-injected.test") as trial_site:
			caller = trial_site.add_user("injected@cc-p301-injected.test", language="en-GB")
			trial_site.sign_in(caller)
			injected_reply = gateway_api.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="greeting",
				template_variables={"person": "Ece"},
				template_service=injected_service,
			)
		self.assertEqual(injected_reply["template_locale"], "tr")
		self.assertEqual(
			FakeLocaleModelProvider.recorded_calls[0][2][0]["content"],
			"Gunaydin, Ece.",
		)


if __name__ == "__main__":
	unittest.main()
