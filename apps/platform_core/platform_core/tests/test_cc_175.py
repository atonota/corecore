# SPDX-License-Identifier: MIT
"""CC-175: apply institution contract-specific subscription limits within a date range.

Expected behaviour comes from task CC-175:

- CC-175-A ("valid double quota"): an institution with an active date-bounded contract exception
  uses double the standard plan quota, while another institution on the same general plan keeps
  the standard limit and the shared plan definition stays unchanged.
- CC-175-B ("expired exception"): once the contract exception's date range has ended, the
  institution falls back to the standard plan limit.

Each case opens its own isolated cc-175 sandbox with separate tenant sites, configuration, caches
and usage ledgers. Calls run through both product entry points:
`platform_core.model_gateway.gateway.complete` (with `api.plan_quota_status`) and
`platform_core.subscription.require_quota`.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]
APPS_ROOT = PACKAGE.parent
ISTANBUL = timezone(timedelta(hours=3))
APP_NAME = "cc175_suite"
PLAN_NAME = "team"
RECORD_DOCTYPE = "CC175 Project Note"
MESSAGES = [{"role": "user", "content": "Check the monthly project note."}]


class StandInPermissionError(Exception):
	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class StandInDoesNotExistError(Exception):
	http_status_code = 404


class StandInRedisError(Exception):
	pass


class StandInLockError(StandInRedisError):
	pass


def _make_module(module_name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _ensure_imports():
	if str(APPS_ROOT) not in sys.path:
		sys.path.insert(0, str(APPS_ROOT))
	real_frappe = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
	if real_frappe:
		return (
			importlib.import_module("platform_core.subscription"),
			importlib.import_module("platform_core.model_gateway.api"),
			importlib.import_module("platform_core.model_gateway.gateway"),
			importlib.import_module("platform_core.model_gateway.ledger"),
			importlib.import_module("platform_core.model_gateway.plan_quota"),
			importlib.import_module("platform_core.model_gateway.policy"),
			importlib.import_module("platform_core.model_gateway.providers"),
		)

	def whitelist_decorator(**_options):
		return lambda endpoint_fn: endpoint_fn

	def raise_thrown(message="", exc=StandInValidationError, **_options):
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise StandInValidationError(message)

	frappe_module = _make_module(
		"frappe",
		conf={},
		local=SimpleNamespace(site="", response_headers={}, flags=SimpleNamespace()),
		flags=SimpleNamespace(in_migrate=False, in_install=False, in_patch=False),
		session=SimpleNamespace(user="Guest", sid="Guest", data={}),
		cache=SimpleNamespace(),
		db=SimpleNamespace(transaction_writes=0, commit=lambda: None, rollback=lambda **_kw: None),
		qb=SimpleNamespace(),
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=StandInDoesNotExistError,
		whitelist=whitelist_decorator,
		_=lambda text, context=None: text,
		throw=raise_thrown,
		only_for=lambda _roles: None,
		has_permission=lambda *_args, **_kwargs: True,
		get_installed_apps=lambda **_kwargs: [APP_NAME],
	)
	frappe_utils = _make_module(
		"frappe.utils",
		cint=int,
		now=lambda: "2026-12-25 12:00:00",
		add_to_date=lambda moment, **_delta: moment,
		now_datetime=lambda: datetime(2026, 12, 25, 12, 0, 0),
		get_system_timezone=lambda: "Europe/Istanbul",
	)
	frappe_password = _make_module(
		"frappe.utils.password",
		get_decrypted_password=lambda *_args, **_kwargs: "",
		remove_encrypted_password=lambda *_args, **_kwargs: None,
	)
	frappe_document = _make_module("frappe.model.document", Document=object)
	frappe_model = _make_module("frappe.model", document=frappe_document, get_permitted_fields=lambda *_a: [])
	frappe_module.utils = frappe_utils
	frappe_module.model = frappe_model

	class FakeCast:
		def __init__(self, *_args):
			pass

		def as_(self, alias: str) -> str:
			return alias

	pypika_module = _make_module("pypika")
	pypika_functions = _make_module("pypika.functions", Cast=FakeCast)
	pypika_module.functions = pypika_functions

	redis_exceptions = _make_module(
		"redis.exceptions",
		RedisError=StandInRedisError,
		LockError=StandInLockError,
	)
	redis_module = _make_module("redis", exceptions=redis_exceptions)
	requests_adapters = _make_module("requests.adapters", HTTPAdapter=object)
	requests_module = _make_module(
		"requests",
		post=Mock(),
		RequestException=OSError,
		Session=object,
		adapters=requests_adapters,
	)
	urllib3_connection = _make_module("urllib3.connection", HTTPConnection=object, HTTPSConnection=object)
	urllib3_pool = _make_module(
		"urllib3.connectionpool", HTTPConnectionPool=object, HTTPSConnectionPool=object
	)
	urllib3_exceptions = _make_module(
		"urllib3.exceptions",
		ConnectTimeoutError=OSError,
		HTTPError=OSError,
		MaxRetryError=OSError,
		NewConnectionError=OSError,
		ReadTimeoutError=OSError,
	)
	urllib3_module = _make_module(
		"urllib3",
		connection=urllib3_connection,
		connectionpool=urllib3_pool,
		exceptions=urllib3_exceptions,
	)
	pypdf_module = _make_module("pypdf", PdfReader=object)

	stand_ins = {
		"frappe": frappe_module,
		"frappe.model": frappe_model,
		"frappe.model.document": frappe_document,
		"frappe.utils": frappe_utils,
		"frappe.utils.password": frappe_password,
		# CC-170: the payment notice endpoint is rate limited.
		"frappe.rate_limiter": _make_module(
			"frappe.rate_limiter", rate_limit=lambda **options: lambda function: function
		),
		"pypdf": pypdf_module,
		"pypika": pypika_module,
		"pypika.functions": pypika_functions,
		"redis": redis_module,
		"redis.exceptions": redis_exceptions,
		"requests": requests_module,
		"requests.adapters": requests_adapters,
		"urllib3": urllib3_module,
		"urllib3.connection": urllib3_connection,
		"urllib3.connectionpool": urllib3_pool,
		"urllib3.exceptions": urllib3_exceptions,
	}
	missing_stand_ins = {
		mod_name: mod_value for mod_name, mod_value in stand_ins.items() if mod_name not in sys.modules
	}
	with patch.dict(sys.modules, missing_stand_ins):
		return (
			importlib.import_module("platform_core.subscription"),
			importlib.import_module("platform_core.model_gateway.api"),
			importlib.import_module("platform_core.model_gateway.gateway"),
			importlib.import_module("platform_core.model_gateway.ledger"),
			importlib.import_module("platform_core.model_gateway.plan_quota"),
			importlib.import_module("platform_core.model_gateway.policy"),
			importlib.import_module("platform_core.model_gateway.providers"),
		)


subscription, gateway_api, gateway, ledger, plan_quota, policy, providers = _ensure_imports()


class FixedClock:
	"""Deterministic clock injected into ContractLimitService through its constructor."""

	def __init__(self, instant: datetime) -> None:
		self.instant = instant
		self.calls = 0

	def now(self) -> datetime:
		self.calls += 1
		return self.instant


class LocalSampleModelProvider(providers.ModelProvider):
	"""In-memory model provider stand-in that records dispatched completions without network I/O."""

	capabilities = frozenset({"text"})
	dispatched: ClassVar[list[tuple[str, str]]] = []

	def send(self, model, request, **options):
		type(self).dispatched.append((self.endpoint.api, model))
		return {"text": "Checked note.", "input_tokens": 12, "output_tokens": 8}

	def to_result(self, model, raw):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw["text"],
			tool_calls=(),
			input_tokens=raw["input_tokens"],
			output_tokens=raw["output_tokens"],
		)


class _LeaseLock:
	def acquire(self, blocking_timeout: float = 0.4) -> bool:
		return True

	def release(self) -> None:
		return None


class SiteCounterRows:
	"""Quota counter rows of one site database. The cases run one request at a time (CC-P179)."""

	def __init__(self) -> None:
		self.totals: dict[str, int] = {}

	def lock(self, name: str, _key: str) -> int:
		return self.totals.setdefault(name, 0)

	def write(self, name: str, used: int) -> None:
		self.totals[name] = used

	def read(self, name: str) -> int | None:
		return self.totals.get(name)

	def on_commit(self, callback) -> None:
		callback()

	def on_rollback(self, _callback) -> None:
		return None


class TenantSiteArena:
	"""Isolated company site state inside one cc-175 sandbox."""

	def __init__(
		self,
		*,
		site: str,
		organization: str,
		secret_key: str,
		shared_subscriptions: dict,
		user: str,
		plan: str = PLAN_NAME,
		subscribed_enabled: int = 1,
		record_permitted: bool = True,
	) -> None:
		self.site = site
		self.organization = organization
		self.secret_key = secret_key
		self.user = user
		self.plan = plan
		self.subscribed_enabled = subscribed_enabled
		self.record_permitted = record_permitted
		self.conf = {
			"press_subscription_url": "https://press.cc175.example.test",
			f"sk_{APP_NAME}": secret_key,
			"platform_ai_quota_app": APP_NAME,
			"keycloak_organization_id": organization,
			"platform_subscriptions": shared_subscriptions,
		}
		self.cache_entries: dict[str, tuple[object, float]] = {}
		self.counter_rows = SiteCounterRows()
		self.usage_rows: list[SimpleNamespace] = []
		self.provider_calls = 0


class CC175Sandbox:
	"""Isolated cc-175 test space. Separate instances share no configuration, cache or ledger."""

	def __init__(
		self,
		*,
		instant: datetime,
		standard_messages: int = 2,
		standard_tokens: int = 200,
		standard_exports: int = 2,
		contract_exceptions: list[dict] | None = None,
	) -> None:
		self.clock = FixedClock(instant)
		self.general_plan = {
			"features": ["project_notes"],
			"ai_quota": {
				"monthly_messages": standard_messages,
				"monthly_tokens": standard_tokens,
			},
			"limits": {
				"monthly_exports": standard_exports,
			},
		}
		self.shared_subscriptions = {
			APP_NAME: {
				"enabled": True,
				"permission_doctype": RECORD_DOCTYPE,
				"plans": {
					PLAN_NAME: self.general_plan,
				},
				"contract_exceptions": list(contract_exceptions or ()),
			}
		}
		self.baseline_plan_snapshot = copy.deepcopy(self.general_plan)
		self.sites: dict[str, TenantSiteArena] = {}

	def add_site(
		self,
		site: str,
		*,
		organization: str,
		user: str,
		plan: str = PLAN_NAME,
		subscribed_enabled: int = 1,
		record_permitted: bool = True,
	) -> TenantSiteArena:
		arena = TenantSiteArena(
			site=site,
			organization=organization,
			secret_key=f"secret-{site}",
			shared_subscriptions=self.shared_subscriptions,
			user=user,
			plan=plan,
			subscribed_enabled=subscribed_enabled,
			record_permitted=record_permitted,
		)
		self.sites[site] = arena
		return arena

	def _target(self, site: str):
		return gateway.Target(
			SimpleNamespace(
				name=f"api-{site}",
				account=f"account-{site}",
				allowed_models="[]",
				enabled=1,
				health_status="healthy",
				priority=0,
				weight=1,
				modified="v1",
				base_url="https://model.cc175.invalid",
				auth_type="none",
				requests_per_minute=0,
				tokens_per_minute=0,
			),
			SimpleNamespace(
				name=f"account-{site}",
				enabled=1,
				has_monthly_budget=0,
				monthly_budget="0",
				currency="USD",
			),
			SimpleNamespace(name="fixture-provider", enabled=1, adapter="fixture", default_url=""),
			SimpleNamespace(
				name="fixture-model",
				provider="fixture-provider",
				model_id="fixture-model-v1",
				enabled=1,
				context_size=16,
				prices_known=0,
				cost_currency="USD",
				capabilities='["text"]',
				output_tokens_per_second=200,
			),
		)

	@contextmanager
	def activate(self, site: str, *, session_user: str | None = None):
		arena = self.sites[site]
		active_user = arena.user if session_user is None else session_user
		now_epoch = self.clock.instant.timestamp()
		local_now = self.clock.instant.astimezone(ISTANBUL).replace(tzinfo=None)
		target = self._target(site)

		def cache_get_value(key: str, **_options):
			stored, expires_at = arena.cache_entries.get(key, (None, 0.0))
			return stored if now_epoch < expires_at else None

		def cache_set_value(key: str, payload: object, expires_in_sec: int | None = None):
			ttl = float(expires_in_sec if expires_in_sec is not None else 86400)
			arena.cache_entries[key] = (payload, now_epoch + ttl)

		def cache_delete_value(key: str):
			arena.cache_entries.pop(key, None)

		cache_double = SimpleNamespace(
			get_value=cache_get_value,
			set_value=cache_set_value,
			delete_value=cache_delete_value,
			make_key=lambda raw_key: f"{arena.site}:{raw_key}",
			lock=lambda *_args, **_kwargs: _LeaseLock(),
			get=lambda _key: None,
			set=lambda *_args, **_kwargs: None,
		)

		def press_post(_url: str, json: dict | None = None, **_options):
			secret = (json or {}).get("secret_key")
			if secret != arena.secret_key:
				return SimpleNamespace(status_code=401, json=lambda: {})
			return SimpleNamespace(
				status_code=200,
				json=lambda: {
					"message": {
						"site": arena.site,
						"document_name": APP_NAME,
						"plan": arena.plan,
						"enabled": arena.subscribed_enabled,
					}
				},
			)

		def raise_thrown(message="", exc=StandInValidationError, **_options):
			if isinstance(exc, type) and issubclass(exc, BaseException):
				raise exc(message)
			raise StandInValidationError(message)

		frappe_double = SimpleNamespace(
			conf=arena.conf,
			local=SimpleNamespace(site=arena.site, response_headers={}, request=None),
			flags=SimpleNamespace(in_migrate=False, in_install=False, in_patch=False),
			session=SimpleNamespace(user=active_user),
			cache=cache_double,
			db=SimpleNamespace(
				transaction_writes=0,
				commit=lambda: None,
				rollback=lambda **_kwargs: None,
				# The site has no billing country. Any other default is unexpected and raises KeyError.
				get_default={"billing_country": None}.__getitem__,
			),
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			DoesNotExistError=StandInDoesNotExistError,
			has_permission=Mock(return_value=arena.record_permitted),
			get_installed_apps=Mock(return_value=[APP_NAME]),
			throw=raise_thrown,
			_=lambda text, context=None: text,
			utils=SimpleNamespace(
				get_system_timezone=lambda: "Europe/Istanbul",
				now_datetime=lambda: local_now,
			),
		)

		def fake_lock_row(doctype: str, row_name: str, _fields):
			if doctype == "PLT AI Account":
				return target.account
			if doctype == "PLT AI API":
				return target.api
			if doctype == "User":
				return SimpleNamespace(enabled=1 if active_user not in ("", "Guest") else 0)
			raise AssertionError(f"Unexpected lock_row doctype: {doctype} ({row_name})")

		def fake_usage(filters, **_options):
			start_cutoff = filters["attempted_at"][1]
			allowed_results = set(filters["result"][1])
			return iter(
				entry
				for entry in arena.usage_rows
				if entry.attempted_at >= start_cutoff and entry.result in allowed_results
			)

		def fake_begin(_route, _api, _account, _provider, _model, *, cost, tokens, **_extra):
			log_id = f"{arena.site}-log-{len(arena.usage_rows) + 1}"
			arena.usage_rows.append(
				SimpleNamespace(
					name=log_id,
					attempted_at=local_now,
					result="pending",
					usage_known=0,
					input_tokens=0,
					output_tokens=0,
					reserved_tokens=tokens,
					cost=cost,
				)
			)
			return log_id

		def fake_finish(log_id, _model, outcome, _elapsed_ms, token_usage, **_extra):
			for entry in arena.usage_rows:
				if entry.name == log_id:
					entry.result = outcome
					if token_usage and token_usage.get("input") is not None:
						entry.usage_known = 1
						entry.input_tokens = token_usage["input"]
						entry.output_tokens = token_usage["output"]
					return

		def fake_is_pending(log_id: str) -> bool:
			return any(entry.name == log_id and entry.result == "pending" for entry in arena.usage_rows)

		def build_injected_service():
			return subscription.ContractLimitService(
				runtime=subscription.FrappeSubscriptionRuntime(),
				exception_source=subscription.FrappeContractExceptionSource(),
				clock=self.clock,
				usage_store=subscription.FrappeQuotaUsageStore(
					subscription.quota_counter.DurableCounter(arena.counter_rows, cache_double)
				),
			)

		with ExitStack() as stack:
			stack.enter_context(patch.object(subscription, "frappe", frappe_double))
			stack.enter_context(patch.object(subscription, "time", lambda: now_epoch))
			stack.enter_context(
				patch.object(
					subscription,
					"requests",
					SimpleNamespace(post=press_post, RequestException=OSError),
				)
			)
			if hasattr(subscription, "contract_limit_service"):
				stack.enter_context(
					patch.object(subscription, "contract_limit_service", side_effect=build_injected_service)
				)
			stack.enter_context(patch.object(plan_quota, "frappe", frappe_double))
			stack.enter_context(patch.object(plan_quota, "now_datetime", lambda: local_now))
			stack.enter_context(patch.object(plan_quota.policy, "require_user"))
			stack.enter_context(patch.object(gateway, "frappe", frappe_double))
			if hasattr(gateway, "residency"):
				stack.enter_context(patch.object(gateway.residency, "frappe", frappe_double))
				# The site's own file names no data region. The test never reads a file of the host.
				stack.enter_context(
					patch.object(gateway.residency.data_region, "own_site_config", return_value={})
				)
			stack.enter_context(patch.object(gateway.policy, "require_user"))
			stack.enter_context(patch.object(gateway, "require_enabled"))
			stack.enter_context(patch.object(gateway, "route_targets", return_value=(None, [target])))
			stack.enter_context(patch.object(gateway.conversation, "session_id", return_value=None))
			stack.enter_context(patch.object(gateway, "_target", return_value=target))
			stack.enter_context(
				patch.object(gateway.policy, "outbound", side_effect=lambda _b, _o, _r, req: req)
			)
			stack.enter_context(
				patch.object(
					gateway.Target,
					"endpoint",
					lambda current: SimpleNamespace(api=current.api.name),
				)
			)
			stack.enter_context(patch.object(gateway, "lock_row", side_effect=fake_lock_row))
			stack.enter_context(patch.object(ledger, "_usage", side_effect=fake_usage))
			stack.enter_context(patch.object(ledger, "remaining", return_value=None))
			stack.enter_context(patch.object(ledger, "api_quota", return_value=True))
			stack.enter_context(patch.object(ledger, "site_quota", return_value=True))
			stack.enter_context(patch.object(ledger, "begin", side_effect=fake_begin))
			stack.enter_context(patch.object(ledger, "finish", side_effect=fake_finish))
			stack.enter_context(patch.object(ledger, "is_pending", side_effect=fake_is_pending))
			yield arena

	def complete_on_site(self, site: str) -> dict:
		with self.activate(site):
			return gateway.complete(
				"cc175-route",
				MESSAGES,
				limit=16,
				provider_class=LocalSampleModelProvider,
			)

	def quota_status_on_site(self, site: str) -> dict:
		with self.activate(site):
			return gateway_api.plan_quota_status()

	def export_note_on_site(self, site: str, *, session_user: str | None = None) -> str:
		@subscription.require_quota(APP_NAME, "monthly_exports")
		def export_project_note() -> str:
			return f"exported:{site}"

		with self.activate(site, session_user=session_user):
			return export_project_note()


class TestCC175AValidDoubleQuota(unittest.TestCase):
	"""CC-175-A: valid date-ranged double quota applies only to the contract-holding institution."""

	CONTRACT_SITE = "cc175-a-contract.example.test"
	STANDARD_SITE = "cc175-a-standard.example.test"

	def setUp(self):
		LocalSampleModelProvider.dispatched = []
		self.sandbox = CC175Sandbox(
			instant=datetime(2026, 12, 25, 12, 0, 0, tzinfo=ISTANBUL),
			standard_messages=2,
			standard_tokens=200,
			standard_exports=2,
			contract_exceptions=[
				{
					"site": self.CONTRACT_SITE,
					"organization": "cc175-org-contract",
					"plan": PLAN_NAME,
					"starts_at": "2026-12-01",
					"ends_at": "2026-12-31",
					"multiplier": 2,
				}
			],
		)
		self.sandbox.add_site(
			self.CONTRACT_SITE,
			organization="cc175-org-contract",
			user="member@cc175-a-contract.example.test",
		)
		self.sandbox.add_site(
			self.STANDARD_SITE,
			organization="cc175-org-standard",
			user="member@cc175-a-standard.example.test",
		)

	def test_cc_175_a_gateway_allows_double_quota_only_for_contract_holder(self):
		contract_status = self.sandbox.quota_status_on_site(self.CONTRACT_SITE)
		standard_status = self.sandbox.quota_status_on_site(self.STANDARD_SITE)
		self.assertEqual((contract_status["monthly_messages"], contract_status["monthly_tokens"]), (4, 400))
		self.assertEqual((standard_status["monthly_messages"], standard_status["monthly_tokens"]), (2, 200))

		for call_number in range(4):
			completion = self.sandbox.complete_on_site(self.CONTRACT_SITE)
			self.assertEqual(completion["text"], "Checked note.", f"call {call_number + 1}")

		with self.assertRaises(policy.Denied) as contract_exhausted:
			self.sandbox.complete_on_site(self.CONTRACT_SITE)
		self.assertEqual(
			(contract_exhausted.exception.status, contract_exhausted.exception.code),
			(429, "quota_exceeded"),
		)

		for call_number in range(2):
			completion = self.sandbox.complete_on_site(self.STANDARD_SITE)
			self.assertEqual(completion["text"], "Checked note.", f"call {call_number + 1}")

		with self.assertRaises(policy.Denied) as standard_exhausted:
			self.sandbox.complete_on_site(self.STANDARD_SITE)
		self.assertEqual(
			(standard_exhausted.exception.status, standard_exhausted.exception.code),
			(429, "quota_exceeded"),
		)

		contract_calls = [
			api_id for api_id, _model in LocalSampleModelProvider.dispatched if self.CONTRACT_SITE in api_id
		]
		standard_calls = [
			api_id for api_id, _model in LocalSampleModelProvider.dispatched if self.STANDARD_SITE in api_id
		]
		self.assertEqual(len(contract_calls), 4)
		self.assertEqual(len(standard_calls), 2)
		# The shared general plan configuration is never mutated.
		self.assertEqual(self.sandbox.general_plan, self.sandbox.baseline_plan_snapshot)
		self.assertGreater(self.sandbox.clock.calls, 0)

	def test_cc_175_a_subscription_action_gate_allows_double_limit_only_for_contract_holder(self):
		for _step in range(4):
			self.assertEqual(
				self.sandbox.export_note_on_site(self.CONTRACT_SITE),
				f"exported:{self.CONTRACT_SITE}",
			)
		with self.assertRaises(subscription.QuotaExceededError) as contract_denied:
			self.sandbox.export_note_on_site(self.CONTRACT_SITE)
		self.assertEqual(contract_denied.exception.http_status_code, 429)

		for _step in range(2):
			self.assertEqual(
				self.sandbox.export_note_on_site(self.STANDARD_SITE),
				f"exported:{self.STANDARD_SITE}",
			)
		with self.assertRaises(subscription.QuotaExceededError) as standard_denied:
			self.sandbox.export_note_on_site(self.STANDARD_SITE)
		self.assertEqual(standard_denied.exception.http_status_code, 429)
		self.assertEqual(self.sandbox.general_plan, self.sandbox.baseline_plan_snapshot)


class TestCC175BExpiredException(unittest.TestCase):
	"""CC-175-B: an expired contract exception restores the standard plan limit in an isolated arena."""

	EXPIRED_SITE = "cc175-b-expired.example.test"

	def setUp(self):
		LocalSampleModelProvider.dispatched = []
		self.sandbox = CC175Sandbox(
			instant=datetime(2026, 12, 25, 12, 0, 0, tzinfo=ISTANBUL),
			standard_messages=2,
			standard_tokens=200,
			standard_exports=2,
			contract_exceptions=[
				{
					"site": self.EXPIRED_SITE,
					"organization": "cc175-org-expired",
					"plan": PLAN_NAME,
					"starts_at": "2026-11-01",
					"ends_at": "2026-11-30",
					"multiplier": 2,
				}
			],
		)
		self.sandbox.add_site(
			self.EXPIRED_SITE,
			organization="cc175-org-expired",
			user="member@cc175-b-expired.example.test",
		)

	def test_cc_175_b_expired_exception_restores_standard_gateway_quota(self):
		report = self.sandbox.quota_status_on_site(self.EXPIRED_SITE)
		self.assertEqual((report["monthly_messages"], report["monthly_tokens"]), (2, 200))

		for _step in range(2):
			completion = self.sandbox.complete_on_site(self.EXPIRED_SITE)
			self.assertEqual(completion["text"], "Checked note.")

		with self.assertRaises(policy.Denied) as exhausted:
			self.sandbox.complete_on_site(self.EXPIRED_SITE)
		self.assertEqual((exhausted.exception.status, exhausted.exception.code), (429, "quota_exceeded"))
		self.assertEqual(len(LocalSampleModelProvider.dispatched), 2)
		after_report = self.sandbox.quota_status_on_site(self.EXPIRED_SITE)
		self.assertEqual((after_report["used_messages"], after_report["remaining_messages"]), (2, 0))
		self.assertTrue(after_report["exceeded"])

	def test_cc_175_b_expired_exception_restores_standard_subscription_limit(self):
		for _step in range(2):
			self.assertEqual(
				self.sandbox.export_note_on_site(self.EXPIRED_SITE),
				f"exported:{self.EXPIRED_SITE}",
			)
		with self.assertRaises(subscription.QuotaExceededError) as exhausted:
			self.sandbox.export_note_on_site(self.EXPIRED_SITE)
		self.assertEqual(exhausted.exception.http_status_code, 429)


class TestCC175ContractLimitServiceRules(unittest.TestCase):
	"""Constructor injection, date-range boundaries and server-side permission checks."""

	def test_service_receives_dependencies_through_constructor_and_rejects_missing_services(self):
		def deny_access(message: str) -> None:
			raise StandInPermissionError(message)

		clock = FixedClock(datetime(2026, 12, 15, 9, 0, 0, tzinfo=ISTANBUL))
		runtime = SimpleNamespace(
			active_site=lambda: "cc175-oop.example.test",
			active_organization=lambda: "cc175-oop-org",
			site_timezone=lambda: "Europe/Istanbul",
			current_user=lambda: "operator@cc175-oop.example.test",
			has_record_permission=lambda doctype, *, permission_type="read", record=None: True,
			app_settings=lambda app: {
				"permission_doctype": RECORD_DOCTYPE,
				"plans": {
					PLAN_NAME: {
						"limits": {"monthly_exports": 3},
						"ai_quota": {"monthly_messages": 5, "monthly_tokens": 500},
					}
				},
			},
			plan_snapshot=lambda app: {
				"plan": PLAN_NAME,
				"state": {
					"installed": True,
					"subscribed": True,
					"enabled": True,
					"suspended": False,
					"read_only": False,
				},
			},
			deny_permission=deny_access,
		)
		date_range = subscription.ContractDateRange.parse("2026-12-01", "2026-12-31")
		contract_exception = subscription.ContractLimitException(
			app=APP_NAME,
			date_range=date_range,
			site="cc175-oop.example.test",
			organization="cc175-oop-org",
			plan=PLAN_NAME,
			limits={"monthly_exports": 6},
			quotas={"ai_quota": {"monthly_messages": 10, "monthly_tokens": 1000}},
		)
		exception_source = SimpleNamespace(list_exceptions=lambda app: (contract_exception,))
		usage_store = subscription.InMemoryQuotaUsageStore()
		service = subscription.ContractLimitService(
			runtime=runtime,
			exception_source=exception_source,
			clock=clock,
			usage_store=usage_store,
		)

		self.assertEqual(service.effective_limits(APP_NAME), {"monthly_exports": 6})
		self.assertEqual(
			service.effective_quota(APP_NAME, "ai_quota"),
			{"monthly_messages": 10, "monthly_tokens": 1000},
		)
		self.assertEqual(clock.calls, 2)

		for bad_kwargs in (
			{
				"runtime": None,
				"exception_source": exception_source,
				"clock": clock,
				"usage_store": usage_store,
			},
			{
				"runtime": runtime,
				"exception_source": None,
				"clock": clock,
				"usage_store": usage_store,
			},
			{
				"runtime": runtime,
				"exception_source": exception_source,
				"clock": None,
				"usage_store": usage_store,
			},
			{
				"runtime": runtime,
				"exception_source": exception_source,
				"clock": clock,
				"usage_store": None,
			},
		):
			with self.subTest(bad_kwargs=bad_kwargs), self.assertRaises(TypeError):
				subscription.ContractLimitService(**bad_kwargs)

	def test_date_range_checks_start_end_and_rejects_malformed_windows(self):
		window = subscription.ContractDateRange.parse("2026-12-10", "2026-12-20")
		self.assertFalse(window.contains(datetime(2026, 12, 9, 23, 59, 59, tzinfo=ISTANBUL)))
		self.assertTrue(window.contains(datetime(2026, 12, 10, 0, 0, 0, tzinfo=ISTANBUL)))
		self.assertTrue(window.contains(datetime(2026, 12, 20, 23, 59, 59, tzinfo=ISTANBUL)))
		self.assertFalse(window.contains(datetime(2026, 12, 21, 0, 0, 0, tzinfo=ISTANBUL)))

		for invalid_start, invalid_end in (
			("2026-12-20", "2026-12-10"),
			("2026-12-10", None),
			(None, "2026-12-20"),
			("2026-12-10", "2026-12-20T10:00:00+03:00"),
			("", "2026-12-20"),
		):
			with self.subTest(start=invalid_start, end=invalid_end), self.assertRaises(ValueError):
				subscription.ContractDateRange.parse(invalid_start, invalid_end)

	def test_server_checks_company_user_and_record_permissions_before_consuming_quota(self):
		protected_site = "cc175-auth.example.test"
		sandbox = CC175Sandbox(
			instant=datetime(2026, 12, 25, 12, 0, 0, tzinfo=ISTANBUL),
			standard_exports=2,
			contract_exceptions=[
				{
					"site": protected_site,
					"organization": "cc175-org-auth",
					"starts_at": "2026-12-01",
					"ends_at": "2026-12-31",
					"multiplier": 2,
				}
			],
		)
		arena = sandbox.add_site(
			protected_site,
			organization="cc175-org-auth",
			user="member@cc175-auth.example.test",
		)

		with self.assertRaises(StandInPermissionError):
			sandbox.export_note_on_site(protected_site, session_user="Guest")

		arena.record_permitted = False
		with self.assertRaises(StandInPermissionError):
			sandbox.export_note_on_site(protected_site)

		arena.record_permitted = True
		arena.subscribed_enabled = 0
		with self.assertRaises(StandInPermissionError):
			sandbox.export_note_on_site(protected_site)


if __name__ == "__main__":
	unittest.main()
