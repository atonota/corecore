# SPDX-License-Identifier: MIT
"""CC-P179: quota counters that change what a site pays survive a cache restart.

Each case opens its own cc-p179 sandbox. A sandbox is one company site with its own counter table
and its own cache, so two companies share no counter.

- CC-P179-A: a site records usage, then its cache is emptied. The remaining quota does not change.
- CC-P179-B: two requests ask for the last unit at the same time. Only one request is accepted.

The requests go through `subscription.consume_quota`, the call that product code uses. The site
database is a local stand-in. It holds a row lock until the request commits, like MariaDB does.
"""

import importlib
import importlib.util
import sys
import threading
import time
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

PACKAGE = Path(__file__).resolve().parents[1]
APP = "cc_p179_suite"
METRIC = "issued_documents"
DOCTYPE = "CC P179 Note"


def _real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__")
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


class PermissionDeniedError(Exception):
	http_status_code = 403


def _module(name: str, **attributes) -> types.ModuleType:
	stand_in = types.ModuleType(name)
	stand_in.__dict__.update(attributes)
	return stand_in


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand-in modules when the tests run outside a Frappe bench."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		PermissionError=PermissionDeniedError,
		ValidationError=ValueError,
		DoesNotExistError=LookupError,
		_=lambda text, context=None: text,
		utils=_module("frappe.utils", get_system_timezone=lambda: "Europe/Istanbul"),
	)
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_module.utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"requests": _module("requests", post=None, RequestException=OSError),
	}


def _load(name: str):
	if REAL_FRAPPE:
		return importlib.import_module(name)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return importlib.import_module(name)


subscription = _load("platform_core.subscription")
storage = _load("platform_core.sdk.storage")
# The counter module that the product imported. Before CC-P179 it did not exist and the counters
# lived only in the cache. The cases then fail on their result.
quota_counter = getattr(subscription, "quota_counter", None)


class SiteDatabase:
	"""Counter table of one site. A locked row stays locked until its request ends."""

	def __init__(self) -> None:
		self.rows: dict[str, dict[str, object]] = {}
		self._guard = threading.Lock()
		self._row_locks: dict[str, threading.Lock] = {}
		self._local = threading.local()

	def _transaction(self) -> dict[str, object]:
		current = getattr(self._local, "transaction", None)
		if current is None:
			current = {"held": [], "undo": {}, "commit": [], "rollback": []}
			self._local.transaction = current
		return current

	def lock(self, name: str, key: str) -> int:
		transaction = self._transaction()
		if name not in transaction["held"]:
			with self._guard:
				row_lock = self._row_locks.setdefault(name, threading.Lock())
			row_lock.acquire()
			transaction["held"].append(name)
		with self._guard:
			row = self.rows.setdefault(name, {"counter_key": key, "used": 0})
		return int(row["used"])

	def write(self, name: str, used: int) -> None:
		transaction = self._transaction()
		if name not in transaction["held"]:
			raise AssertionError("A counter row was written without its row lock.")
		transaction["undo"].setdefault(name, self.rows[name]["used"])
		self.rows[name]["used"] = used

	def read(self, name: str) -> int | None:
		row = self.rows.get(name)
		return None if row is None else int(row["used"])

	def on_commit(self, callback) -> None:
		self._transaction()["commit"].append(callback)

	def on_rollback(self, callback) -> None:
		self._transaction()["rollback"].append(callback)

	def _finish(self, callbacks_key: str) -> None:
		transaction = self._transaction()
		self._local.transaction = None
		for name in transaction["held"]:
			self._row_locks[name].release()
		for callback in transaction[callbacks_key]:
			callback()

	def commit(self) -> None:
		self._finish("commit")

	def rollback(self) -> None:
		for name, previous in self._transaction()["undo"].items():
			self.rows[name]["used"] = previous
		self._finish("rollback")

	def used_total(self) -> int:
		return sum(int(row["used"]) for row in self.rows.values())


