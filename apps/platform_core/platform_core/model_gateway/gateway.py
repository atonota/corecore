"""Resolve tenant routes and dispatch bounded provider attempts."""

import json
import secrets
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from time import monotonic, time
from types import SimpleNamespace
from uuid import UUID

import frappe
from redis.exceptions import LockError, RedisError

from platform_core import conversation
from platform_core.model_gateway import (
	adapters,
	credentials,
	ledger,
	plan_quota,
	policy,
	prompt_templates,
	providers,
	residency,
	response_cache,
	routing,
	spending_limit,
)
from platform_core.model_gateway.policy import Denied
from platform_core.model_gateway.switch import require_enabled

COOLDOWN = 60
FAILURE_THRESHOLD = 3
SERVICE_FAILURES = {"upstream", "timeout", "connect_failed"}
MAX_ROUTE_SECONDS = 60
FINALIZATION_SECONDS = 0.5
LOCK_SECONDS = 10
STALE_ATTEMPT_SECONDS = 135
RESPONSE_OVERHEAD_SECONDS = 8
CONNECT_SECONDS = 5
MAX_TARGETS = 12


@dataclass(frozen=True)
class ChunkTag:
	"""Ties an attempt to one chunk of a large file job (G-156)."""

	job: str
	index: int


@dataclass(frozen=True)
class Target:
	api: object
	account: object
	provider: object
	model: object

	@property
	def active(self):
		return self.api.enabled and self.account.enabled and self.provider.enabled and self.model.enabled

	@property
	def base_url(self):
		return self.api.base_url or self.provider.default_url

	@property
	def oauth_url(self):
		return self.api.oauth_token_url if self.api.auth_type == "oauth_client_credentials" else ""

	def endpoint(self):
		kind, addresses, oauth_addresses = policy.connection_policy(self.base_url, self.oauth_url)
		return adapters.Endpoint(
			self.api.name,
			self.provider.adapter,
			self.base_url,
			self.api.auth_type,
			credentials.for_connection(self.api),
			self.oauth_url,
			self.api.oauth_client_id or "",
			kind=kind,
			addresses=addresses,
			oauth_addresses=oauth_addresses,
			organization=getattr(self.account, "organization_id", None) or "",
			project=getattr(self.account, "project_id", None) or "",
		)


def _json(value):
	return json.loads(value) if isinstance(value, str) else value or []


def _valid_name(name):
	return isinstance(name, str) and 0 < len(name) <= 140


def _document(doctype, name):
	if not _valid_name(name):
		raise Denied(400, "invalid_request")
	try:
		return frappe.get_doc(doctype, name)
	except frappe.DoesNotExistError:
		raise frappe.PermissionError from None


def _target(api_id, model_id):
	api = _document("PLT AI API", api_id)
	model = _document("PLT AI Model", model_id)
	account = _document("PLT AI Account", api.account)
	provider = _document("PLT AI Provider", account.provider)
	return _checked_target(api, account, provider, model)


def _checked_target(api, account, provider, model):
	models = _json(api.allowed_models)
	if model.provider != provider.name or (models and model.model_id not in models):
		raise Denied(400, "invalid_target")
	return Target(api, account, provider, model)


def _record_key(name):
	# The database can return the canonical spelling of a UUID link.
	try:
		return str(UUID(str(name)))
	except ValueError:
		return name


def _selection_rows(doctype, names, fields):
	names = list(dict.fromkeys(name for name in names if _valid_name(name)))
	if not names:
		return {}
	return {
		_record_key(row.name): row
		for row in frappe.get_all(
			doctype, filters={"name": ["in", names]}, fields=["name", *fields], limit=len(names)
		)
	}


def _selection_row(rows, name):
	if not _valid_name(name):
		raise Denied(400, "invalid_request")
	row = rows.get(_record_key(name))
	if row is None:
		raise frappe.PermissionError
	return row


