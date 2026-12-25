# SPDX-License-Identifier: MIT
"""CC-150: store prompt templates with ID and version, and pin the active version per request.

Each case runs in its own isolated cc-150 arena with separate site state, template
records, usage logs, and local sample providers. No request contacts a real provider.

- CC-150-A: run completion with the published second version. The provider receives
  version 2's rendered prompt and the response carries the used version.
- CC-150-B: test unpublished draft templates in a separate arena. Draft content never
  enters a live provider request and explicit draft requests are rejected before dispatch.
"""

from __future__ import annotations

import importlib.util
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
FIXED_NOW = datetime(2026, 12, 25, 10, 0, 0)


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
		site="bootstrap.cc-150.localhost",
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
		get_url=lambda path="": f"https://cc-150.localhost{path}",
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
	adapters,
	api as gateway_api,
	gateway,
	ledger,
	policy,
	prompt_templates,
	providers,
)
from platform_core.model_gateway.doctype.plt_ai_prompt_template.plt_ai_prompt_template import (  # noqa: E402
	PLTAIPromptTemplate,
)

USER_MESSAGES = [{"role": "user", "content": "Delivery moved to Tuesday morning."}]
COMPLETE_PATH = "/api/method/platform_core.api.model.complete"
# The sample endpoint uses no OAuth, so it has no token address.
NO_OAUTH_URL = ""


def _fixture_target(
	api_name: str = "cc-150-api",
	priority: int = 0,
	account_name: str = "cc-150-account",
) -> gateway.Target:
	return gateway.Target(
		SimpleNamespace(
			name=api_name,
			account=account_name,
			allowed_models="[]",
			enabled=1,
			health_status="healthy",
			priority=priority,
			weight=1,
			modified="cc-150-rev",
			base_url="https://sample.provider.invalid",
			auth_type="none",
			oauth_client_id="",
			oauth_token_url=NO_OAUTH_URL,
		),
		SimpleNamespace(name=account_name, enabled=1, has_monthly_budget=0, currency="USD"),
		SimpleNamespace(name="cc-150-provider", enabled=1, adapter="cc150_sample", default_url=""),
		SimpleNamespace(
			name="cc-150-model",
			provider="cc-150-provider",
			model_id="cc-150-model-id",
			enabled=1,
			context_size=256,
			prices_known=0,
			cost_currency="USD",
			capabilities='["text"]',
			output_tokens_per_second=200,
		),
	)


class SamplePromptProvider(providers.ModelProvider):
	"""Local sample provider that records requests without touching the network."""

	capabilities = frozenset({providers.TEXT})
	recorded_calls: ClassVar[list] = []
	on_call: ClassVar[object] = None

	def send(self, model, request, **options):
		del options
		hook = type(self).on_call
		type(self).recorded_calls.append((self.endpoint.api, model, list(request.messages)))
		if callable(hook):
			hook(self.endpoint.api, model, request)
		return {"reply_text": "Sample summary ready.", "in_count": 14, "out_count": 5}

	def to_result(self, model, raw):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw["reply_text"],
			tool_calls=(),
			input_tokens=raw["in_count"],
			output_tokens=raw["out_count"],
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


class _ArenaLock:
	def acquire(self, blocking_timeout=None):
		del blocking_timeout
		return True

	def release(self):
		return None


class _ArenaCache:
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
		return _ArenaLock()