class SiteCache:
	"""Site cache that keeps nothing on disk. `restart` empties it like a Redis restart."""

	def __init__(self) -> None:
		self.entries: dict[str, object] = {}
		self.read_delay = 0.0

	def get_value(self, key: str, **_options):
		stored = self.entries.get(key)
		if self.read_delay:
			# Widens the gap between a read and the write that follows it.
			time.sleep(self.read_delay)
		return stored

	def set_value(self, key: str, stored, **_options) -> None:
		self.entries[key] = stored

	def delete_value(self, key: str) -> None:
		self.entries.pop(key, None)

	def restart(self) -> None:
		self.entries.clear()


class SiteRuntime:
	"""Runtime of one company site: a signed-in member on the "team" plan."""

	def __init__(self, site: str, limit: int) -> None:
		self.site = site
		self.limit = limit

	def active_site(self) -> str:
		return self.site

	def active_organization(self) -> str:
		return ""

	def site_timezone(self) -> str:
		return "Europe/Istanbul"

	def current_user(self) -> str:
		return f"member@{self.site}"

	def has_record_permission(self, doctype, *, permission_type="read", record=None) -> bool:
		return doctype == DOCTYPE

	def app_settings(self, app: str):
		if app != APP:
			return None
		return {"permission_doctype": DOCTYPE, "plans": {"team": {"limits": {METRIC: self.limit}}}}

	def plan_snapshot(self, app: str):
		state = {"installed": True, "subscribed": True, "enabled": True}
		return {"plan": "team", "state": state}

	def deny_permission(self, message: str) -> None:
		raise PermissionDeniedError(message)


class CcP179Sandbox:
	"""One company site with its own counter table, cache and plan limit."""

	def __init__(self, site: str, *, limit: int) -> None:
		self.site = site
		self.limit = limit
		self.db = SiteDatabase()
		self.cache = SiteCache()
		self.frappe = SimpleNamespace(
			cache=self.cache,
			local=SimpleNamespace(site=site),
			PermissionError=PermissionDeniedError,
			_=lambda text, context=None: text,
		)

	def _patches(self) -> ExitStack:
		stack = ExitStack()
		stack.enter_context(patch.object(subscription, "frappe", self.frappe))
		stack.enter_context(
			patch.object(
				subscription, "FrappeSubscriptionRuntime", lambda: SiteRuntime(self.site, self.limit)
			)
		)
		if quota_counter is not None:
			# The storage quota imports the counter module when it runs. It must find the same one.
			stack.enter_context(patch.dict(sys.modules, {"platform_core.quota_counter": quota_counter}))
			package = sys.modules.get("platform_core") or importlib.import_module("platform_core")
			stack.enter_context(patch.object(package, "quota_counter", quota_counter, create=True))
			stack.enter_context(patch.object(quota_counter, "frappe", self.frappe))
			stack.enter_context(patch.object(quota_counter, "FrappeCounterRows", lambda: self.db))
		return stack

	def run(self, action):
		"""Run `action` as one web request. Frappe commits at the end or rolls back on error."""
		try:
			outcome = action()
		except BaseException:
			self.db.rollback()
			raise
		self.db.commit()
		return outcome

	def request(self, action):
		with self._patches():
			return self.run(action)

	def consume(self) -> dict[str, object]:
		return self.request(lambda: subscription.consume_quota(APP, METRIC))

	def used(self) -> int:
		return self.request(
			lambda: subscription.FrappeQuotaUsageStore().used(site=self.site, app=APP, metric=METRIC)
		)


