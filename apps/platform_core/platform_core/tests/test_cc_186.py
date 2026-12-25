# SPDX-License-Identifier: MIT
"""CC-186: a scheduled job runs on one runner per period.

- CC-186-A: two runners start the job at the same time. The job starts once.
- CC-186-B: a runner stops halfway and never releases its lock. The lock does not stay forever.

The tests call the job the way Frappe's scheduler does: through the `single_runner` wrapper.
Redis is represented by an in-memory store with the same atomic set-if-absent and expiry rules.
Each case has its own store, clock and job name, so the two cases stay apart.
"""

import threading
import unittest

from platform_core.sdk.scheduled import ScheduledJobRunner, single_runner

DAY = 86400
LEASE = 900


class MemoryLockStore:
	"""Stand-in for the site's Redis. One lock makes every call atomic, as in Redis."""

	def __init__(self, clock):
		self._clock = clock
		self._guard = threading.Lock()
		self._values: dict[str, tuple[str, float]] = {}

	def _alive(self, key):
		entry = self._values.get(key)
		if entry is not None and entry[1] <= self._clock():
			del self._values[key]
			return None
		return entry

	def acquire(self, key, token, ttl):
		with self._guard:
			if self._alive(key) is not None:
				return False
			self._values[key] = (token, self._clock() + ttl)
			return True

	def release(self, key, token):
		with self._guard:
			entry = self._alive(key)
			if entry is not None and entry[0] == token:
				del self._values[key]

	def mark(self, key, ttl):
		with self._guard:
			self._values[key] = ("1", self._clock() + ttl)

	def exists(self, key):
		with self._guard:
			return self._alive(key) is not None

	def expires_at(self, key):
		with self._guard:
			entry = self._alive(key)
			return None if entry is None else entry[1]


class Clock:
	def __init__(self, now):
		self.now = float(now)

	def __call__(self):
		return self.now


class TestCC186SingleRunner(unittest.TestCase):
	def test_cc_186_a_two_runners_at_the_same_time_start_the_job_once(self):
		# Saturday 10 January 2026, 03:00 UTC. Sample period, no real data.
		clock = Clock(1768014000)
		store = MemoryLockStore(clock)
		starts = []
		both_tried = threading.Barrier(2)
		release_job = threading.Event()

		@single_runner(
			period_seconds=DAY,
			lease_seconds=LEASE,
			name="cc186.same_time",
			runner_factory=lambda: ScheduledJobRunner(store, clock),
		)
		def nightly_job():
			starts.append(threading.current_thread().name)
			# The job keeps running while the other runner tries to start.
			release_job.wait(5)
			return "done"

		results = {}

		def worker(label):
			both_tried.wait(5)
			results[label] = nightly_job()

		threads = [threading.Thread(target=worker, args=(n,), name=n) for n in ("runner-1", "runner-2")]
		for thread in threads:
			thread.start()
		# The runner that did not get the lock returns at once with None.
		pause = threading.Event()
		for _attempt in range(500):
			if len(results) == 1:
				break
			pause.wait(0.01)
		release_job.set()
		for thread in threads:
			thread.join(5)

		self.assertEqual(len(starts), 1)
		self.assertCountEqual(results.values(), ["done", None])
		# A late runner in the same period also skips the finished job.
		self.assertIsNone(nightly_job())
		self.assertEqual(len(starts), 1)
		# The next period is free again.
		clock.now += DAY
		self.assertEqual(nightly_job(), "done")
		self.assertEqual(len(starts), 2)

	def test_cc_186_b_lock_of_a_stopped_runner_does_not_stay_forever(self):
		# Friday 20 February 2026, 12:00 UTC. Separate sample period and store.
		clock = Clock(1771588800)
		store = MemoryLockStore(clock)
		starts = []

		def factory():
			return ScheduledJobRunner(store, clock)

		@single_runner(period_seconds=DAY, lease_seconds=LEASE, name="cc186.stopped", runner_factory=factory)
		def nightly_job():
			starts.append(clock.now)
			return "done"

		# The first runner takes the lock and then dies. It never releases or finishes the lease.
		stopped = factory().claim("cc186.stopped", DAY, LEASE)
		self.assertIsNotNone(stopped)
		self.assertEqual(store.expires_at(stopped.lock_key), clock.now + LEASE)

		# While the lease runs, another runner does not start the job twice.
		clock.now += LEASE - 1
		self.assertIsNone(nightly_job())
		self.assertEqual(starts, [])

		# After the lease ends, the lock is gone and another runner runs the job.
		clock.now += 1
		self.assertFalse(store.exists(stopped.lock_key))
		self.assertEqual(nightly_job(), "done")
		self.assertEqual(len(starts), 1)

	def test_lease_never_outlives_the_period(self):
		clock = Clock(DAY * 100 + DAY - 60)
		store = MemoryLockStore(clock)
		lease = ScheduledJobRunner(store, clock).claim("cc186.period_end", DAY, LEASE)
		self.assertEqual(store.expires_at(lease.lock_key), DAY * 101)

	def test_failed_run_releases_the_lock_for_a_retry(self):
		clock = Clock(DAY * 200)
		store = MemoryLockStore(clock)
		calls = []

		@single_runner(
			period_seconds=DAY,
			name="cc186.retry",
			runner_factory=lambda: ScheduledJobRunner(store, clock),
		)
		def job():
			calls.append(1)
			if len(calls) == 1:
				raise RuntimeError("sample failure")
			return "ok"

		with self.assertRaises(RuntimeError):
			job()
		self.assertEqual(job(), "ok")
		self.assertIsNone(job())
		self.assertEqual(len(calls), 2)

	def test_release_never_drops_another_runners_lock(self):
		clock = Clock(DAY * 300)
		store = MemoryLockStore(clock)
		runner = ScheduledJobRunner(store, clock)
		first = runner.claim("cc186.owner", DAY, LEASE)
		clock.now += LEASE
		second = runner.claim("cc186.owner", DAY, LEASE)
		self.assertIsNotNone(second)
		first.release()
		self.assertTrue(store.exists(second.lock_key))

	def test_job_name_with_spaces_is_rejected(self):
		with self.assertRaises(ValueError):
			single_runner(period_seconds=DAY, name="bad name")(lambda: None)


class TestRedisLockStore(unittest.TestCase):
	def test_redis_store_uses_site_key_atomic_set_and_owner_check(self):
		from unittest.mock import Mock

		from platform_core.sdk.scheduled import RedisLockStore

		cache = Mock()
		cache.make_key.side_effect = lambda key: f"site1|{key}"
		cache.set.return_value = True
		store = RedisLockStore(cache)
		self.assertTrue(store.acquire("k", "t", 30))
		cache.set.assert_called_with("site1|k", "t", nx=True, ex=30)
		store.release("k", "t")
		script, count, key, token = cache.eval.call_args.args
		self.assertIn('redis.call("del"', script)
		self.assertEqual((count, key, token), (1, "site1|k", "t"))


if __name__ == "__main__":
	unittest.main()