def _route_targets(items):
	# The route is authorized before this internal read. Selection needs no credentials.
	apis = _selection_rows(
		"PLT AI API",
		(item.api for item in items),
		("account", "allowed_models", "enabled", "health_status", "priority", "weight"),
	)
	models = _selection_rows(
		"PLT AI Model",
		(item.model for item in items),
		(
			"provider",
			"model_id",
			"enabled",
			"context_size",
			"prices_known",
			"input_price",
			"output_price",
			"cost_currency",
			"capabilities",
			"speech_locales",
		),
	)
	accounts = _selection_rows(
		"PLT AI Account",
		(api.account for api in apis.values()),
		("provider", "enabled", "has_monthly_budget", "currency"),
	)
	providers = _selection_rows(
		"PLT AI Provider", (account.provider for account in accounts.values()), ("enabled",)
	)
	targets = []
	for item in items:
		api = _selection_row(apis, item.api)
		model = _selection_row(models, item.model)
		account = _selection_row(accounts, api.account)
		provider = _selection_row(providers, account.provider)
		targets.append(_checked_target(api, account, provider, model))
	return targets


def _cache_key(api):
	return frappe.cache.make_key("model_gateway:cooldown:" + api)


def _retry_after(targets):
	"""Return the seconds until the first waiting target may be tried again.

	A target waits for the provider's cooldown (CC-147) and for its stopped model
	circuit (CC-151). With both, the later end counts. None means a target may be
	tried right now, so no wait time is known.
	"""
	now = time()
	waits = []
	for target in targets:
		if not target.active:
			continue
		cooldown = float(frappe.cache.get(_cache_key(target.api.name)) or 0)
		circuit = ModelCircuit(frappe.cache, routing.Candidate(target.api.name, target.model.name))
		stopped = circuit.stopped_until()
		deadline = max(cooldown, stopped)
		if deadline <= now:
			return None
		waits.append(deadline - now)
	return max(1, ceil(min(waits))) if waits else None


def _unavailable(targets):
	# A temporary outage tells the user when to try again (CC-147).
	return Denied(503, "provider_unavailable", retry_after=_retry_after(targets))


def speech_locales(model):
	"""Return the speech locales a model supports, such as de-CH (CC-P321)."""
	return frozenset(_json(getattr(model, "speech_locales", None)))


def _serves(model, needed, locale):
	return needed <= frozenset(_json(model.capabilities)) and (
		locale is None or locale in speech_locales(model)
	)


def _choose(targets, route, request):
	available, choices = {}, []
	for target in targets:
		if not target.active or (route and target.api.health_status == "auth_failed"):
			continue
		cost = ledger.price(target.model, input_token_bound(target.model, request), request.limit)
		if target.account.has_monthly_budget and target.account.currency != target.model.cost_currency:
			continue
		if route and route.selection_mode == "cost" and target.model.cost_currency != route.cost_currency:
			continue
		api = target.api
		deadline = frappe.cache.get(_cache_key(api.name))
		entry = routing.Candidate(
			api.name,
			target.model.name,
			priority=api.priority,
			weight=api.weight,
			cost=cost,
			cooldown_until=float(deadline or 0),
			capabilities=frozenset(_json(target.model.capabilities)),
			speech_locales=speech_locales(target.model),
		)
		choices.append(entry)
		available[(entry.api, entry.model)] = target
	sorted_choices = routing.candidates(
		choices,
		now=time(),
		mode=route.selection_mode if route else "priority",
		# The input types and task of the request add their own needs to the route's needs (CC-145, CC-P300).
		required=(frozenset(_json(route.required_capabilities)) if route else frozenset())
		| providers.input_capabilities(request),
		locale=getattr(request, "speech_locale", None),
		seed=secrets.randbits(64),
		task=getattr(request, "task", routing.COMPLETION_TASK),
	)
	return [(choice, available[(choice.api, choice.model)]) for choice in sorted_choices]


