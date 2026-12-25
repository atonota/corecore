# SPDX-License-Identifier: MIT
"""CC-146: enforce a per-company spending limit on model gateway calls.

Each case runs in its own isolated cc-146 company arena with its own Frappe site,
site configuration, in-memory database tables, locks, user session and local
sample provider. No request leaves the process or contacts a real provider.

- CC-146-A: a company has a spending limit of 10 units. A request reserves the
  5-unit upper-bound estimate before calling the sample provider, settles at
  3 units from the provider's reported usage, refunds the unused 2 units, and
  leaves 7 units available.
- CC-146-B: in a separate company arena, a request whose estimated cost exceeds
  the remaining balance is denied before any provider call and creates no
  additional cost.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE_ROOT.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
FIXED_NOW = datetime(2026, 12, 25, 9, 0, 0)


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


def _install_stand_ins_if_needed() -> None:
	if REAL_FRAPPE:
		return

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
			return function

		return decorator

	local_state = SimpleNamespace(
		site="bootstrap.cc-146.localhost",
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
		add_to_date=lambda moment, **kwargs: moment,
		add_days=lambda moment, days: moment,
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
	frappe_document = _stand_in_module("frappe.model.document", Document=object)
	frappe_doctype = _stand_in_module("frappe.core.doctype")
	frappe_module.utils = frappe_utils
	frappe_module.model = frappe_model

	api_pkg = _stand_in_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE_ROOT / "api")]
	frappe_module.__path__ = []
	frappe_utils.__path__ = []
	frappe_model.__path__ = []
	frappe_utils.now = lambda: FIXED_NOW.isoformat()
	frappe_utils.get_url = lambda path="": f"https://cc-146.localhost{path}"
	frappe_rate_limiter = _stand_in_module(
		"frappe.rate_limiter",
		rate_limit=lambda *args, **kwargs: (lambda function: function),
	)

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

		requests_session = _StandInRequestsSession
		requests_root = _stand_in_module(
			"requests",
			Session=requests_session,
			adapters=requests_adapters,
			RequestException=OSError,
			ConnectTimeout=TimeoutError,
			ReadTimeout=TimeoutError,
			Timeout=TimeoutError,
		)
		requests_root.__path__ = []
		sys.modules["requests"] = requests_root
		sys.modules["requests.adapters"] = requests_adapters


_install_stand_ins_if_needed()

import frappe  # noqa: E402

from platform_core.api import model as model_endpoint  # noqa: E402
from platform_core.model_gateway import (  # noqa: E402
	api as gateway_api,
	gateway,
	ledger,
	policy,
	providers,
	spending_limit,
)

SAMPLE_MESSAGES = [{"role": "user", "content": "Summarize the local company note."}]
ROUTE_ROLE = "CC146 Route Member"


class _ArenaLock:
	def __init__(self, held_keys: set[str], lock_key: str):
		self._held_keys = held_keys
		self._lock_key = lock_key

	def acquire(self, blocking_timeout: float = 0.4) -> bool:
		del blocking_timeout
		if self._lock_key in self._held_keys:
			return False
		self._held_keys.add(self._lock_key)
		return True

	def release(self) -> None:
		self._held_keys.discard(self._lock_key)


class _ArenaCache:
	def __init__(self, site_name: str):
		self._site_name = site_name
		self._entries: dict[str, object] = {}
		self._held_locks: set[str] = set()

	def make_key(self, raw_key: str) -> str:
		return f"{self._site_name}:{raw_key}"

	def get(self, cache_key: str):
		return self._entries.get(cache_key)

	def set(self, cache_key: str, stored_entry: object, ex: int | None = None) -> None:
		del ex
		self._entries[cache_key] = stored_entry

	def lock(self, lock_key: str, timeout: int = 10) -> _ArenaLock:
		del timeout
		return _ArenaLock(self._held_locks, lock_key)


class _InsertedUsageDoc:
	def __init__(self, table: dict[str, dict], fields: dict):
		self._table = table
		self._fields = dict(fields)
		self.name = fields["name"]

	def db_insert(self) -> None:
		self._table[self.name] = dict(self._fields)


def _matches_filters(record: dict, filters: dict) -> bool:
	for field_name, condition in (filters or {}).items():
		candidate = record.get(field_name)
		if isinstance(condition, list):
			operator, operand = condition
			if operator == "in" and candidate not in operand:
				return False
			if operator == "not in" and candidate in operand:
				return False
			if operator == ">=" and (candidate is None or candidate < operand):
				return False
			if operator == "<=" and (candidate is None or candidate > operand):
				return False
			if operator == ">" and (candidate is None or candidate <= operand):
				return False
			if operator == "<" and (candidate is None or candidate >= operand):
				return False
			if operator == "between" and (candidate is None or not (operand[0] <= candidate <= operand[1])):
				return False
		elif candidate != condition:
			return False
	return True


class _QueryRunner:
	def __init__(self, rows: list[dict]):
		self._rows = rows

	def run(self, as_dict: bool = False):
		if as_dict:
			return [SimpleNamespace(**row) for row in self._rows]
		return self._rows


class _LockingSelect:
	def __init__(self, table_rows: dict[str, dict], selected_fields: tuple[str, ...]):
		self._table_rows = table_rows
		self._selected_fields = selected_fields
		self._target_name: str | None = None

	def where(self, criterion) -> _LockingSelect:
		self._target_name = criterion
		return self

	def for_update(self) -> _LockingSelect:
		return self

	def run(self, as_dict: bool = False):
		del as_dict
		found = self._table_rows.get(self._target_name or "")
		if found is None:
			return []
		projected = {}
		for column in self._selected_fields:
			field_key = column.field_name if isinstance(column, _CastColumn) else str(column)
			cell = found.get(field_key)
			if isinstance(cell, Decimal):
				projected[field_key] = format(cell, "f")
			else:
				projected[field_key] = cell
		return [SimpleNamespace(**projected)]


class _EqualTableRef:
	def __init__(self, doctype_name: str):
		self.doctype_name = doctype_name
		self.name = _NameColumn()

	def __getitem__(self, field_name: str) -> str:
		return field_name


class _NameColumn:
	def __eq__(self, other: object):  # type: ignore[override]
		return other


class SampleCompanyProvider(providers.ModelProvider):
	"""Local fixture provider that never touches the network and reports fixed token counts."""

	capabilities = frozenset({"text", "tools", "json_schema"})
	input_tokens: ClassVar[int] = 1000
	output_tokens: ClassVar[int] = 2000
	reply_text: ClassVar[str] = "Sample completion."
	failure: ClassVar[Exception | None] = None
	calls: ClassVar[list[dict]] = []
	observed_available: ClassVar[list[Decimal | None]] = []

	def send(self, model, request, **options):
		del options
		type(self).calls.append({"api": self.endpoint.api, "model": model, "limit": request.limit})
		type(self).observed_available.append(gateway_api.available_spending())
		if type(self).failure is not None:
			raise type(self).failure
		return {
			"reply": type(self).reply_text,
			"tokens_in": type(self).input_tokens,
			"tokens_out": type(self).output_tokens,
		}

	def to_result(self, model, raw):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw["reply"],
			tool_calls=(),
			input_tokens=raw["tokens_in"],
			output_tokens=raw["tokens_out"],
		)


class CC146CompanyArena:
	"""Isolated per-company Frappe site arena for CC-146 acceptance tests."""

	def __init__(
		self,
		case_code: str,
		*,
		limit_amount: str | int | None = "10",
		currency: str = "USD",
		raw_spending_setting: object = None,
		user_roles: tuple[str, ...] = (ROUTE_ROLE,),
	):
		self.site_name = f"{case_code}.cc-146.localhost"
		self.user_email = f"member-{case_code}@cc-146.example.test"
		self.session_sid = f"sid-cc-146-{case_code}"
		self.route_name = f"cc146-route-{case_code}"
		self.provider_name = f"cc146-provider-{case_code}"
		self.first_account = f"cc146-account-1-{case_code}"
		self.second_account = f"cc146-account-2-{case_code}"
		self.first_api = f"cc146-api-1-{case_code}"
		self.second_api = f"cc146-api-2-{case_code}"
		self.model_name = f"cc146-model-{case_code}"
		self.roles = list(user_roles)
		self.cache = _ArenaCache(self.site_name)
		self.response_box = SimpleNamespace(http_status_code=200)

		if raw_spending_setting is not None:
			spending_setting = raw_spending_setting
		elif limit_amount is None:
			spending_setting = None
		else:
			spending_setting = {"limit": limit_amount, "currency": currency}

		self.site_conf: dict[str, object] = {
			"model_gateway_endpoints": {
				"https://provider-one.cc-146.invalid": "external",
				"https://provider-two.cc-146.invalid": "external",
			}
		}
		if spending_setting is not None:
			self.site_conf[spending_limit.CONFIG_KEY] = spending_setting

		# Neither provider account has an account-level cap; only the company limit governs spend.
		self.tables: dict[str, dict[str, dict]] = {
			"User": {self.user_email: {"name": self.user_email, "enabled": 1}},
			"PLT AI Provider": {
				self.provider_name: {
					"name": self.provider_name,
					"enabled": 1,
					"adapter": "cc146_sample",
					"default_url": "",
				}
			},
			"PLT AI Account": {
				self.first_account: {
					"name": self.first_account,
					"provider": self.provider_name,
					"enabled": 1,
					"has_monthly_budget": 0,
					"monthly_budget": Decimal("0"),
					"currency": currency,
					"organization_id": "",
					"project_id": "",
				},
				self.second_account: {
					"name": self.second_account,
					"provider": self.provider_name,
					"enabled": 1,
					"has_monthly_budget": 0,
					"monthly_budget": Decimal("0"),
					"currency": currency,
					"organization_id": "",
					"project_id": "",
				},
			},
			"PLT AI API": {
				self.first_api: {
					"name": self.first_api,
					"account": self.first_account,
					"allowed_models": "[]",
					"enabled": 1,
					"health_status": "healthy",
					"priority": 1,
					"weight": 1,
					"modified": "v1",
					"base_url": "https://provider-one.cc-146.invalid",
					"auth_type": "none",
					"oauth_client_id": "",
					"requests_per_minute": 0,
					"tokens_per_minute": 0,
				},
				self.second_api: {
					"name": self.second_api,
					"account": self.second_account,
					"allowed_models": "[]",
					"enabled": 1,
					"health_status": "healthy",
					"priority": 2,
					"weight": 1,
					"modified": "v1",
					"base_url": "https://provider-two.cc-146.invalid",
					"auth_type": "none",
					"oauth_client_id": "",
					"requests_per_minute": 0,
					"tokens_per_minute": 0,
				},
			},
			"PLT AI Model": {
				self.model_name: {
					"name": self.model_name,
					"provider": self.provider_name,
					"model_id": "cc146-sample-model",
					"enabled": 1,
					"context_size": 1000,
					"prices_known": 1,
					"input_price": "1000",
					"output_price": "1000",
					"cost_currency": currency,
					"capabilities": "[]",
					"output_tokens_per_second": 500,
				}
			},
			"PLT AI Route": {
				self.route_name: {
					"name": self.route_name,
					"enabled": 1,
					"required_role": ROUTE_ROLE,
					"selection_mode": "priority",
					"cost_currency": currency,
					"required_capabilities": "[]",
					"data_policy": "masked",
					"targets": [
						SimpleNamespace(api=self.first_api, model=self.model_name),
						SimpleNamespace(api=self.second_api, model=self.model_name),
					],
				}
			},
			"PLT AI Usage Log": {},
		}
		self.singles = {"PLT AI Settings": {"disable_ai": 0}}
		self._committed_usage: dict[str, dict] = {}

	def record_prior_settled_spend(self, amount: str, *, currency: str = "USD") -> str:
		record_name = f"prior-{len(self.tables['PLT AI Usage Log']) + 1}"
		entry = {
			"name": record_name,
			"attempted_at": FIXED_NOW,
			"user": self.user_email,
			"session_id": None,
			"route": self.route_name,
			"provider": self.provider_name,
			"account": self.first_account,
			"api": self.first_api,
			"model": self.model_name,
			"currency": currency,
			"result": "success",
			"usage_known": 1,
			"input_tokens": 1000,
			"output_tokens": 0,
			"cost": Decimal(amount),
			"cost_known": 1,
			"reserved_cost": Decimal(amount),
			"reservation_known": 1,
			"reserved_tokens": 1000,
		}
		self.tables["PLT AI Usage Log"][record_name] = dict(entry)
		self._committed_usage[record_name] = dict(entry)
		return record_name

	def usage_logs(self) -> list[dict]:
		return [dict(row) for row in self.tables["PLT AI Usage Log"].values()]

	def settled_total(self) -> Decimal:
		total = Decimal(0)
		for row in self.tables["PLT AI Usage Log"].values():
			if row["result"] in ledger.POTENTIALLY_BILLED:
				if row["result"] not in ledger.UNSETTLED and row.get("cost_known"):
					total += Decimal(str(row["cost"]))
				elif row.get("reservation_known"):
					total += Decimal(str(row["reserved_cost"]))
		return total

	def _get_doc(self, doctype_or_dict, record_name: str | None = None):
		if isinstance(doctype_or_dict, dict):
			if doctype_or_dict.get("doctype") == "PLT AI Usage Log":
				return _InsertedUsageDoc(self.tables["PLT AI Usage Log"], doctype_or_dict)
			raise AssertionError(f"Unexpected dict get_doc: {doctype_or_dict}")
		table = self.tables.get(doctype_or_dict, {})
		if record_name not in table:
			raise frappe.DoesNotExistError(record_name)
		return SimpleNamespace(**table[record_name])

	def _get_all(self, doctype_name: str, filters=None, fields=None, limit=None):
		del fields
		matching = [
			SimpleNamespace(**row)
			for row in self.tables.get(doctype_name, {}).values()
			if _matches_filters(row, filters or {})
		]
		return matching[:limit] if isinstance(limit, int) else matching

	def _get_value(self, doctype_name: str, filters, field_name: str):
		table = self.tables.get(doctype_name, {})
		if isinstance(filters, str):
			row = table.get(filters)
			return row.get(field_name) if row else None
		for row in table.values():
			if _matches_filters(row, filters):
				return row.get(field_name)
		return None

	def _set_value(self, doctype_name: str, filters, field_or_values, single_entry=None, **kwargs):
		del kwargs
		updates = (
			dict(field_or_values)
			if isinstance(field_or_values, dict)
			else {str(field_or_values): single_entry}
		)
		table = self.tables.get(doctype_name, {})
		if isinstance(filters, str):
			if filters in table:
				table[filters].update(updates)
			return
		for row in table.values():
			if _matches_filters(row, filters):
				row.update(updates)

	def _count(self, doctype_name: str, filters=None) -> int:
		return sum(
			1 for row in self.tables.get(doctype_name, {}).values() if _matches_filters(row, filters or {})
		)

	def _commit(self) -> None:
		self._committed_usage = {
			row_id: dict(row) for row_id, row in self.tables["PLT AI Usage Log"].items()
		}

	def _rollback(self, **kwargs) -> None:
		del kwargs
		self.tables["PLT AI Usage Log"] = {
			row_id: dict(row) for row_id, row in self._committed_usage.items()
		}

	def _qb_from(self, table_ref: _EqualTableRef):
		table_rows = self.tables.get(table_ref.doctype_name, {})
		return SimpleNamespace(
			select=lambda *columns: _LockingSelect(table_rows, columns),
		)

	def _qb_get_query(
		self,
		doctype_name: str,
		*,
		filters=None,
		fields=None,
		order_by: str = "name asc",
		limit: int = 500,
		ignore_permissions: bool = True,
	):
		del fields, order_by, ignore_permissions
		rows = [
			{
				key: (format(cell, "f") if isinstance(cell, Decimal) else cell)
				for key, cell in row.items()
			}
			for row in sorted(self.tables.get(doctype_name, {}).values(), key=lambda entry: entry["name"])
			if _matches_filters(row, filters or {})
		]
		return _QueryRunner(rows[:limit])

	@contextmanager
	def activate(self, provider_class=SampleCompanyProvider):
		"""Bind Frappe and network boundaries to this isolated company site."""
		db_stand_in = SimpleNamespace(
			transaction_writes=0,
			commit=self._commit,
			rollback=self._rollback,
			get_value=self._get_value,
			set_value=self._set_value,
			count=self._count,
			get_singles_dict=lambda doctype_name: dict(self.singles.get(doctype_name, {})),
		)
		qb_stand_in = SimpleNamespace(
			DocType=_EqualTableRef,
			from_=self._qb_from,
			get_query=self._qb_get_query,
		)
		request_stand_in = SimpleNamespace(cookies={"sid": self.session_sid})
		session_stand_in = SimpleNamespace(user=self.user_email, sid=self.session_sid)
		self.response_box.http_status_code = 200

		def forbid_network(*args, **kwargs):
			raise AssertionError(f"Real network access is forbidden in CC-146: {args} {kwargs}")

		with ExitStack() as stack:
			stack.enter_context(patch.object(frappe, "conf", self.site_conf))
			stack.enter_context(patch.object(frappe, "db", db_stand_in))
			stack.enter_context(patch.object(frappe, "qb", qb_stand_in))
			stack.enter_context(patch.object(frappe, "cache", self.cache))
			stack.enter_context(patch.object(frappe, "session", session_stand_in))
			stack.enter_context(patch.object(frappe, "get_doc", side_effect=self._get_doc))
			stack.enter_context(patch.object(frappe, "get_all", side_effect=self._get_all))
			stack.enter_context(patch.object(frappe, "get_roles", return_value=list(self.roles)))
			stack.enter_context(patch.object(frappe, "get_request_header", return_value=""))
			stack.enter_context(patch.object(frappe.local, "site", self.site_name))
			stack.enter_context(patch.object(frappe.local, "conf", self.site_conf))
			stack.enter_context(patch.object(frappe.local, "request", request_stand_in, create=True))
			stack.enter_context(patch.object(frappe.local, "response", self.response_box))
			stack.enter_context(patch.object(ledger, "now_datetime", return_value=FIXED_NOW))
			stack.enter_context(patch.object(ledger, "store_reference", return_value=None))
			stack.enter_context(patch.object(ledger, "register_event"))
			stack.enter_context(patch.object(gateway.conversation, "session_id", return_value=None))
			stack.enter_context(patch.dict(providers.BUILT_IN, {"cc146_sample": provider_class}))
			stack.enter_context(patch.object(socket, "create_connection", side_effect=forbid_network))
			stack.enter_context(patch.object(socket.socket, "connect", side_effect=forbid_network))
			yield self

	def call_complete_http(self, *, output_limit: int, provider_class=SampleCompanyProvider):
		"""Invoke the real whitelisted HTTP entry point of the model gateway."""
		with self.activate(provider_class=provider_class):
			body = model_endpoint.complete(
				route=self.route_name,
				messages=SAMPLE_MESSAGES,
				limit=output_limit,
			)
			return self.response_box.http_status_code, body


class TestCC146CompanySpendingLimit(unittest.TestCase):
	def setUp(self):
		SampleCompanyProvider.input_tokens = 1000
		SampleCompanyProvider.output_tokens = 2000
		SampleCompanyProvider.reply_text = "Sample completion."
		SampleCompanyProvider.failure = None
		SampleCompanyProvider.calls = []
		SampleCompanyProvider.observed_available = []

	def test_cc_146_a_three_unit_request_from_ten_reserves_estimate_refunds_unused_and_leaves_seven(self):
		"""CC-146-A: 3-unit request out of 10 reserves 5 first, refunds 2, leaves 7 available."""
		arena_a = CC146CompanyArena("a", limit_amount="10", currency="USD")

		with arena_a.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("10"))

		# Model context is 1000 tokens and output limit is 4000 tokens at 1000 USD / 1M tokens:
		# upper-bound reservation is 5 units before dispatch; actual usage is 1000 + 2000 = 3 units.
		status_code, payload = arena_a.call_complete_http(output_limit=4000)

		self.assertEqual(status_code, 200, payload)
		self.assertEqual(payload["text"], "Sample completion.")
		self.assertEqual(payload["usage"], {"input": 1000, "output": 2000})
		self.assertEqual(len(SampleCompanyProvider.calls), 1)
		# Before the provider returned, the 5-unit estimated cost was already reserved (10 - 5 = 5).
		self.assertEqual(SampleCompanyProvider.observed_available, [Decimal("5")])

		# After completion, the unused 2 units were refunded so available spending is 7.
		with arena_a.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("7"))

		(recorded_attempt,) = arena_a.usage_logs()
		self.assertEqual(recorded_attempt["result"], "success")
		self.assertEqual(Decimal(str(recorded_attempt["reserved_cost"])), Decimal("5"))
		self.assertEqual(Decimal(str(recorded_attempt["cost"])), Decimal("3"))
		self.assertEqual(arena_a.settled_total(), Decimal("3"))

	def test_cc_146_b_request_exceeding_remaining_balance_is_refused_with_no_extra_cost(self):
		"""CC-146-B: an isolated request exceeding remaining spend is denied and adds zero cost."""
		arena_b = CC146CompanyArena("b", limit_amount="10", currency="USD")
		arena_b.record_prior_settled_spend("8", currency="USD")

		with arena_b.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("2"))

		# Estimated cost is 1000 + 2000 = 3 units, which exceeds the 2 remaining units.
		# Both provider accounts on the route have no account cap, yet the company limit stops both.
		status_code, payload = arena_b.call_complete_http(output_limit=2000)

		self.assertEqual(status_code, 429, payload)
		self.assertEqual(payload, {"error": "quota_exceeded"})
		self.assertEqual(SampleCompanyProvider.calls, [])
		self.assertEqual(arena_b.settled_total(), Decimal("8"))
		self.assertEqual(len(arena_b.usage_logs()), 1)

		with arena_b.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("2"))

	def test_unbilled_provider_failure_refunds_the_entire_reserved_estimate(self):
		arena = CC146CompanyArena("refund", limit_amount="10", currency="USD")
		SampleCompanyProvider.failure = providers.adapters.GatewayError(
			"connect_failed", may_be_billed=False
		)

		status_code, payload = arena.call_complete_http(output_limit=3000)

		self.assertEqual(status_code, 503, payload)
		# Both targets now cool down, so the answer also says when to try again (CC-147).
		retry_after = payload.pop("retry_after", None)
		self.assertIsInstance(retry_after, int, payload)
		self.assertGreaterEqual(retry_after, 1)
		self.assertEqual(payload, {"error": "provider_unavailable"})
		# Both route targets reserved 4 units while attempting, and each refunded all 4 on failure.
		self.assertEqual(SampleCompanyProvider.observed_available, [Decimal("6"), Decimal("6")])
		self.assertEqual(arena.settled_total(), Decimal("0"))
		with arena.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("10"))

	def test_each_company_site_keeps_its_own_spending_balance_and_checks_permissions(self):
		first_company = CC146CompanyArena("company-one", limit_amount="10", currency="USD")
		second_company = CC146CompanyArena("company-two", limit_amount="10", currency="USD")
		unauthorized_company = CC146CompanyArena(
			"unauthorized", limit_amount="10", currency="USD", user_roles=("Desk User",)
		)

		status_code, first_reply = first_company.call_complete_http(output_limit=4000)
		self.assertEqual(status_code, 200, first_reply)

		with first_company.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("7"))
		with second_company.activate():
			self.assertEqual(gateway_api.available_spending(), Decimal("10"))

		with self.assertRaises(frappe.PermissionError):
			unauthorized_company.call_complete_http(output_limit=1000)
		self.assertEqual(unauthorized_company.usage_logs(), [])

	def test_limiter_takes_services_through_constructor_and_fails_closed_on_invalid_inputs(self):
		for bad_policy_source, bad_cost_store in (
			(None, SimpleNamespace(spent=lambda currency: Decimal(0))),
			(SimpleNamespace(applies=lambda: True, read=lambda: None), None),
		):
			with self.subTest(policy_source=bad_policy_source), self.assertRaises(TypeError):
				spending_limit.CompanySpendingLimiter(bad_policy_source, bad_cost_store)

		policy_source = spending_limit.SiteSpendingPolicySource(
			lambda: {"limit": "10.50", "currency": "TRY"}
		)
		recorded_spend = Decimal("3.25")
		cost_store = SimpleNamespace(
			spent=lambda currency: recorded_spend if currency == "TRY" else None
		)
		limiter = spending_limit.CompanySpendingLimiter(policy_source, cost_store)

		self.assertTrue(limiter.applies())
		self.assertEqual(limiter.available(), Decimal("7.25"))
		self.assertEqual(limiter.authorize(Decimal("7.25"), "TRY"), Decimal("0.00"))

		for estimated_cost, model_currency in (
			(Decimal("7.26"), "TRY"),
			(None, "TRY"),
			(Decimal("1"), "USD"),
		):
			with (
				self.subTest(cost=estimated_cost, currency=model_currency),
				self.assertRaises(policy.Denied) as caught,
			):
				limiter.authorize(estimated_cost, model_currency)
			self.assertEqual((caught.exception.status, caught.exception.code), (429, "quota_exceeded"))

		for invalid_setting in (
			"10",
			{"limit": "10"},
			{"limit": -1, "currency": "USD"},
			{"limit": 10.5, "currency": "USD"},
			{"limit": True, "currency": "USD"},
			{"limit": "10", "currency": "usd"},
			{"limit": "10", "currency": "USD", "extra": 1},
		):
			broken_source = spending_limit.SiteSpendingPolicySource(lambda raw=invalid_setting: raw)
			broken_limiter = spending_limit.CompanySpendingLimiter(broken_source, cost_store)
			with self.subTest(setting=invalid_setting), self.assertRaises(policy.Denied) as caught:
				broken_limiter.authorize(Decimal("1"), "USD")
			self.assertEqual(
				(caught.exception.status, caught.exception.code), (503, "gateway_unavailable")
			)


if __name__ == "__main__":
	unittest.main()
