# SPDX-License-Identifier: MIT
"""CC-P665: an event leaves the site only after its transaction commits.

Expected behaviour comes from task CC-P665 (HYB-TX01):

- CC-P665-A: the transaction commits and the receiver fails once. The next try sends the same
  event with the same delivery id (`webhook-id`), and the receiver accepts it exactly once.
- CC-P665-B: the transaction rolls back. No delivery job is queued and no request is sent.

The tests call the published entry point `platform_core.sdk.webhooks.publish_event` with the real
`for_current_site` service, the real site job queue (`_site_queue`, `platform_core.sdk.jobs`) and
the transaction methods of Frappe 16 itself (`frappe.database.database.Database.commit` and
`Database.rollback` with `frappe.utils.CallbackManager`). Only the outside services are stand-ins:

- the SQL connection records statements and keeps no data,
- `frappe.enqueue` keeps the version-16 rule for `enqueue_after_commit`
  (frappe/utils/background_jobs.py, `enqueue`: the call joins `frappe.db.after_commit`),
- the worker runs a job like `execute_job` does: commit after success, rollback after an error,
- the receiver is a local function. No request leaves the machine.

Two sites have their own transaction and job queue. Every case uses fictional companies.
"""

import importlib
from functools import partial
from unittest.mock import patch

from frappe.database.database import Database
from frappe.utils import CallbackManager

from platform_core.net import safe_fetch
from platform_core.sdk import webhooks
from platform_core.tests import test_cc_p241 as cc

SITE_A = "cc-p665-a.localhost"
SITE_B = "cc-p665-b.localhost"
EVENT = "order.created"
REAL_SERVICE = webhooks.for_current_site


class SiteTransaction:
	"""One site's database transaction. Commit and rollback are Frappe 16's own methods."""

	_disable_transaction_control = 0
	in_read_only_transaction = False
	commit = Database.commit
	rollback = Database.rollback
	run_after_transaction_callbacks = Database.run_after_transaction_callbacks

	def __init__(self):
		self.before_commit = CallbackManager()
		self.after_commit = CallbackManager()
		self.before_rollback = CallbackManager()
		self.after_rollback = CallbackManager()
		self.value_cache = {}
		self.statements = []

	def sql(self, query, *unused_args, **unused_kwargs):
		self.statements.append(query)

	def begin(self, *unused_args, **unused_kwargs):
		self.statements.append("begin")


class TransactionalFrappe(cc.FrappeStandIn):
	"""Adds the open site's transaction, `enqueue` and `get_attr` to the endpoint stand-in."""

	def __init__(self, user, roles):
		super().__init__(user, roles)
		self.local.site = SITE_A
		self.sites = {SITE_A: SiteTransaction(), SITE_B: SiteTransaction()}
		self.redis = {SITE_A: [], SITE_B: []}

	@property
	def db(self):
		return self.sites[self.local.site]

	def enqueue(self, method, *, queue="default", timeout=None, enqueue_after_commit=False, **kwargs):
		job = {"site": self.local.site, "method": method, "kwargs": kwargs}
		enqueue_call = partial(self.redis[self.local.site].append, job)
		if enqueue_after_commit:
			self.db.after_commit.add(enqueue_call)
			return None
		return enqueue_call()

	def get_attr(self, path):
		module_name, function = path.rsplit(".", 1)
		return getattr(importlib.import_module(module_name), function)

	def run_worker(self, site):
		"""Run the queued jobs of one site in order, as `execute_job` does. Return the job count."""
		ran = 0
		queue = self.redis[site]
		while queue:
			job = queue.pop(0)
			self.local.site = job["site"]
			try:
				self.get_attr(job["method"])(**job["kwargs"])
			except Exception:
				self.db.rollback(chain=True)
				raise
			self.db.commit(chain=True)
			ran += 1
		return ran