def read_timeout(limit, output_tokens_per_second):
	seconds = RESPONSE_OVERHEAD_SECONDS + ceil(limit / output_tokens_per_second)
	if seconds > MAX_ROUTE_SECONDS - CONNECT_SECONDS - FINALIZATION_SECONDS:
		raise Denied(400, "output_limit_exceeds_deadline")
	return seconds


def input_token_bound(model, request):
	payload = json.dumps([request.messages, request.tools, request.schema], ensure_ascii=False)
	return max(model.context_size, len(payload.encode("utf-8")))


def retry_allowed(code, *, capped):
	return code != "timeout" or not capped


def _set_health(api, status):
	frappe.db.set_value("PLT AI API", api, "health_status", status, update_modified=False)


def _provider_class(target, provider_class):
	# An adapter without its own class uses the HTTP adapters, as before.
	return provider_class or providers.for_adapter(
		getattr(getattr(target, "provider", None), "adapter", None)
	)


def _attempt(candidate, target, request, timeout, deadline, log, provider_class=None, *, capped=False):
	started = monotonic()
	outcome = "not_sent"
	usage = None
	failure_code = None

	def owns_reservation():
		return ledger.is_pending(log)

	try:
		if not owns_reservation():
			raise Denied(503, "gateway_unavailable")
		endpoint = target.endpoint()
		# Beyond this point an unexpected interruption can leave delivery uncertain.
		outcome = "unknown"
		client = providers.ProviderClient(_provider_class(target, provider_class))
		result = client.complete(
			endpoint,
			target.model.model_id,
			request,
			timeout=timeout,
			connect_timeout=CONNECT_SECONDS,
			deadline=deadline,
			before_post=owns_reservation,
		).as_dict()
		result["usage_log"] = log
		outcome, usage = "success", result["usage"]
		if target.api.health_status != "healthy":
			_set_health(target.api.name, "healthy")
		return result, False, None
	except adapters.GatewayError as failure:
		code = failure_code = failure.code
		if code == "unsupported_capability":
			outcome = "not_sent"
			raise Denied(400, code) from None
		if code in {"reservation_lost", "endpoint_unavailable"}:
			outcome = "not_sent"
			error = "gateway_unavailable" if code == "reservation_lost" else code
			raise Denied(503, error) from None
		if failure.may_be_billed:
			outcome = "unknown"
		elif code in ledger.UNSETTLED:
			outcome = "not_billed"
		else:
			outcome = code
		decision = routing.on_failure(candidate, code, now=time(), cooldown_seconds=COOLDOWN)
		if not decision.candidate.enabled:
			_set_health(target.api.name, "auth_failed")
		elif code == "rate_limit":
			_set_health(target.api.name, "unhealthy")
			frappe.cache.set(_cache_key(target.api.name), decision.candidate.cooldown_until, ex=COOLDOWN)
		account = getattr(target, "account", None)
		retry = retry_allowed(code, capped=bool(getattr(account, "has_monthly_budget", False) or capped))
		if code == "timeout" and not retry:
			raise Denied(503, "provider_timeout") from None
		return None, retry and decision.try_next, code
	finally:
		ledger.finish(
			log,
			target.model,
			outcome,
			int((monotonic() - started) * 1000),
			usage,
			failure_code=failure_code,
		)


@contextmanager
def scoped_lock(scope, identity, *, timeout=LOCK_SECONDS):
	key = frappe.cache.make_key(f"model_gateway:{scope}:{identity}")
	lock = frappe.cache.lock(key, timeout=timeout)
	try:
		if not lock.acquire(blocking_timeout=0.4):
			raise Denied(429, "gateway_busy")
		try:
			yield lock
		finally:
			try:
				lock.release()
			except (LockError, RedisError):
				pass
	except RedisError:
		raise Denied(503, "gateway_unavailable") from None


