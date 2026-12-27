# SPDX-License-Identifier: MIT
"""CC-P318: per-company, per-open-language counter for list searches returning zero results.

Each company runs on its own Frappe site and keeps its own zero-result counter map keyed only by
the open languages from `contracts/locales.json` (`en`, `tr`). No user identifier, IP address,
browser name, DocType name or search text is stored or exported.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from threading import Lock
from typing import Protocol
from urllib.parse import unquote

import frappe

from platform_core.shell.session_locale import DEFAULT_LANGUAGE_TAG, parse_language_tag

_IMPORTED_FRAPPE = frappe


def _runtime_frappe():
	if frappe is not _IMPORTED_FRAPPE:
		return frappe
	return sys.modules.get("frappe", frappe)

LOCALES_FILENAME = "locales.json"
FALLBACK_OPEN_LANGUAGES = ("en", "tr")
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
ZERO_RESULT_CACHE_PREFIX = "plt_list_search_zero_results:"
CACHE_TTL_SECONDS = 86_400
COUNTED_FLAG = "plt_list_search_counted"
MAX_INSPECTED_BODY_BYTES = 16_384


def open_language_codes() -> tuple[str, ...]:
	"""Return the open language codes from `contracts/locales.json`."""
	here = Path(__file__).resolve()
	for ancestor in (here.parents[2], here.parents[3], here.parents[4]):
		candidate = ancestor / "contracts" / LOCALES_FILENAME
		if candidate.is_file():
			contract = json.loads(candidate.read_text(encoding="utf-8"))
			return tuple(contract["open_languages"])
	return FALLBACK_OPEN_LANGUAGES


def _normalize_site_name(raw_site: object) -> str:
	if not isinstance(raw_site, str):
		return ""
	cleaned = raw_site.strip().lower()
	if not cleaned:
		return ""
	if cleaned.startswith("["):
		closing = cleaned.find("]")
		return cleaned[: closing + 1] if closing != -1 else cleaned
	if cleaned.count(":") == 1:
		return cleaned.split(":", 1)[0].strip()
	return cleaned


def active_company_identifier() -> str:
	"""Resolve the active company site identifier from server context only."""
	active_frappe = _runtime_frappe()
	local_ctx = getattr(active_frappe, "local", None)
	local_conf = getattr(local_ctx, "conf", None) if local_ctx is not None else None
	site_conf = local_conf if isinstance(local_conf, Mapping) else getattr(active_frappe, "conf", None)
	if isinstance(site_conf, Mapping):
		org_id = site_conf.get(SITE_ORGANIZATION_KEY)
		if isinstance(org_id, str) and org_id.strip():
			return org_id.strip()
	if local_ctx is None:
		return ""
	pinned = _normalize_site_name(getattr(local_ctx, "request_site", None))
	return pinned or _normalize_site_name(getattr(local_ctx, "site", None))


def active_open_language(user: str | None = None, open_codes: tuple[str, ...] = ()) -> str:
	"""Resolve the user's open base language (`tr`, `en`) without accepting unlisted codes."""
	active_frappe = _runtime_frappe()
	allowed = set(open_codes or open_language_codes())
	local_ctx = getattr(active_frappe, "local", None)
	active_user = user
	if not active_user:
		active_session = getattr(local_ctx, "session", None) if local_ctx is not None else None
		if active_session is None:
			active_session = getattr(active_frappe, "session", None)
		session_user = getattr(active_session, "user", None)
		active_user = session_user if isinstance(session_user, str) else ""

	raw_form = getattr(local_ctx, "form_dict", None) if local_ctx is not None else None
	if not isinstance(raw_form, Mapping):
		raw_form = getattr(active_frappe, "form_dict", None)
	request_lang = raw_form.get("_lang") if isinstance(raw_form, Mapping) else None

	db = getattr(active_frappe, "db", None)
	user_lang = (
		db.get_value("User", active_user, "language")
		if db is not None and callable(getattr(db, "get_value", None)) and active_user and active_user != "Guest"
		else None
	)
	tenant_lang = (
		db.get_single_value("System Settings", "language")
		if db is not None and callable(getattr(db, "get_single_value", None))
		else None
	)
	local_lang = getattr(local_ctx, "lang", None) if local_ctx is not None else None

	for raw_candidate in (request_lang, user_lang, tenant_lang, local_lang, DEFAULT_LANGUAGE_TAG):
		parsed = parse_language_tag(raw_candidate)
		if parsed is not None and parsed[1] in allowed:
			return parsed[1]
	return next(iter(open_codes), "en")