class TransactionCase(cc.WebhookCase):
	"""Site A has one subscription. The open request is site A's administrator."""

	company = "CC-P665 Example Co"

	def setUp(self):
		super().setUp()
		self.frappe = TransactionalFrappe("admin@cc-p665.example.invalid", self.roles)
		patcher = patch.dict("sys.modules", {"frappe": self.frappe})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.api = cc.load_endpoints()
		self.stores = {SITE_A: cc.MemoryStore(), SITE_B: cc.MemoryStore()}
		self._patch(webhooks, "FrappeEventStore", lambda: self.stores[self.frappe.local.site])
		self._patch(safe_fetch, "request", lambda *args, **kwargs: self.receiver(*args, **kwargs))
		self.created = self.subscribe(url="https://hooks.cc-p665.example.invalid/events", event=EVENT)
		self.frappe.db.commit()

	def _patch(self, target, name, replacement):
		patcher = patch.object(target, name, replacement)
		patcher.start()
		self.addCleanup(patcher.stop)

	def service(self):
		# The published entry point builds the real service of the open site.
		return REAL_SERVICE()

	def assert_site_b_untouched(self):
		self.assertEqual(self.frappe.redis[SITE_B], [])
		self.assertEqual(len(self.frappe.sites[SITE_B].after_commit), 0)
		self.assertEqual(self.stores[SITE_B].subscriptions, {})


class TestCommittedEventIsDeliveredOnce(TransactionCase):
	"""CC-P665-A: commit, then one temporary receiver error."""

	def test_temporary_failure_after_commit_is_redelivered_once_with_the_same_id(self):
		self.receiver = cc.Receiver(503, 204)
		body = b'{"order":"CCP665-A-0001","total":"42.10"}'

		delivery_ids = webhooks.publish_event(EVENT, self.company, body)

		# Before the commit nothing is queued and nothing is sent.
		self.assertEqual(len(delivery_ids), 1)
		self.assertEqual(self.frappe.redis[SITE_A], [])
		self.assertEqual(self.receiver.received, [])

		self.frappe.db.commit()
		self.assertEqual(len(self.frappe.redis[SITE_A]), 1)
		self.assertEqual(self.frappe.run_worker(SITE_A), 2)

		sent = self.receiver.received
		self.assertEqual(len(sent), 2)
		self.assertEqual([request["body"] for request in sent], [body, body])
		self.assertEqual({request["headers"]["webhook-id"] for request in sent}, set(delivery_ids))
		self.assertEqual(self.stores[SITE_A].undelivered, {})
		# The accepted delivery is not sent again.
		self.assertEqual(self.frappe.run_worker(SITE_A), 0)
		self.assertEqual(len(self.receiver.received), 2)
		self.assert_site_b_untouched()

	def test_other_users_cannot_add_a_receiver(self):
		self.frappe._roles = ["Employee"]
		with self.assertRaises(self.frappe.PermissionError):
			self.subscribe(url="https://other.cc-p665.example.invalid/events", event=EVENT)
		self.assertEqual(list(self.stores[SITE_A].subscriptions), [self.created["name"]])


class TestRolledBackEventIsNotSent(TransactionCase):
	"""CC-P665-B: the transaction that published the event rolls back."""

	def test_rollback_drops_the_event_before_any_job_or_request(self):
		self.receiver = cc.Receiver(204)
		dropped = b'{"order":"CCP665-B-0001","total":"13.00"}'

		webhooks.publish_event(EVENT, self.company, dropped)
		self.frappe.db.rollback()

		self.assertEqual(self.frappe.redis[SITE_A], [])
		# A later commit of the same request does not bring the dropped event back.
		self.frappe.db.commit()
		self.assertEqual(self.frappe.run_worker(SITE_A), 0)
		self.assertEqual(self.receiver.received, [])

		kept = b'{"order":"CCP665-B-0002","total":"14.00"}'
		webhooks.publish_event(EVENT, self.company, kept)
		self.frappe.db.commit()
		self.assertEqual(self.frappe.run_worker(SITE_A), 1)
		self.assertEqual([request["body"] for request in self.receiver.received], [kept])
		self.assert_site_b_untouched()


if __name__ == "__main__":
	import unittest

	unittest.main()