class ModelCircuit:
	"""Share consecutive failures across workers without holding a lock during I/O."""

	def __init__(self, cache, candidate):
		self.cache = cache
		self.identity = json.dumps([candidate.api, candidate.model])
		self.key = cache.make_key("model_gateway:circuit:" + self.identity)
		self.probe_until = 0

	def _state(self):
		raw = self.cache.get(self.key)
		return json.loads(raw) if raw else (0, 0)

	def _save(self, failures, until):
		self.cache.set(self.key, json.dumps([failures, until]), ex=STALE_ATTEMPT_SECONDS * 2)

	def stopped_until(self):
		"""Return when the stopped model may be tried again, or 0 when it is not stopped."""
		_failures, until = self._state()
		return float(until) if until and until > time() else 0

	def admit(self):
		_failures, until = self._state()
		if not until:
			return True
		if until > time():
			return False
		with scoped_lock("circuit_lock", self.identity):
			failures, until = self._state()
			if not until:
				return True
			if until > time():
				return False
			# A crashed worker must not leave the model permanently closed.
			self.probe_until = time() + STALE_ATTEMPT_SECONDS
			self._save(failures, self.probe_until)
			return True

	def finish(self, code):
		with scoped_lock("circuit_lock", self.identity):
			failures, until = self._state()
			# A late response cannot clear a newer cooldown or another worker's probe.
			if until != self.probe_until:
				return
			if code == "not_sent":
				self._save(failures, time())
			elif code in SERVICE_FAILURES:
				failures += 1
				self._save(failures, time() + COOLDOWN if failures >= FAILURE_THRESHOLD else 0)
			elif failures:
				self.cache.delete(self.key)


def lock_row(doctype, name, fields):
	# Build a locking read without loading DocType metadata. On MariaDB,
	# a consistent read before the locks would establish an old snapshot.
	table = frappe.qb.DocType(doctype)
	columns = [
		ledger.money_as_text(table, field)
		if doctype == "PLT AI Account" and field == "monthly_budget"
		else field
		for field in fields
	]
	rows = frappe.qb.from_(table).select(*columns).where(table.name == name).for_update().run(as_dict=True)
	if not rows:
		raise Denied(503, "provider_unavailable")
	return rows[0]


def _reserve(
	route,
	target,
	request,
	tag=None,
	session=None,
	spending_limiter=None,
	*,
	pinned_template=None,
	locale=None,
):
	limiter = spending_limit.for_current_site() if spending_limiter is None else spending_limiter
	input_tokens = input_token_bound(target.model, request)
	tokens = input_tokens + request.limit
	cost = ledger.price(target.model, input_tokens, request.limit)
	user = frappe.session.user
	# SQL row locks fence the accounting transaction even if a cache lease expires.
	# Keep their order stable and release them before any provider call.
	# The plan quota and company spending limit are site-wide, so each takes a site lock.
	plan_lock = scoped_lock("plan", frappe.local.site) if plan_quota.applies() else nullcontext()
	spending_lock = (
		scoped_lock("spending", frappe.local.site) if limiter.applies() else nullcontext()
	)
	with scoped_lock("account", target.account.name), scoped_lock("user", user), plan_lock, spending_lock:
		frappe.db.commit()  # nosemgrep
		try:
			account = lock_row(
				"PLT AI Account",
				target.account.name,
				("name", "enabled", "has_monthly_budget", "monthly_budget", "currency"),
			)
			api = lock_row(
				"PLT AI API",
				target.api.name,
				("name", "account", "modified", "enabled", "requests_per_minute", "tokens_per_minute"),
			)
			if not (
				account.enabled
				and api.enabled
				and api.account == account.name
				and api.modified == target.api.modified
			):
				raise Denied(503, "provider_unavailable")
			if not lock_row("User", user, ("enabled",)).enabled:
				raise Denied(401, "authentication_required")
			budget = ledger.remaining(account)
			if budget is not None and (
				budget <= 0 or cost is None or cost > budget or account.currency != target.model.cost_currency
			):
				raise Denied(503, "provider_unavailable")
			if not ledger.api_quota(api, tokens) or not ledger.site_quota(user):
				raise Denied(429, "quota_exceeded")
			plan_quota.reserve(tokens)
			limiter.authorize(cost, getattr(target.model, "cost_currency", None))
			return ledger.begin(
				route.name if route else None,
				api,
				account,
				target.provider,
				target.model,
				cost=cost,
				tokens=tokens,
				file_job=tag.job if tag else None,
				chunk_index=tag.index if tag else None,
				session_id=session,
				locale=locale,
				template_id=pinned_template.template_id if pinned_template else None,
				template_version=pinned_template.version if pinned_template else None,
				template_locale=pinned_template.locale if pinned_template else None,
			)
		except Exception:
			frappe.db.rollback()
			raise


