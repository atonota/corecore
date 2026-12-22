"""Site-local permission generations and the per-user shell bootstrap cache."""

import re
from contextlib import suppress
from uuid import uuid4

import frappe
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

VERSION_KEY = "platform_core:shell:permission_version"
_BOOTSTRAP_GENERATION_KEY = "platform_core:shell:bootstrap_generation"
_BOOTSTRAP_GENERATION_SECONDS = 600
_BOOTSTRAP_NAMESPACE = "platform_core:shell:bootstrap:"
# Raise the version when the response shape changes. v3 added the tenant brand (G-63).
BOOTSTRAP_KEY_PREFIX = f"{_BOOTSTRAP_NAMESPACE}v3:"
# Redis KEYS patterns treat these characters as wildcards. A user name may contain them.
GLOB_CHARACTERS = re.compile(r"([\\*?\[\]])")


def permission_version() -> str:
	version = frappe.cache.get_value(VERSION_KEY)
	if not version:
		version = bump_permission_version()
	return version


def bump_permission_version() -> str:
	"""Opaque generations cannot collide after Redis/global-cache resets."""
	version = uuid4().hex
	frappe.cache.set_value(VERSION_KEY, version)
	return version


def invalidate_permissions(doc=None, method=None) -> None:
	"""Only committed permission changes invalidate other requests."""
	frappe.db.after_commit.add(bump_permission_version)


def clear_cache() -> None:
	"""Frappe calls the global clear_cache hook without arguments."""
	bump_permission_version()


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
			title="Panel cache generation update failed",
			message="Redis could not store the new panel cache generation.",
		)
		return None
	return generation


def forget_user_bootstrap(user: str) -> None:
	"""Deletes every cached bootstrap payload of the user on this site (O-73).

	The pattern carries the site prefix and the escaped user name. Keys of other sites and other users
	never match it.
	"""
	if not user:
		return
	try:
		bump_bootstrap_generation(user)
	finally:
		key_prefix = frappe.cache.make_key(_BOOTSTRAP_NAMESPACE, user=user).decode()
		pattern = GLOB_CHARACTERS.sub(r"\\\1", key_prefix)
		keys = frappe.cache.get_keys(pattern, shared=True)
		frappe.cache.delete_value(keys, make_keys=False)