class CC150Arena:
	"""Isolated cc-150 trial arena with its own site records, usage table, and sample provider."""

	def __init__(self, site_name: str, *targets: gateway.Target):
		self.site_name = site_name
		resolved_targets = targets or (_fixture_target(),)
		self.targets = {entry.api.name: entry for entry in resolved_targets}
		self.route = SimpleNamespace(
			name="cc-150-route",
			enabled=1,
			required_role="CC150 Member",
			selection_mode="priority",
			cost_currency="USD",
			required_capabilities="[]",
			data_policy="local_only",
		)
		self.template_rows: list[dict] = []
		self.usage_logs: dict[str, dict] = {}
		self.cache = _ArenaCache()
		self.stack = ExitStack()
		self.response_box = SimpleNamespace(http_status_code=200)

	def store_template(
		self,
		template_id: str,
		version: int,
		prompt_content: str,
		*,
		status: str = "draft",
		message_role: str = "system",
	) -> dict:
		record = {
			"name": f"{self.site_name}:{template_id}:v{version}",
			"template_id": template_id,
			"version": version,
			"status": status,
			"message_role": message_role,
			"prompt_content": prompt_content,
		}
		self.template_rows.append(record)
		return record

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
			arena = self

			class _UsageDoc:
				name = usage_row["name"]

				def db_insert(self):
					arena.usage_logs[usage_row["name"]] = usage_row

			return _UsageDoc()
		raise frappe.DoesNotExistError(str(payload))

	def _lock_row(self, doctype: str, record_name: str, fields):
		del fields
		if doctype == "User":
			return SimpleNamespace(name=record_name, enabled=1)
		for target in self.targets.values():
			if doctype == "PLT AI Account" and target.account.name == record_name:
				return SimpleNamespace(
					name=target.account.name,
					enabled=1,
					has_monthly_budget=0,
					monthly_budget="0",
					currency="USD",
				)
			if doctype == "PLT AI API" and target.api.name == record_name:
				return SimpleNamespace(
					name=target.api.name,
					account=target.account.name,
					modified=target.api.modified,
					enabled=1,
					requests_per_minute=0,
					tokens_per_minute=0,
				)
		raise policy.Denied(503, "provider_unavailable")

	def _db_get_value(self, doctype: str, filters, fieldname: str):
		if doctype == "User" and fieldname == "enabled":
			return 1
		if doctype == "PLT AI Usage Log" and isinstance(filters, str):
			stored = self.usage_logs.get(filters)
			return stored.get(fieldname) if stored else None
		return None

	def _db_set_value(self, doctype: str, filters, *remaining, **kwargs):
		del kwargs
		if doctype == "PLT AI Usage Log" and isinstance(filters, dict) and remaining:
			updates = remaining[0]
			log_row = self.usage_logs.get(filters.get("name", ""))
			if isinstance(updates, dict) and log_row and log_row.get("result") == filters.get("result"):
				log_row.update(updates)

	def __enter__(self):
		SamplePromptProvider.recorded_calls = []
		SamplePromptProvider.on_call = None
		session_state = SimpleNamespace(user=f"member@{self.site_name}", sid="cc150-sid")
		request_state = SimpleNamespace(cookies={"sid": "cc150-sid"})
		site_conf = {
			"model_gateway_endpoints": {
				"https://sample.provider.invalid": {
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
			set_value=self._db_set_value,
			count=lambda doctype, filters=None: 0,
		)
		patches = [
			_local_attribute(frappe.local, "site", self.site_name),
			_local_attribute(frappe.local, "conf", site_conf),
			_local_attribute(frappe.local, "session", session_state),
			_local_attribute(frappe.local, "request", request_state),
			_local_attribute(frappe.local, "response", self.response_box),
			_local_attribute(frappe.local, "db", db_stand_in),
			patch.object(frappe, "conf", site_conf),
			patch.object(frappe, "session", session_state),
			patch.object(frappe, "db", db_stand_in),
			patch.object(frappe, "cache", self.cache),
			patch.object(frappe, "get_roles", return_value=["CC150 Member"]),
			patch.object(frappe, "get_request_header", return_value=None),
			patch.object(frappe, "get_all", side_effect=self._query_all),
			patch.object(frappe, "get_doc", side_effect=self._build_doc),
			patch.object(gateway, "require_enabled"),
			patch.object(gateway, "route_targets", return_value=(self.route, list(self.targets.values()))),
			patch.object(gateway, "_target", side_effect=lambda api_name, _model_name: self.targets[api_name]),
			patch.object(gateway, "lock_row", side_effect=self._lock_row),
			patch.object(gateway.plan_quota, "applies", return_value=False),
			patch.object(gateway.conversation, "session_id", return_value=None),
			patch.dict(providers.BUILT_IN, {"cc150_sample": SamplePromptProvider}),
		]
		for active_patch in patches:
			self.stack.enter_context(active_patch)
		return self

	def __exit__(self, *exc):
		SamplePromptProvider.on_call = None
		return self.stack.__exit__(*exc)


class VersionedPromptTemplateTests(unittest.TestCase):
	def _validate_contract_if_available(self, status_code: int, body: dict, request_body: dict | None = None):
		if any(importlib.util.find_spec(pkg) is None for pkg in ("jsonschema", "referencing", "yaml")):
			return
		from platform_core.model_gateway.tests.contract_validation import GatewayContract

		contract = GatewayContract()
		if request_body is not None:
			contract.validate_request(COMPLETE_PATH, "POST", request_body)
		contract.validate_response(COMPLETE_PATH, "POST", status_code, {"message": body})

	def test_cc_150_a_published_second_version_runs_and_response_carries_version(self):
		with CC150Arena("published.cc-150.localhost") as arena:
			arena.store_template(
				"note-summary",
				1,
				"Summarize in one short phrase.",
				status="published",
			)
			arena.store_template(
				"note-summary",
				2,
				"Summarize the customer note for {department} in two clear sentences.",
				status="published",
			)
			request_payload = {
				"route": "cc-150-route",
				"messages": USER_MESSAGES,
				"limit": 64,
				"template_id": "note-summary",
				"template_variables": {"department": "logistics"},
			}
			response = model_endpoint.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="note-summary",
				template_variables={"department": "logistics"},
			)

		self.assertEqual(arena.response_box.http_status_code, 200)
		self.assertEqual(response["text"], "Sample summary ready.")
		self.assertEqual(response["template_id"], "note-summary")
		self.assertEqual(response["template_version"], 2)
		self.assertEqual(len(SamplePromptProvider.recorded_calls), 1)
		called_api, called_model, outbound_messages = SamplePromptProvider.recorded_calls[0]
		self.assertEqual((called_api, called_model), ("cc-150-api", "cc-150-model-id"))
		self.assertEqual(
			outbound_messages,
			[
				{
					"role": "system",
					"content": "Summarize the customer note for logistics in two clear sentences.",
				},
				*USER_MESSAGES,
			],
		)
		self.assertEqual(len(arena.usage_logs), 1)
		usage_entry = next(iter(arena.usage_logs.values()))
		self.assertEqual(usage_entry["template_id"], "note-summary")
		self.assertEqual(usage_entry["template_version"], 2)
		self._validate_contract_if_available(200, response, request_payload)

	def test_cc_150_b_unpublished_draft_never_mixes_into_real_request(self):
		# Separate arena 1: a newer unpublished draft coexists with an earlier published version.
		with CC150Arena("draft-coexisting.cc-150.localhost") as coexisting_arena:
			coexisting_arena.store_template(
				"note-summary",
				1,
				"Use only the approved published prompt.",
				status="published",
			)
			coexisting_arena.store_template(
				"note-summary",
				3,
				"UNPUBLISHED DRAFT PROMPT MUST NEVER RUN.",
				status="draft",
			)
			live_reply = model_endpoint.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="note-summary",
			)
			self.assertEqual(coexisting_arena.response_box.http_status_code, 200)
			self.assertEqual(live_reply["template_id"], "note-summary")
			self.assertEqual(live_reply["template_version"], 1)
			self.assertEqual(len(SamplePromptProvider.recorded_calls), 1)
			sent_messages = SamplePromptProvider.recorded_calls[0][2]
			self.assertEqual(sent_messages[0]["content"], "Use only the approved published prompt.")
			self.assertNotIn("UNPUBLISHED DRAFT", repr(sent_messages))

			# Explicitly asking for the unpublished draft version in the same arena is rejected.
			SamplePromptProvider.recorded_calls.clear()
			draft_reply = model_endpoint.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="note-summary",
				template_version=3,
			)
			self.assertEqual(coexisting_arena.response_box.http_status_code, 400)
			self.assertEqual(draft_reply, {"error": "template_not_published"})
			self.assertEqual(SamplePromptProvider.recorded_calls, [])
			self.assertEqual(len(coexisting_arena.usage_logs), 1)

		# Separate arena 2: a template exists only as an unpublished draft.
		with CC150Arena("draft-only.cc-150.localhost") as draft_only_arena:
			draft_only_arena.store_template(
				"draft-only-note",
				1,
				"UNPUBLISHED ONLY DRAFT.",
				status="draft",
			)
			denied_reply = model_endpoint.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="draft-only-note",
			)

		self.assertEqual(draft_only_arena.response_box.http_status_code, 400)
		self.assertEqual(denied_reply, {"error": "template_not_published"})
		self.assertEqual(SamplePromptProvider.recorded_calls, [])
		self.assertEqual(draft_only_arena.usage_logs, {})
		self._validate_contract_if_available(400, denied_reply)

	def test_running_version_stays_pinned_during_failover_even_if_store_changes(self):
		primary_target = _fixture_target("primary-cc150-api", priority=0, account_name="primary-account")
		backup_target = _fixture_target("backup-cc150-api", priority=1, account_name="backup-account")
		with CC150Arena("pinned.cc-150.localhost", primary_target, backup_target) as arena:
			arena.store_template("dispatch-note", 1, "First published prompt.", status="published")
			arena.store_template("dispatch-note", 2, "Pinned second published prompt.", status="published")

			def fail_primary_after_concurrent_publish(api_name: str, _model_name: str, _request):
				if api_name == "primary-cc150-api":
					arena.store_template(
						"dispatch-note",
						3,
						"Concurrent third published prompt.",
						status="published",
					)
					arena.store_template(
						"dispatch-note",
						4,
						"Concurrent fourth draft prompt.",
						status="draft",
					)
					raise adapters.GatewayError("rate_limit", may_be_billed=False)

			SamplePromptProvider.on_call = fail_primary_after_concurrent_publish
			reply = gateway_api.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-note",
			)

		self.assertEqual(reply["api"], "backup-cc150-api")
		self.assertEqual(reply["template_id"], "dispatch-note")
		self.assertEqual(reply["template_version"], 2)
		self.assertEqual(len(SamplePromptProvider.recorded_calls), 2)
		for _called_api, _called_model, attempt_messages in SamplePromptProvider.recorded_calls:
			self.assertEqual(attempt_messages[0]["content"], "Pinned second published prompt.")
		self.assertEqual(
			[row["template_version"] for row in arena.usage_logs.values()],
			[2, 2],
		)

	def test_plain_completion_without_template_keeps_original_response_keys(self):
		with CC150Arena("plain.cc-150.localhost"):
			reply = gateway_api.complete("cc-150-route", USER_MESSAGES, limit=64)
		self.assertEqual(set(reply), {"api", "model", "text", "tool_calls", "usage"})

	def test_cached_answer_carries_the_template_of_the_current_request(self):
		"""A cached answer (CC-152) never reports the template of an earlier request."""
		stored = {}

		class _MemorySlot:
			def __init__(self, route, request, provider_class=None):
				self.key = repr(request.messages)

			def read(self):
				answer = stored.get(self.key)
				return dict(answer) if answer is not None else None

			def write(self, answer):
				stored[self.key] = dict(answer)

		with CC150Arena("cache.cc-150.localhost") as arena:
			arena.store_template("first-note", 1, "Same approved prompt.", status="published")
			arena.store_template("second-note", 1, "Same approved prompt.", status="published")
			with patch.object(gateway.response_cache, "Slot", _MemorySlot):
				first = gateway_api.complete("cc-150-route", USER_MESSAGES, limit=64, template_id="first-note")
				second = gateway_api.complete("cc-150-route", USER_MESSAGES, limit=64, template_id="second-note")
				plain = gateway_api.complete(
					"cc-150-route",
					[{"role": "system", "content": "Same approved prompt."}, *USER_MESSAGES],
					limit=64,
				)

		self.assertEqual(len(SamplePromptProvider.recorded_calls), 1)
		self.assertEqual((first["template_id"], first["template_version"]), ("first-note", 1))
		self.assertEqual((second["template_id"], second["template_version"]), ("second-note", 1))
		self.assertEqual(second["text"], first["text"])
		self.assertEqual(set(plain), {"api", "model", "text", "tool_calls", "usage"})

	def test_malformed_template_inputs_and_missing_placeholders_are_rejected_early(self):
		with CC150Arena("validation.cc-150.localhost") as arena:
			arena.store_template(
				"greeting-note",
				2,
				"Prepare note for {department}.",
				status="published",
			)
			bad_cases = (
				{"template_id": "", "template_version": None, "template_variables": None},
				{"template_id": "bad id!", "template_version": None, "template_variables": None},
				{"template_id": None, "template_version": 2, "template_variables": None},
				{"template_id": None, "template_version": None, "template_variables": {"department": "ops"}},
				{"template_id": "greeting-note", "template_version": 0, "template_variables": None},
				{"template_id": "greeting-note", "template_version": True, "template_variables": None},
				{"template_id": "greeting-note", "template_version": 2, "template_variables": {}},
				{
					"template_id": "greeting-note",
					"template_version": 2,
					"template_variables": {"department": "ops", "extra": "ignored"},
				},
			)
			for case_kwargs in bad_cases:
				with self.subTest(**case_kwargs):
					reply = model_endpoint.complete(
						"cc-150-route",
						USER_MESSAGES,
						limit=64,
						**case_kwargs,
					)
					self.assertEqual(arena.response_box.http_status_code, 400)
					self.assertEqual(reply, {"error": "invalid_request"})
		self.assertEqual(SamplePromptProvider.recorded_calls, [])
		self.assertEqual(arena.usage_logs, {})

	def test_oop_service_injection_immutability_and_single_pass_variables(self):
		store = prompt_templates.InMemoryPromptTemplateStore()
		first_published = prompt_templates.PromptTemplate(
			template_id="field-summary",
			version=1,
			content="First prompt for {field}.",
			status="published",
		)
		second_published = prompt_templates.PromptTemplate(
			template_id="field-summary",
			version=2,
			content="Second prompt for {field} in {locale}.",
			status="published",
		)
		third_draft = prompt_templates.PromptTemplate(
			template_id="field-summary",
			version=3,
			content="Draft prompt for {field} in {locale}.",
			status="draft",
		)
		store.save(first_published)
		store.save(second_published)
		store.save(third_draft)

		# Published versions cannot be overwritten or reverted to draft.
		with self.assertRaises(ValueError):
			store.save(
				prompt_templates.PromptTemplate(
					template_id="field-summary",
					version=2,
					content="Tampered published prompt.",
					status="published",
				)
			)

		service = prompt_templates.PromptTemplateService(store)
		pinned = service.pin(
			"field-summary",
			variables={"field": "{locale}", "locale": "tr-TR"},
		)
		self.assertEqual(pinned.version, 2)
		# Single-pass substitution prevents second-order placeholder expansion.
		self.assertEqual(pinned.rendered_content, "Second prompt for {locale} in tr-TR.")

		with CC150Arena("injected.cc-150.localhost"):
			reply = gateway_api.complete(
				"cc-150-route",
				USER_MESSAGES,
				limit=64,
				template_id="field-summary",
				template_variables={"field": "delivery_note", "locale": "tr-TR"},
				template_service=service,
			)
		self.assertEqual(reply["template_version"], 2)
		self.assertEqual(
			SamplePromptProvider.recorded_calls[0][2][0]["content"],
			"Second prompt for delivery_note in tr-TR.",
		)

	def test_doctype_validation_guards_published_versions_and_duplicates(self):
		existing_rows: list[SimpleNamespace] = []
		with patch.object(
			frappe,
			"get_all",
			side_effect=lambda _dt, filters=None, **kw: [
				row
				for row in existing_rows
				if row.template_id == filters["template_id"]
				and row.version == filters["version"]
				and row.name != filters["name"][1]
			][:1],
		):
			doc = PLTAIPromptTemplate(
				{
					"name": "tpl-row-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "note-summary",
					"version": 2,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Approved second version.",
				}
			)
			doc.validate()
			existing_rows.append(SimpleNamespace(name="tpl-row-1", template_id="note-summary", version=2))

			duplicate = PLTAIPromptTemplate(
				{
					"name": "tpl-row-dup",
					"doctype": "PLT AI Prompt Template",
					"template_id": "note-summary",
					"version": 2,
					"status": "draft",
					"message_role": "system",
					"prompt_content": "Duplicate version row.",
				}
			)
			with self.assertRaises(frappe.ValidationError):
				duplicate.validate()

			mutated = PLTAIPromptTemplate(
				{
					"name": "tpl-row-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "note-summary",
					"version": 2,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Edited after publication.",
					"_before_save": SimpleNamespace(
						template_id="note-summary",
						version=2,
						status="published",
						message_role="system",
						prompt_content="Approved second version.",
					),
				}
			)
			with self.assertRaises(frappe.ValidationError):
				mutated.validate()


if __name__ == "__main__":
	unittest.main()