def _dispatch(
	route,
	targets,
	request,
	deadline,
	tag=None,
	session=None,
	provider_class=None,
	spending_limiter=None,
	*,
	pinned_template=None,
	locale=None,
):
	limiter = spending_limit.for_current_site() if spending_limiter is None else spending_limiter
	company_capped = limiter.applies()
	if company_capped:
		limiter.policy()
	# Leave time for the usage write and the HTTP response after provider I/O.
	provider_deadline = deadline - FINALIZATION_SECONDS
	failed_apis = set()
	# A 429 is an account limit: the request moves to another account.
	limited_accounts = set()
	last_denial = None
	# Only endpoints in a region the company chose may receive the request (CC-128).
	# With none left the request is refused. It never falls back to another region.
	regions = residency.RegionPolicy()
	allowed_regions = regions.allowed()
	targets = regions.restrict(targets)
	request_task = getattr(request, "task", routing.COMPLETION_TASK)
	if route is not None and getattr(route, "task", None) == routing.TRANSLATION_TASK and request_task != routing.TRANSLATION_TASK:
		raise Denied(400, "invalid_route")
	needed = providers.input_capabilities(request) | routing.task_capabilities(request_task)
	locale = getattr(request, "speech_locale", None)
	# No model of the route supports this input type, task or speech locale,
	# so the request is not sent at all (CC-145, CC-P300, CC-P321).
	if (needed or locale) and not any(_serves(target.model, needed, locale) for target in targets):
		raise Denied(400, "unsupported_capability")
	for candidate, target in _choose(targets, route, request):
		if target.api.name in failed_apis or (limited_accounts and target.account.name in limited_accounts):
			continue
		try:
			current = _target(target.api.name, target.model.name)
		except (Denied, frappe.PermissionError) as failure:
			last_denial = failure
			continue
		# The fresh read can show another endpoint. Check its region again.
		if allowed_regions is not None and not regions.permits(current.base_url, allowed_regions):
			last_denial = Denied(503, "region_unavailable")
			continue
		circuit = None
		try:
			choices = _choose([current], route, request)
			if not choices:
				continue
			candidate, current = choices[0]
			timeout = read_timeout(request.limit, current.model.output_tokens_per_second or 30)
			if timeout > provider_deadline - monotonic() - CONNECT_SECONDS:
				last_denial = Denied(503, "provider_unavailable")
				continue
			# A provider without a needed capability is skipped before any reservation.
			if not _provider_class(current, provider_class).supports(request):
				last_denial = Denied(400, "unsupported_capability")
				continue
			outbound = policy.outbound(current.base_url, current.oauth_url, route, request)
			circuit = ModelCircuit(frappe.cache, candidate)
			if not circuit.admit():
				continue
			reserve_options = {}
			if spending_limiter is not None:
				reserve_options["spending_limiter"] = limiter
			if pinned_template is not None:
				reserve_options["pinned_template"] = pinned_template
			if locale is not None:
				reserve_options["locale"] = locale
			log = _reserve(route, current, outbound, tag, session, **reserve_options)
			result, retry, code = (
				_attempt(
					candidate,
					current,
					outbound,
					timeout,
					provider_deadline,
					log,
					provider_class,
					capped=True,
				)
				if company_capped
				else _attempt(
					candidate, current, outbound, timeout, provider_deadline, log, provider_class
				)
			)
		except Denied as failure:
			if circuit and failure.code == "provider_timeout":
				circuit.finish("timeout")
			elif circuit and circuit.probe_until:
				circuit.finish("not_sent")
			if failure.code in {"data_policy_denied", "gateway_unavailable", "provider_timeout"}:
				raise
			last_denial = failure
			continue
		# Never retry a completed request if updating its circuit fails.
		circuit.finish(code)
		if result is not None:
			return pinned_template.stamp_response(result) if pinned_template is not None else result
		if not retry:
			raise _unavailable(targets)
		failed_apis.add(target.api.name)
		if code == "rate_limit":
			limited_accounts.add(current.account.name)
	if last_denial:
		raise last_denial
	raise _unavailable(targets)


