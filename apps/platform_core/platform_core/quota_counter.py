# SPDX-License-Identifier: MIT
"""Durable quota counters that decide what a site pays for (CC-P179).

The database row is the source of truth. The site cache only speeds up reads, and the tenant
cache keeps nothing on disk. A reservation locks the counter row, checks the limit and writes the
new total in one step, so two requests cannot both take the last unit. The row lock is held until
the request commits. A rolled back request gives its units back with the row.

A read that finds the cache empty loads the row and fills the cache again.
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import Protocol

import frappe

COUNTER_DOCTYPE = "PLT Quota Counter"
CACHE_SECONDS = 60
_CACHE_PREFIX = "platform_core:quota_counter"


class CounterRows(Protocol):
	"""Counter rows of the active site database."""

	def lock(self, name: str, key: str) -> int:
		"""Create the row when it is missing, lock it until the request ends and return its total."""

	def write(self, name: str, used: int) -> None:
		"""Write the total of a row locked by this request."""

	def read(self, name: str) -> int | None:
		"""Return the committed total of a row, or None when the row does not exist."""

	def on_commit(self, callback: Callable[[], None]) -> None:
		"""Run `callback` after the request commits."""

	def on_rollback(self, callback: Callable[[], None]) -> None:
		"""Run `callback` after the request rolls back."""


class FrappeCounterRows:
	"""Counter rows in the `PLT Quota Counter` table of the active Frappe site."""

	def lock(self, name: str, key: str) -> int:
		table = frappe.qb.DocType(COUNTER_DOCTYPE)
		insert = frappe.qb.into(table).columns(table.name, table.counter_key, table.used).insert(name, key, 0)
		# Same pattern as the MCP call budget: the no-op update takes an exclusive lock on MariaDB.
		# A plain duplicate insert may take shared locks and deadlock when two callers upgrade them.
		if frappe.db.db_type == "postgres":
			insert.on_conflict(table.name).do_nothing().run()
		else:
			insert.on_duplicate_key_update(table.name, table.name).run()
		return int(frappe.db.get_value(COUNTER_DOCTYPE, name, "used", for_update=True) or 0)

	def write(self, name: str, used: int) -> None:
		frappe.db.set_value(COUNTER_DOCTYPE, name, "used", used, update_modified=False)

	def read(self, name: str) -> int | None:
		stored = frappe.db.get_value(COUNTER_DOCTYPE, name, "used")
		return None if stored is None else int(stored)

	def on_commit(self, callback: Callable[[], None]) -> None:
		frappe.db.after_commit.add(callback)

	def on_rollback(self, callback: Callable[[], None]) -> None:
		frappe.db.after_rollback.add(callback)


class DurableCounter:
	"""Quota counter kept in the site database with a read cache in the site cache."""

	def __init__(self, rows: CounterRows, cache) -> None:
		row_methods = ("lock", "write", "read", "on_commit", "on_rollback")
		if rows is None or not all(callable(getattr(rows, method, None)) for method in row_methods):
			raise TypeError("DurableCounter needs counter rows.")
		cache_methods = ("get_value", "set_value", "delete_value")
		if cache is None or not all(callable(getattr(cache, method, None)) for method in cache_methods):
			raise TypeError("DurableCounter needs a cache service.")
		self._rows = rows
		self._cache = cache

	@staticmethod
	def _row_name(key: str) -> str:
		if not isinstance(key, str) or not key:
			raise ValueError("A quota counter needs a key.")
		return sha256(key.encode()).hexdigest()

	@staticmethod
	def _cache_key(name: str) -> str:
		return f"{_CACHE_PREFIX}:{name}"

	def used(self, key: str) -> int:
		"""Return the total. An empty cache is rebuilt from the database row."""
		name = self._row_name(key)
		cached = self._cache.get_value(self._cache_key(name), use_local_cache=False)
		if type(cached) is int and cached >= 0:
			return cached
		stored = self._rows.read(name) or 0
		self._cache.set_value(self._cache_key(name), stored, expires_in_sec=CACHE_SECONDS)
		return stored

	def _change(self, key: str, next_total: Callable[[int], int | None]) -> tuple[int, bool]:
		name = self._row_name(key)
		current = self._rows.lock(name, key)
		updated = next_total(current)
		if updated is None:
			return current, False
		self._rows.write(name, updated)
		cache_key = self._cache_key(name)
		self._rows.on_commit(lambda: self._cache.set_value(cache_key, updated, expires_in_sec=CACHE_SECONDS))
		self._rows.on_rollback(lambda: self._cache.delete_value(cache_key))
		return updated, True

	def reserve(self, key: str, amount: int, limit: int) -> int | None:
		"""Add `amount` while the total stays within `limit`. Return the new total, or None."""
		if type(amount) is not int or amount < 0:
			raise ValueError("Quota amount must be a whole number, zero or more.")
		if type(limit) is not int:
			raise ValueError("Quota limit must be a whole number.")
		updated, accepted = self._change(
			key, lambda current: None if current + amount > limit else current + amount
		)
		return updated if accepted else None

	def add(self, key: str, amount: int) -> int:
		"""Add `amount` without a limit. A negative amount never takes the total below zero."""
		if type(amount) is not int:
			raise ValueError("Quota amount must be a whole number.")
		updated, _changed = self._change(key, lambda current: max(0, current + amount))
		return updated

	def claim(self, key: str) -> bool:
		"""Mark `key` as seen. Return False when it was already seen."""
		_total, claimed = self._change(key, lambda current: None if current > 0 else 1)
		return claimed


def site_counter() -> DurableCounter:
	"""Build the durable counter of the active site."""
	return DurableCounter(FrappeCounterRows(), frappe.cache)
