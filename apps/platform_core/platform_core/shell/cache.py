"""Site-local permission generations, the site cache and the per-user shell bootstrap cache."""

import re
import time
from collections.abc import Callable, Hashable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import frappe
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

VERSION_KEY = "platform_core:shell:permission_version"
_BOOTSTRAP_GENERATION_KEY = "platform_core:shell:bootstrap_generation"
_BOOTSTRAP_GENERATION_SECONDS = 600
_BOOTSTRAP_NAMESPACE = "platform_core:shell:bootstrap:"
# Raise the version when the response shape changes. v3 added the tenant brand (G-63).
# v4 added the tenant's own terms (CC-P304).
BOOTSTRAP_KEY_PREFIX = f"{_BOOTSTRAP_NAMESPACE}v4:"
# Redis SCAN patterns treat these characters as wildcards. A user name may contain them.
GLOB_CHARACTERS = re.compile(r"([\\*?\[\]])")
# Keys that one SCAN step reads. SCAN never blocks Redis the way KEYS does (AJA-3292).
_SCAN_COUNT = 1000
# CC-196: a value in the site cache is built again after this many seconds at the latest.
SITE_CACHE_SECONDS = 60
# Request flag: this request changed a setting that its commit has not published yet.
_CHANGED_IN_REQUEST = "platform_core_site_cache_changed"


def permission_version() -> str:
	"""The cache version of the current site. The Redis key carries the site's database name."""
	version = frappe.cache.get_value(VERSION_KEY)
	if not version:
		version = _new_version()
	return version


def _new_version() -> str:
	"""Opaque generations cannot collide after Redis/global-cache resets."""
	version = uuid4().hex
	frappe.cache.set_value(VERSION_KEY, version)
	return version


def bump_permission_version() -> str:
	"""Raise the cache version of the current site only. Other sites keep their version (CC-196)."""
	version = _new_version()
	flags = getattr(frappe.local, "flags", None)
	if flags is not None:
		flags.pop(_CHANGED_IN_REQUEST, None)
	return version


def invalidate_permissions(doc=None, method=None) -> None:
	"""Only committed permission changes invalidate other requests.

	The request that makes the change reads past the site cache until its commit. So it sees its
	own change, and no other request gets a value that was never committed.
	"""
	flags = getattr(frappe.local, "flags", None)
	if flags is not None:
		flags[_CHANGED_IN_REQUEST] = True
	frappe.db.after_commit.add(bump_permission_version)


def clear_cache() -> None:
	"""Frappe calls the global clear_cache hook without arguments."""
	bump_permission_version()


@dataclass(slots=True)
class _SiteEntries:
	version: str
	created: float
	values: dict = field(default_factory=dict)


class SiteCache:
	"""Values kept in worker memory for each site and tied to the site's cache version (CC-196).

	Each company has its own site, and the sites of a bench share one worker. Frappe's full cache
	clear empties the in-memory cache of every site (`frappe/cache_manager.py`, `clear_cache`).
	This cache keeps the values of each site apart. A value is served only while the version of
	its site is the version it was built under. A change on one site raises that site's version,
	so only that site builds its values again. The other sites keep theirs.
	"""

	def __init__(
		self,
		version_of: Callable[[], str],
		site_of: Callable[[], str | None],
		changed_in_request: Callable[[], bool],
		clock: Callable[[], float] = time.monotonic,
		max_age: float = SITE_CACHE_SECONDS,
	):
		self._version_of = version_of
		self._site_of = site_of
		self._changed_in_request = changed_in_request
		self._clock = clock
		self._max_age = max_age
		self._sites: dict[str, _SiteEntries] = {}

	def get(self, key: Hashable, build: Callable[[], Any]) -> Any:
		"""The value of `key` on the current site. `build` makes it when the site has no current copy."""
		site = self._site_of()
		if not site or self._changed_in_request():
			return build()
		version = self._version_of()
		now = self._clock()
		entries = self._sites.get(site)
		if entries is None or entries.version != version or now - entries.created >= self._max_age:
			entries = _SiteEntries(version, now)
			self._sites[site] = entries
		if key in entries.values:
			return entries.values[key]
		built = build()
		# A newer version may have replaced `entries` meanwhile. The value then stays in the old set.
		entries.values[key] = built
		return built


def _current_site() -> str | None:
	return getattr(frappe.local, "site", None)


def _changed_in_request() -> bool:
	flags = getattr(frappe.local, "flags", None)
	return bool(flags and flags.get(_CHANGED_IN_REQUEST))


site_cache = SiteCache(permission_version, _current_site, _changed_in_request)


def bootstrap_generation(user: str) -> str | None:
	# Read Redis directly to bypass Frappe's request-local cache and value serialization.
	key = frappe.cache.make_key(_BOOTSTRAP_GENERATION_KEY, user=user)
	with suppress(RedisConnectionError, RedisTimeoutError):
		stored_generation = frappe.cache.get(key)
		if stored_generation is not None and re.fullmatch(rb"[0-9a-f]{32}", stored_generation):
			return stored_generation.decode("ascii")
	return None


def initialize_bootstrap_generation(user: str) -> str | None:
	"""Claim a missing generation without replacing one created by another request."""
	generation = uuid4().hex
	key = frappe.cache.make_key(_BOOTSTRAP_GENERATION_KEY, user=user)
	with suppress(RedisConnectionError, RedisTimeoutError):
		if frappe.cache.set(key, generation, ex=_BOOTSTRAP_GENERATION_SECONDS, nx=True):
			return generation
	return None


def bump_bootstrap_generation(user: str) -> str | None:
	generation = uuid4().hex
	key = frappe.cache.make_key(_BOOTSTRAP_GENERATION_KEY, user=user)
	try:
		frappe.cache.set(key, generation, ex=_BOOTSTRAP_GENERATION_SECONDS)
	except (RedisConnectionError, RedisTimeoutError):
		# If Redis recovers, remove the old generation so an in-flight write is discarded.
		with suppress(RedisConnectionError, RedisTimeoutError):
			frappe.cache.delete_value([key], make_keys=False)
		frappe.log_error(
			title=frappe._("Panel cache generation update failed", context="platform_core.shell"),
			message="Redis could not store the new panel cache generation.",
		)
		return None
	return generation


def forget_user_bootstrap(user: str) -> None:
	"""Deletes every cached bootstrap payload of the user on this site (O-73).

	The pattern carries the site prefix and the escaped user name. Keys of other sites and other users
	never match it. The search uses SCAN, not KEYS: every tenant site shares one Redis, and KEYS would
	block it while it reads all keys (AJA-3292).
	"""
	if not user:
		return
	try:
		bump_bootstrap_generation(user)
	finally:
		key_prefix = frappe.cache.make_key(_BOOTSTRAP_NAMESPACE, user=user)
		try:
			pattern = GLOB_CHARACTERS.sub(r"\\\1", key_prefix.decode()) + "*"
			keys = list(frappe.cache.scan_iter(match=pattern, count=_SCAN_COUNT))
		except RedisConnectionError:
			# Same fallback as Frappe's get_keys: without Redis, clear this request's local copies.
			keys = [key for key in list(frappe.local.cache) if _starts_with(key, key_prefix)]
		frappe.cache.delete_value(keys, make_keys=False)


def _starts_with(key, prefix: bytes) -> bool:
	return isinstance(key, bytes | str) and frappe.safe_encode(key).startswith(prefix)