def _require_clean_transaction():
	# Durable reservations must never commit writes belonging to a background caller.
	if frappe.db.transaction_writes:
		raise Denied(409, "transaction_active")


def required_connection():
	"""Return the site's required (API, model) pair, or None when the site has none (CC-153)."""
	settings = frappe.db.get_singles_dict("PLT AI Settings")
	api, model = settings.get("required_api"), settings.get("required_model")
	if not api and not model:
		return None
	# A half or broken setting never opens the way to other connections.
	if not (_valid_name(api) and _valid_name(model)):
		raise Denied(503, "provider_unavailable")
	return api, model


def _required_targets(required):
	try:
		return _route_targets([SimpleNamespace(api=required[0], model=required[1])])
	except (Denied, frappe.PermissionError):
		raise Denied(503, "provider_unavailable") from None


def route_targets(route):
	"""Return an authorized route and its targets without contacting a provider.

	When the site has a required connection, it is the only target of every route.
	The route still decides who may call and which data policy applies.
	"""
	route = _document("PLT AI Route", route)
	policy.require_route(route)
	required = required_connection()
	if required:
		return route, _required_targets(required)
	if len(route.targets) > MAX_TARGETS:
		raise Denied(400, "invalid_route")
	return route, _route_targets(route.targets)


def _turn_setting(key, minimum, maximum):
	configured = frappe.conf.get(key, maximum)
	if type(configured) is not int or not minimum <= configured <= maximum:
		raise Denied(503, "gateway_unavailable")
	return configured


def _with_disclosure(answer):
	"""Localize after cache lookup so users never share a translated notice."""
	marked_answer = {**answer, "ai_generated": True, "disclosure_key": "ai_generated"}
	marked_answer.pop("disclosure_text", None)
	market = (frappe.db.get_default("billing_country") or "").strip().upper()
	settings = Path(__file__).with_name("disclosure.json")
	if market in json.loads(settings.read_text(encoding="utf-8"))["markets"]:
		marked_answer["disclosure_text"] = frappe._("AI generated this response.")
	return marked_answer