class TestCcP179DurableQuota(unittest.TestCase):
	def test_cc_p179_a_usage_survives_a_cache_restart(self):
		first = CcP179Sandbox("cc-p179-a-first.example.test", limit=3)
		second = CcP179Sandbox("cc-p179-a-second.example.test", limit=3)

		self.assertEqual(first.consume()["remaining"], 2)
		first.cache.restart()

		self.assertEqual(first.used(), 1)
		self.assertEqual(first.consume()["remaining"], 1)
		# The other company keeps its own counter.
		self.assertEqual(second.consume()["remaining"], 2)
		self.assertEqual(second.used(), 1)
		self.assertEqual(first.used(), 2)

	def test_cc_p179_b_only_one_request_gets_the_last_unit(self):
		site = CcP179Sandbox("cc-p179-b.example.test", limit=1)
		site.cache.read_delay = 0.05
		start = threading.Barrier(2)
		accepted, refused, failed = [], [], []

		def ask():
			start.wait(5)
			try:
				accepted.append(site.run(lambda: subscription.consume_quota(APP, METRIC))["used"])
			except subscription.QuotaExceededError:
				refused.append(True)
			except BaseException as error:  # A crash must fail the case, not hang it.
				failed.append(error)

		workers = [threading.Thread(target=ask), threading.Thread(target=ask)]
		# Both requests run on the same site, so the site services are patched once for both.
		with site._patches():
			for worker in workers:
				worker.start()
			for worker in workers:
				worker.join(5)

		self.assertEqual(failed, [])
		self.assertEqual(accepted, [1])
		self.assertEqual(refused, [True])
		self.assertEqual(site.used(), 1)


@unittest.skipIf(quota_counter is None, "CC-P179 durable counter is missing")
class TestCcP179OtherCounters(unittest.TestCase):
	"""The billing period quota and the storage quota use the same durable counter."""

	def test_period_quota_store_survives_a_cache_restart(self):
		site = CcP179Sandbox("cc-p179-period.example.test", limit=2)

		def store():
			service = subscription.quota_service()
			return service._store

		key = subscription.usage_key(site.site, APP, METRIC, "2026-12")
		self.assertEqual(site.request(lambda: store().reserve_count(key, 2, 2)), 2)
		self.assertTrue(site.request(lambda: store().claim_event(f"{key}:event-1")))
		site.cache.restart()

		self.assertEqual(site.request(lambda: store().read_count(key)), 2)
		self.assertIsNone(site.request(lambda: store().reserve_count(key, 1, 2)))
		self.assertFalse(site.request(lambda: store().claim_event(f"{key}:event-1")))

	def test_storage_quota_survives_a_cache_restart(self):
		site = CcP179Sandbox("cc-p179-storage.example.test", limit=0)
		written = []

		site.request(lambda: storage.StorageQuota(10).upload(6, lambda: written.append(6)))
		site.cache.restart()

		self.assertEqual(written, [6])
		self.assertEqual(site.request(lambda: storage.StorageQuota(10).remaining()), 4)
		with self.assertRaises(storage.StorageQuotaExceededError):
			site.request(lambda: storage.StorageQuota(10).upload(6, lambda: written.append(6)))

	def test_refused_request_rolls_back_and_keeps_the_cache_honest(self):
		site = CcP179Sandbox("cc-p179-rollback.example.test", limit=5)

		def consume_then_fail():
			subscription.consume_quota(APP, METRIC)
			raise RuntimeError("the action failed after the reservation")

		with self.assertRaises(RuntimeError):
			site.request(consume_then_fail)

		self.assertEqual(site.used(), 0)
		self.assertEqual(site.db.used_total(), 0)

	def test_frappe_rows_lock_the_counter_row(self):
		fake_frappe = MagicMock()
		fake_frappe.db.db_type = "mariadb"
		fake_frappe.db.get_value.return_value = 4
		with patch.object(quota_counter, "frappe", fake_frappe):
			used = quota_counter.FrappeCounterRows().lock("row-name", "counter:key")

		self.assertEqual(used, 4)
		fake_frappe.db.get_value.assert_called_once_with(
			quota_counter.COUNTER_DOCTYPE, "row-name", "used", for_update=True
		)
		fake_frappe.qb.into.assert_called_once()


if __name__ == "__main__":
	unittest.main()