def has_list_search_filter(raw_filters: object) -> bool:
	"""True when `raw_filters` contains at least one non-empty `like` search condition."""
	parsed = raw_filters
	if isinstance(raw_filters, str):
		if not raw_filters.strip():
			return False
		try:
			parsed = json.loads(raw_filters)
		except (ValueError, RecursionError):
			return False
	if isinstance(parsed, Mapping):
		conditions = [
			[fieldname, *operand] if isinstance(operand, (list, tuple)) else [fieldname, "=", operand]
			for fieldname, operand in parsed.items()
		]
	elif isinstance(parsed, (list, tuple)):
		conditions = list(parsed)
	else:
		return False
	for condition in conditions:
		if not isinstance(condition, (list, tuple)) or len(condition) not in (3, 4):
			continue
		operator = condition[-2]
		operand = condition[-1]
		if isinstance(operator, str) and operator.lower() == "like" and isinstance(operand, str):
			if operand.strip().strip("%").strip():
				return True
	return False


class ZeroResultSearchStore(Protocol):
	"""Storage port isolating zero-result list search counts per company and open language."""

	def increment(self, company: str, locale_code: str) -> None:
		"""Add one zero-result search to `company` under `locale_code`."""

	def counts(self, company: str, open_codes: tuple[str, ...]) -> dict[str, int]:
		"""Read counts of every open language for `company`."""

	def clear(self, company: str | None = None) -> None:
		"""Reset one company's counters or every company bucket."""


class InMemoryZeroResultSearchStore:
	"""Thread-safe in-memory zero-result search counter store isolated per company."""

	def __init__(self) -> None:
		self._buckets: dict[str, dict[str, int]] = {}
		self._lock = Lock()

	def increment(self, company: str, locale_code: str) -> None:
		clean_company = company.strip()
		if not clean_company or not locale_code:
			return
		with self._lock:
			company_counts = self._buckets.setdefault(clean_company, {})
			company_counts[locale_code] = company_counts.get(locale_code, 0) + 1

	def counts(self, company: str, open_codes: tuple[str, ...]) -> dict[str, int]:
		clean_company = company.strip()
		with self._lock:
			stored = dict(self._buckets.get(clean_company, {}))
		return {code: int(stored.get(code, 0)) for code in open_codes}

	def clear(self, company: str | None = None) -> None:
		with self._lock:
			if company is None:
				self._buckets.clear()
			elif isinstance(company, str) and company.strip():
				self._buckets.pop(company.strip(), None)


class FrappeZeroResultSearchStore:
	"""Atomic Redis hash counter per company site with an in-memory fallback store."""

	def __init__(self, fallback_store: ZeroResultSearchStore) -> None:
		if (
			fallback_store is None
			or not callable(getattr(fallback_store, "increment", None))
			or not callable(getattr(fallback_store, "counts", None))
			or not callable(getattr(fallback_store, "clear", None))
		):
			raise TypeError("FrappeZeroResultSearchStore requires a ZeroResultSearchStore fallback_store.")
		self._fallback_store = fallback_store

	@staticmethod
	def _pipeline_and_key(company: str):
		cache_client = getattr(_runtime_frappe(), "cache", None)
		pipeline_builder = getattr(cache_client, "pipeline", None) if cache_client is not None else None
		key_builder = getattr(cache_client, "make_key", None) if cache_client is not None else None
		if not callable(pipeline_builder) or not callable(key_builder):
			return None
		return pipeline_builder(), key_builder(f"{ZERO_RESULT_CACHE_PREFIX}{company}")

	def increment(self, company: str, locale_code: str) -> None:
		clean_company = company.strip() if isinstance(company, str) else ""
		if not clean_company or not locale_code:
			return
		try:
			redis_target = self._pipeline_and_key(clean_company)
			if redis_target is None:
				self._fallback_store.increment(clean_company, locale_code)
				return
			pipeline, counter_key = redis_target
			pipeline.hincrby(counter_key, locale_code, 1)
			pipeline.expire(counter_key, CACHE_TTL_SECONDS)
			pipeline.execute()
		except Exception:
			self._fallback_store.increment(clean_company, locale_code)

	def counts(self, company: str, open_codes: tuple[str, ...]) -> dict[str, int]:
		clean_company = company.strip() if isinstance(company, str) else ""
		if not clean_company or not open_codes:
			return {code: 0 for code in open_codes}
		try:
			redis_target = self._pipeline_and_key(clean_company)
			if redis_target is None:
				return self._fallback_store.counts(clean_company, open_codes)
			pipeline, counter_key = redis_target
			pipeline.hmget(counter_key, list(open_codes))
			fetched = pipeline.execute()[0]
		except Exception:
			return self._fallback_store.counts(clean_company, open_codes)
		return {
			code: int(raw_count or 0)
			for code, raw_count in zip(open_codes, fetched, strict=True)
		}

	def clear(self, company: str | None = None) -> None:
		self._fallback_store.clear(company)
		cache_client = getattr(_runtime_frappe(), "cache", None)
		delete_fn = getattr(cache_client, "delete_value", None) if cache_client is not None else None
		if not callable(delete_fn):
			return
		try:
			if isinstance(company, str) and company.strip():
				delete_fn(f"{ZERO_RESULT_CACHE_PREFIX}{company.strip()}")
		except Exception:
			return


