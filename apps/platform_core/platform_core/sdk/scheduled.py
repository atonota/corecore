# SPDX-License-Identifier: MIT
"""One runner per period for scheduled jobs (CC-186).

Frappe may start the same scheduled job on several workers at once. A job wrapped with
`single_runner` takes a lock for the current period first. Only the worker that gets the lock runs
the job. The lock has a lease. When a worker dies, the lease ends and the lock goes away on its own.

After a successful run a "done" mark stays until the period ends, so a late worker skips the job.
A failed run releases the lock and leaves no mark, so another worker may retry in the same period.

Periods start at the Unix epoch in UTC. A daily period therefore starts at 00:00 UTC.
"""

import functools
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

KEY_PREFIX = "platform_core:scheduled"

# Redis deletes the lock only when it still holds this runner's token.
_RELEASE_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
	return redis.call("del", KEYS[1])
end
return 0
"""


class LockStore(Protocol):
	"""Shared storage of locks. Every method must be atomic across workers."""

	def acquire(self, key: str, token: str, ttl: int) -> bool: ...

	def release(self, key: str, token: str) -> None: ...

	def mark(self, key: str, ttl: int) -> None: ...

	def exists(self, key: str) -> bool: ...


class RedisLockStore:
	"""Lock store on the site's Redis cache. The site prefix keeps each company's site apart."""

	def __init__(self, cache=None):
		if cache is None:
			import frappe

			cache = frappe.cache
		self._cache = cache

	def acquire(self, key: str, token: str, ttl: int) -> bool:
		return bool(self._cache.set(self._cache.make_key(key), token, nx=True, ex=ttl))

	def release(self, key: str, token: str) -> None:
		self._cache.eval(_RELEASE_SCRIPT, 1, self._cache.make_key(key), token)

	def mark(self, key: str, ttl: int) -> None:
		self._cache.set(self._cache.make_key(key), "1", ex=ttl)

	def exists(self, key: str) -> bool:
		return bool(self._cache.exists(self._cache.make_key(key)))


@dataclass(frozen=True, slots=True)
class Outcome:
	"""`ran` is false when another runner holds the period or already finished it."""

	ran: bool
	result_value: Any = None


class Lease:
	"""The lock of one job in one period, held by one runner."""

	def __init__(self, store: LockStore, lock_key: str, done_key: str, token: str, period_end: float, clock):
		self._store = store
		self.lock_key = lock_key
		self._done_key = done_key
		self._token = token
		self._period_end = period_end
		self._clock = clock

	def finish(self) -> None:
		"""Mark the period as done, then drop the lock."""
		remaining = int(self._period_end - self._clock())
		if remaining > 0:
			self._store.mark(self._done_key, remaining)
		self.release()

	def release(self) -> None:
		self._store.release(self.lock_key, self._token)


class ScheduledJobRunner:
	"""Runs a job at most once per period across all workers of one site."""

	def __init__(self, store: LockStore, clock: Callable[[], float] = time.time):
		self._store = store
		self._clock = clock

	def claim(self, job: str, period_seconds: int, lease_seconds: int) -> Lease | None:
		"""Take the lock of the current period. Returns None when the period is taken or done."""
		_check_name(job)
		if period_seconds < 1 or lease_seconds < 1:
			raise ValueError("Period and lease must be at least one second")
		now = self._clock()
		period = int(now // period_seconds)
		period_end = (period + 1) * period_seconds
		lock_key = f"{KEY_PREFIX}:{job}:{period}:lock"
		done_key = f"{KEY_PREFIX}:{job}:{period}:done"
		# The lease never outlives the period, so the next period always finds a free lock.
		ttl = max(1, min(lease_seconds, int(period_end - now)))
		token = uuid4().hex
		if not self._store.acquire(lock_key, token, ttl):
			return None
		# Check the mark only while holding the lock. A runner that just finished set it before releasing.
		if self._store.exists(done_key):
			self._store.release(lock_key, token)
			return None
		return Lease(self._store, lock_key, done_key, token, period_end, self._clock)

	def run(self, job: str, func: Callable[[], Any], *, period_seconds: int, lease_seconds: int) -> Outcome:
		lease = self.claim(job, period_seconds, lease_seconds)
		if lease is None:
			return Outcome(ran=False)
		try:
			job_result = func()
		except BaseException:
			lease.release()
			raise
		lease.finish()
		return Outcome(ran=True, result_value=job_result)


def default_runner() -> ScheduledJobRunner:
	return ScheduledJobRunner(RedisLockStore())


def single_runner(
	*,
	period_seconds: int,
	lease_seconds: int | None = None,
	name: str | None = None,
	runner_factory: Callable[[], ScheduledJobRunner] = default_runner,
):
	"""Wrap a function listed in `scheduler_events`, so one worker runs it per period.

	Example for a daily job: `@single_runner(period_seconds=86400, lease_seconds=900)`.
	`lease_seconds` is the longest normal run time. It defaults to the whole period.
	The wrapper returns the job's value, or None when another runner has the period.
	"""

	def decorate(func):
		job = name or f"{func.__module__}.{func.__qualname__}"
		_check_name(job)

		@functools.wraps(func)
		def wrapper(*args, **kwargs):
			return (
				runner_factory()
				.run(
					job,
					lambda: func(*args, **kwargs),
					period_seconds=period_seconds,
					lease_seconds=lease_seconds or period_seconds,
				)
				.result_value
			)

		return wrapper

	return decorate


def _check_name(job: str) -> None:
	if not isinstance(job, str) or not job or any(c.isspace() for c in job):
		raise ValueError("A job name without spaces is required")