def complete(
	route,
	messages,
	tools=None,
	schema=None,
	limit=1024,
	*,
	tag=None,
	provider_class=None,
	spending_limiter=None,
	template_id=None,
	template_version=None,
	template_variables=None,
	template_service=None,
	locale_reader=None,
	task=routing.COMPLETION_TASK,
	speech_locale=None,
	audio_output=False,
	max_tools=policy.MAX_TOOLS,
	require_new_usage=False,
):
	"""Complete a request on a route.

	provider_class replaces the configured provider class. It must be a
	providers.ModelProvider subclass. Without it each target uses its adapter.
	speech_locale names the language and region of the speech, such as de-CH.
	audio_output asks for a spoken answer as well (CC-P321).
	"""
	parse_options = {"speech_locale": speech_locale, "audio_output": audio_output, "max_tools": max_tools}
	started = monotonic()
	policy.require_user()
	require_enabled()
	_require_clean_transaction()
	prompt_templates.validate_request_inputs(template_id, template_version, template_variables)
	request = policy.parse(messages, tools, schema, limit, task=task, **parse_options)
	minimum_seconds = ceil(RESPONSE_OVERHEAD_SECONDS + 1 + CONNECT_SECONDS + FINALIZATION_SECONDS)
	turn_seconds = _turn_setting("model_gateway_turn_max_seconds", minimum_seconds, MAX_ROUTE_SECONDS)
	output_cap = _turn_setting("model_gateway_turn_output_limit", 1, policy.MAX_OUTPUT)
	if request.limit > output_cap:
		raise Denied(400, "turn_output_limit_exceeded")
	deadline = started + turn_seconds
	route, targets = route_targets(route)
	if getattr(route, "task", None) == routing.TRANSLATION_TASK and request.task != routing.TRANSLATION_TASK:
		raise Denied(400, "invalid_route")
	pinned = None
	explicit_locale = locale_reader.current_locale() if locale_reader is not None else None
	if template_id is not None:
		resolver = (
			prompt_templates.for_current_site(locale_reader=locale_reader)
			if template_service is None
			else template_service
		)
		pinned = resolver.pin(
			template_id,
			version=template_version,
			variables=template_variables,
			locale=explicit_locale,
		)
		request = policy.parse(
			pinned.compose_messages(messages), tools, schema, limit, task=task, **parse_options
		)
	# Only a completion belongs to a conversation. A manager's test call never does.
	session = conversation.session_id()
	# The answer is reused only after the route check, for the same company and access (CC-152).
	# A large file chunk always reaches the provider, so its usage log stays complete.
	# Translation caches only after output safety checks run in the translation task service.
	# A caller auditing each request needs a new provider attempt and its usage log.
	cacheable = not tag and request.task != routing.TRANSLATION_TASK and not require_new_usage
	slot = response_cache.Slot(route, request, provider_class) if cacheable else None
	try:
		cached = slot.read() if slot else None
		if cached is not None:
			# The cached text depends only on the sent messages. The template stamp
			# describes this request, so it is set again here (CC-150, CC-152).
			cached.pop("template_id", None)
			cached.pop("template_version", None)
			cached.pop("template_locale", None)
			return _with_disclosure(pinned.stamp_response(cached) if pinned is not None else cached)
		dispatch_options = {}
		if spending_limiter is not None:
			dispatch_options["spending_limiter"] = spending_limiter
		if pinned is not None:
			dispatch_options["pinned_template"] = pinned
		if explicit_locale is not None:
			dispatch_options["locale"] = explicit_locale
		if not dispatch_options:
			answer = _dispatch(
				route, targets, request, deadline, tag, session=session, provider_class=provider_class
			)
		else:
			answer = _dispatch(
				route,
				targets,
				request,
				deadline,
				tag,
				session=session,
				provider_class=provider_class,
				**dispatch_options,
			)
		if slot:
			slot.write({key: field_val for key, field_val in answer.items() if key != "usage_log"})
		return _with_disclosure(answer)
	except RedisError:
		raise Denied(503, "gateway_unavailable") from None


def complete_chunk(route, tag, messages, limit):
	"""Send one large file chunk. Its usage log carries the job and the chunk order."""
	return complete(route, messages, limit=limit, tag=tag)


def test_api(api, model):
	deadline = monotonic() + MAX_ROUTE_SECONDS
	policy.require_user(managers_only=True)
	require_enabled()
	_require_clean_transaction()
	required = required_connection()
	# A manager cannot test another connection while the site requires its own (CC-153).
	if required and (api, model) != required:
		raise frappe.PermissionError
	target = _target(api, model)
	request = policy.Request([{"role": "user", "content": "Reply with OK."}], [], None, 8)
	try:
		return _with_disclosure(_dispatch(None, [target], request, deadline))
	except RedisError:
		raise Denied(503, "gateway_unavailable") from None
