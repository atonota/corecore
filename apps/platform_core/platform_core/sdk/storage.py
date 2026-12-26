# SPDX-License-Identifier: MIT
"""Storage quota of a site that holds while uploads run at the same time (CC-173).

An upload reserves its size before it writes a byte. The check and the reservation are one atomic
step, so two uploads cannot both pass the same remaining space. A failed write releases the
reserved space. A finished write keeps it as used space.

The default usage store keeps the counter in the site database (CC-P179). The site cache keeps
nothing on disk, so it only speeds up reads. Tests pass `MemoryUsage`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Protocol, TypeVar

T = TypeVar("T")

# Adds the size only while the total stays within the limit. Returns the new total, or -1.
_RESERVE_SCRIPT = """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
local size = tonumber(ARGV[1])
if used + size > tonumber(ARGV[2]) then
	return -1
end
return redis.call('INCRBY', KEYS[1], size)
"""


class StorageQuotaExceededError(Exception):
	"""The upload does not fit in the remaining storage of the site."""

	def __init__(self, size: int, remaining: int):
		super().__init__(f"Upload of {size} units does not fit in {remaining} remaining units")
		self.size = size
		self.remaining = remaining


class Usage(Protocol):
	def reserve(self, size: int, limit: int) -> bool: ...

	def release(self, size: int) -> None: ...

	def used(self) -> int: ...


class MemoryUsage:
	"""Usage counter of one process. It serves tests and single process tools."""

	def __init__(self, used: int = 0):
		self._used = used
		self._lock = threading.Lock()

	def reserve(self, size: int, limit: int) -> bool:
		with self._lock:
			if self._used + size > limit:
				return False
			self._used += size
			return True

	def release(self, size: int) -> None:
		with self._lock:
			self._used = max(0, self._used - size)

	def used(self) -> int:
		with self._lock:
			return self._used


class DatabaseUsage:
	"""Usage counter in the site database. It survives a cache restart (CC-P179).

	A reservation locks the counter row until the request ends, so two uploads cannot both pass
	the same remaining space.
	"""

	def __init__(self, name: str = "storage", *, counter=None):
		if counter is None:
			from platform_core import quota_counter

			counter = quota_counter.site_counter()
		self._counter = counter
		self._key = f"platform_core:storage_quota:{name}"

	def reserve(self, size: int, limit: int) -> bool:
		return self._counter.reserve(self._key, size, limit) is not None

	def release(self, size: int) -> None:
		self._counter.add(self._key, -size)

	def used(self) -> int:
		return self._counter.used(self._key)


class RedisUsage:
	"""Usage counter in the site's Redis cache. A cache restart loses it, so it is not the default."""

	def __init__(self, name: str = "storage", *, cache=None):
		if cache is None:
			import frappe

			cache = frappe.cache
		self._cache = cache
		self._key = cache.make_key(f"platform_core:storage_quota:{name}")
		self._reserve = cache.register_script(_RESERVE_SCRIPT)

	def reserve(self, size: int, limit: int) -> bool:
		return int(self._reserve(keys=[self._key], args=[size, limit])) >= 0

	def release(self, size: int) -> None:
		if int(self._cache.decrby(self._key, size)) < 0:
			self._cache.set(self._key, 0)

	def used(self) -> int:
		return int(self._cache.get(self._key) or 0)


def _size(amount) -> int:
	if type(amount) is not int or amount < 0:
		raise ValueError("Upload size must be a whole number of units, zero or more")
	return amount


class StorageQuota:
	"""Storage limit of one site. Product code calls `upload` for every file it stores."""

	def __init__(self, limit: int, *, usage: Usage | None = None):
		self.limit = _size(limit)
		self._usage = usage if usage is not None else DatabaseUsage()

	def used(self) -> int:
		return self._usage.used()

	def remaining(self) -> int:
		return max(0, self.limit - self.used())

	def upload(self, size: int, write: Callable[[], T]) -> T:
		"""Reserve `size`, then run `write`. A failed write gives the reserved space back."""
		size = _size(size)
		if not self._usage.reserve(size, self.limit):
			raise StorageQuotaExceededError(size, self.remaining())
		try:
			return write()
		except BaseException:
			self._usage.release(size)
			raise