class ZeroResultSearchTracker:
	"""Counts zero-result list searches per company and open language through injected services."""

	def __init__(
		self,
		*,
		store: ZeroResultSearchStore | None = None,
		company_reader: Callable[[], str] = active_company_identifier,
		language_reader: Callable[[str | None, tuple[str, ...]], str] = active_open_language,
		open_languages: Callable[[], Iterable[str]] = open_language_codes,
	) -> None:
		if store is not None and not callable(getattr(store, "increment", None)):
			raise TypeError("ZeroResultSearchTracker requires a ZeroResultSearchStore.")
		if not callable(company_reader) or not callable(language_reader) or not callable(open_languages):
			raise TypeError("ZeroResultSearchTracker collaborators must be callable.")
		self._store: ZeroResultSearchStore = (
			FrappeZeroResultSearchStore(InMemoryZeroResultSearchStore()) if store is None else store
		)
		self._company_reader = company_reader
		self._language_reader = language_reader
		self._open_languages = open_languages

	def record_zero_result(self, *, user: str | None = None) -> str | None:
		company = self._company_reader()
		if not company:
			return None
		codes = tuple(self._open_languages())
		if not codes:
			return None
		locale_code = self._language_reader(user, codes)
		if locale_code not in codes:
			return None
		self._store.increment(company, locale_code)
		return locale_code

	def counts(self, company: str) -> dict[str, int]:
		codes = tuple(self._open_languages())
		return self._store.counts(company, codes)

	def clear(self, company: str | None = None) -> None:
		self._store.clear(company)


_DEFAULT_SEARCH_TRACKER = ZeroResultSearchTracker()


def default_list_search_tracker() -> ZeroResultSearchTracker:
	"""Return the production zero-result list search tracker."""
	return _DEFAULT_SEARCH_TRACKER


def clear_zero_result_searches(company: str | None = None) -> None:
	"""Reset zero-result list search counters for `company` (or all companies when None)."""
	_DEFAULT_SEARCH_TRACKER.clear(company)


def _is_document_list_path(path: str) -> bool:
	parts = [unquote(segment).strip() for segment in path.strip("/").split("/") if segment]
	if len(parts) == 4 and tuple(parts[:3]) == ("api", "v2", "document") and parts[3]:
		return True
	if len(parts) == 3 and tuple(parts[:2]) == ("api", "resource") and parts[2]:
		return True
	if len(parts) == 4 and tuple(parts[:3]) == ("api", "v1", "resource") and parts[3]:
		return True
	return False


def _is_first_page(params: Mapping[str, object]) -> bool:
	for offset_key in ("start", "limit_start"):
		raw_offset = params.get(offset_key)
		if raw_offset in (None, "", 0, "0"):
			continue
		return False
	return True


def _response_list_is_empty(response) -> bool:
	local_ctx = getattr(_runtime_frappe(), "local", None)
	local_reply = getattr(local_ctx, "response", None) if local_ctx is not None else None
	if isinstance(local_reply, Mapping) and "data" in local_reply:
		return isinstance(local_reply["data"], list) and len(local_reply["data"]) == 0
	get_body = getattr(response, "get_data", None)
	if not callable(get_body):
		return False
	try:
		raw_bytes = get_body(as_text=False)
	except TypeError:
		raw_bytes = get_body()
	if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes or len(raw_bytes) > MAX_INSPECTED_BODY_BYTES:
		return False
	try:
		decoded = json.loads(raw_bytes.decode("utf-8"))
	except (UnicodeDecodeError, ValueError):
		return False
	return isinstance(decoded, Mapping) and isinstance(decoded.get("data"), list) and len(decoded["data"]) == 0


def observe_document_list_response(response, request=None) -> None:
	"""Count zero-result searches on Frappe's native `/api/v2/document/<doctype>` list routes."""
	local_ctx = getattr(_runtime_frappe(), "local", None)
	if local_ctx is not None and getattr(local_ctx, COUNTED_FLAG, False):
		return
	if getattr(response, "status_code", None) != 200:
		return
	active_request = request if request is not None else getattr(local_ctx, "request", None)
	if active_request is None:
		return
	http_method = getattr(active_request, "method", "GET")
	if isinstance(http_method, str) and http_method.upper() != "GET":
		return
	raw_path = getattr(active_request, "path", "")
	if not isinstance(raw_path, str) or not _is_document_list_path(raw_path):
		return
	query_args = getattr(active_request, "args", None)
	if not isinstance(query_args, Mapping):
		query_args = getattr(local_ctx, "form_dict", None) if local_ctx is not None else None
	if not isinstance(query_args, Mapping) or not _is_first_page(query_args):
		return
	raw_search = query_args.get("search")
	searched = (isinstance(raw_search, str) and bool(raw_search.strip())) or has_list_search_filter(
		query_args.get("filters")
	) or has_list_search_filter(query_args.get("or_filters"))
	if not searched or not _response_list_is_empty(response):
		return
	if local_ctx is not None:
		setattr(local_ctx, COUNTED_FLAG, True)
	_DEFAULT_SEARCH_TRACKER.record_zero_result()
