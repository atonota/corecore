# SPDX-License-Identifier: MIT
"""CC-P241: stored event subscriptions, background delivery and stored undelivered notifications.

Expected behaviour comes from task CC-P241 and `contracts/platform_core-webhooks.openapi.yaml`:

- CC-P241-A: the receiver always fails. After three tries the notification is stored.
- CC-P241-B: a stored notification is sent again by hand. The receiver gets it exactly once.
- CC-P241-C: a subscription to an internal network address is refused by the server.

The tests call the HTTP endpoints of `platform_core.api.webhooks` and the published entry point
`platform_core.sdk.webhooks.publish_event`, as a client and a module do. The site is a stand-in:

- the database is an in-memory store with the same methods as the Frappe store,
- the job queue records jobs, and the test runs them like a worker does,
- the receiver is a local function. No request leaves the machine,
- DNS answers are local test values.

Every case has its own store, queue, receiver and fictional company.
"""

import base64
import datetime
import hashlib
import hmac
import importlib
import importlib.util
import itertools
import socket
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from platform_core.access import panel_reports
from platform_core.net.safe_fetch import FetchError
from platform_core.sdk import webhooks

# A public test answer. It is built here, so the repository holds no literal public address.
PUBLIC_ADDRESS = ".".join(["93", "184", "215", "14"])
API_FILE = Path(__file__).resolve().parents[1] / "api" / "webhooks.py"


def load_endpoints():
	"""Load the endpoint file as the site does, with the `frappe` module that is open now.

	The package `platform_core.api` loads every identity endpoint on import, so only this file is loaded.
	"""
	spec = importlib.util.spec_from_file_location("platform_core.api.webhooks", API_FILE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def dns_answer(address):
	"""A local stand-in for `socket.getaddrinfo` that answers every name with one address."""

	def resolve(host, port, *args, **kwargs):
		return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))]

	return resolve


class MemoryStore:
	"""The methods of `webhooks.FrappeEventStore`, kept in memory for one test case."""

	def __init__(self):
		self.subscriptions = {}
		self.undelivered = {}
		self.queued_at = {}
		self._numbers = itertools.count(1)

	def add_subscription(self, event, company, url, secret):
		name = f"SUB-{next(self._numbers)}"
		self.subscriptions[name] = {
			"name": name,
			"event": event,
			"company": company,
			"url": url,
			"signing_key": secret,
			"enabled": True,
		}
		return name

	def subscription(self, name):
		row = self.subscriptions.get(name)
		if row is None:
			return None
		return webhooks.StoredSubscription(
			row["name"], row["event"], row["company"], row["url"], row["signing_key"], row["enabled"]
		)

	def matching_subscriptions(self, event, company):
		return [
			self.subscription(name)
			for name, row in self.subscriptions.items()
			if row["enabled"] and row["event"] == event and row["company"] == company
		]

	def add_undelivered(self, record):
		name = f"UND-{next(self._numbers)}"
		self.undelivered[name] = {**record, "name": name}
		return name

	def undelivered_event(self, name):
		row = self.undelivered.get(name)
		return None if row is None else webhooks.UndeliveredEvent(**row)

	def claim_undelivered(self, name, now):
		row = self.undelivered.get(name)
		if row is None:
			return None
		if not webhooks.may_claim(row["status"], self.queued_at.get(name), now):
			return False
		row["status"] = webhooks.QUEUED
		self.queued_at[name] = now
		return True

	def finish_undelivered(self, name, status, last_status, attempts):
		self.undelivered[name].update(status=status, last_status=last_status, attempts=attempts)


class RecordedQueue:
	"""Records queued jobs. `run_all` runs them in order, as a worker of the same site does."""

	def __init__(self):
		self.jobs = []

	def __call__(self, method, **kwargs):
		self.jobs.append((method, kwargs))

	def run_all(self):
		ran = 0
		while self.jobs:
			method, kwargs = self.jobs.pop(0)
			module_name, function = method.rsplit(".", 1)
			getattr(importlib.import_module(module_name), function)(**kwargs)
			ran += 1
		return ran


class Receiver:
	"""The receiving server. It answers with the next status and keeps every request it gets."""

	def __init__(self, *statuses):
		self.statuses = list(statuses)
		self.received = []

	def __call__(self, method, url, *, body, headers):
		self.received.append({"method": method, "url": url, "body": body, "headers": headers})
		status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
		if status is None:
			raise FetchError("Request failed")
		return types.SimpleNamespace(status_code=status)


class Clock:
	"""A local clock that the test moves forward."""

	def __init__(self):
		self.now = datetime.datetime(2026, 12, 26, 13, 0, 0)

	def __call__(self):
		return self.now


class DeniedError(Exception):
	"""Stands in for `frappe.PermissionError`."""

	http_status_code = 403


class FrappeStandIn(types.ModuleType):
	"""The parts of the `frappe` module that the endpoints read."""

	class ValidationError(Exception):
		http_status_code = 417

	class DoesNotExistError(ValidationError):
		http_status_code = 404

	def __init__(self, user, roles):
		super().__init__("frappe")
		self.PermissionError = DeniedError
		# The endpoints call `frappe._` for every message.
		vars(self)["_"] = self.translate
		self.session = types.SimpleNamespace(user=user)
		self.local = types.SimpleNamespace(site="cc-p241.localhost")
		self._roles = list(roles)
		# The "Company" user permissions and the user default companies, as Frappe keeps them.
		self.company_permissions = {}
		self.default_companies = {}
		self.defaults = types.SimpleNamespace(get_user_default=self.get_user_default)
		self.permissions_module = types.ModuleType("frappe.permissions")
		self.permissions_module.get_user_permissions = self.get_user_permissions

	def get_user_permissions(self, user=None):
		return {"Company": [{"doc": name} for name in self.company_permissions.get(user, [])]}

	def get_user_default(self, key, user=None):
		return self.default_companies.get(user) if key == "Company" else None

	def whitelist(self, methods=None, **unused_options):
		def mark(function):
			function.allowed_methods = methods
			return function

		return mark

	def get_roles(self, user=None):
		return list(self._roles)

	def translate(self, text, *unused_args, **unused_kwargs):
		return text

	def throw(self, message, exc=None, *unused_args, **unused_kwargs):
		raise (exc or self.ValidationError)(message)


class WebhookCase(unittest.TestCase):
	"""One site with its own store, queue and receiver. The caller is an administrator of `company`."""

	company = "CC-P241 Example Co"
	roles = ("Tenant Admin",)

	def setUp(self):
		self.store = MemoryStore()
		self.queue = RecordedQueue()
		self.receiver = Receiver(200)
		self.clock = Clock()
		stack = ExitStack()
		self.addCleanup(stack.close)
		stack.enter_context(patch.object(socket, "getaddrinfo", dns_answer(PUBLIC_ADDRESS)))
		stack.enter_context(patch.object(webhooks, "for_current_site", self.service))
		self.use_frappe(FrappeStandIn("admin@cc-p241.example.invalid", self.roles))

	def use_frappe(self, stand_in):
		"""Open the stand-in as the `frappe` module. Its user belongs to `company` and loads the endpoints."""
		self.frappe = stand_in
		stand_in.company_permissions[stand_in.session.user] = [self.company]
		modules = {"frappe": stand_in, "frappe.permissions": stand_in.permissions_module}
		for patcher in (patch.dict(sys.modules, modules), patch.object(panel_reports, "frappe", stand_in)):
			patcher.start()
			self.addCleanup(patcher.stop)
		self.api = load_endpoints()

	def service(self):
		return webhooks.EventDelivery(self.store, queue=self.queue, request=self.receiver, clock=self.clock)

	def subscribe(self, url="https://hooks.cc-p241.example.invalid/events", event="order.created"):
		return self.api.create_event_subscription(event=event, company=self.company, url=url)


class TestFailingReceiverStoresNotification(WebhookCase):
	"""CC-P241-A: the receiver always answers 500."""

	def test_three_failed_tries_store_the_notification(self):
		self.receiver = Receiver(500)
		created = self.subscribe()
		body = b'{"order":"CCP241-A-0001","total":"125.40"}'

		delivery_ids = webhooks.publish_event("order.created", self.company, body)

		# Publishing only queues the job. The request does not wait for the receiver.
		self.assertEqual(len(delivery_ids), 1)
		self.assertEqual(self.receiver.received, [])
		self.assertEqual([job[0] for job in self.queue.jobs], [webhooks.DELIVERY_JOB])

		with patch("time.sleep", side_effect=AssertionError("a delivery must not sleep")):
			self.assertEqual(self.queue.run_all(), 3)

		self.assertEqual(len(self.receiver.received), 3)
		self.assertEqual({r["headers"]["webhook-id"] for r in self.receiver.received}, set(delivery_ids))
		self.assertEqual(len(self.store.undelivered), 1)
		stored = next(iter(self.store.undelivered.values()))
		self.assertEqual(stored["subscription"], created["name"])
		self.assertEqual(stored["delivery_id"], delivery_ids[0])
		self.assertEqual(stored["body"], body.decode())
		self.assertEqual(stored["attempts"], 3)
		self.assertEqual(stored["last_status"], 500)
		self.assertEqual(stored["status"], webhooks.PENDING)

	def test_unreachable_receiver_is_stored_without_a_status(self):
		self.receiver = Receiver(None)
		self.subscribe()
		webhooks.publish_event("order.created", self.company, b'{"order":"CCP241-A-0002"}')

		self.assertEqual(self.queue.run_all(), 3)

		stored = next(iter(self.store.undelivered.values()))
		self.assertEqual((stored["attempts"], stored["last_status"]), (3, 0))

	def test_success_on_the_second_try_stores_nothing(self):
		self.receiver = Receiver(503, 204)
		self.subscribe()
		webhooks.publish_event("order.created", self.company, b'{"order":"CCP241-A-0003"}')

		self.assertEqual(self.queue.run_all(), 2)
		self.assertEqual(self.store.undelivered, {})

	def test_only_subscriptions_of_the_event_and_company_get_a_job(self):
		self.subscribe(event="order.created")
		self.subscribe(event="order.cancelled")
		self.assertEqual(len(webhooks.publish_event("order.created", self.company, b"{}")), 1)
		self.assertEqual(webhooks.publish_event("order.created", "CC-P241 Other Co", b"{}"), [])


class TestManualRedelivery(WebhookCase):
	"""CC-P241-B: a stored notification is sent again by hand."""

	def store_failed_notification(self, body):
		self.receiver = Receiver(500)
		created = self.subscribe()
		webhooks.publish_event("order.created", self.company, body)
		self.queue.run_all()
		self.assertEqual(len(self.store.undelivered), 1)
		return created, next(iter(self.store.undelivered))

	def test_receiver_gets_the_redelivered_notification_once(self):
		body = b'{"order":"CCP241-B-0001","total":"88.00"}'
		created, name = self.store_failed_notification(body)
		self.receiver = Receiver(200)

		answer = self.api.redeliver_undelivered_event(name=name)
		self.assertEqual(answer, {"name": name, "status": webhooks.QUEUED})
		# A second click before the job runs queues nothing.
		with self.assertRaises(self.api.AlreadyQueuedError):
			self.api.redeliver_undelivered_event(name=name)

		self.assertEqual(self.queue.run_all(), 1)
		with self.assertRaises(self.api.AlreadyQueuedError):
			self.api.redeliver_undelivered_event(name=name)
		self.queue.run_all()

		self.assertEqual(len(self.receiver.received), 1)
		delivered = self.receiver.received[0]
		self.assertEqual(delivered["body"], body)
		self.assertEqual(delivered["url"], "https://hooks.cc-p241.example.invalid/events")
		stored = self.store.undelivered[name]
		self.assertEqual(delivered["headers"]["webhook-id"], stored["delivery_id"])
		self.assertEqual(stored["status"], webhooks.REDELIVERED)
		self.assertEqual(stored["attempts"], 4)

		# The receiver checks the signature with the secret it was given once.
		key = base64.b64decode(created["secret"].removeprefix("whsec_"))
		headers = delivered["headers"]
		signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
		expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
		self.assertEqual(headers["webhook-signature"], f"v1,{expected}")

	def test_failed_redelivery_can_be_tried_again(self):
		name = self.store_failed_notification(b'{"order":"CCP241-B-0002"}')[1]
		self.receiver = Receiver(502)
		self.api.redeliver_undelivered_event(name=name)
		self.queue.run_all()
		self.assertEqual(self.store.undelivered[name]["status"], webhooks.PENDING)

		self.receiver = Receiver(200)
		self.api.redeliver_undelivered_event(name=name)
		self.queue.run_all()
		self.assertEqual(self.store.undelivered[name]["status"], webhooks.REDELIVERED)
		self.assertEqual(len(self.receiver.received), 1)

	def test_a_crashed_redelivery_job_frees_the_record(self):
		name = self.store_failed_notification(b'{"order":"CCP241-B-0003"}')[1]
		subscription = self.store.undelivered[name]["subscription"]
		self.store.subscriptions[subscription]["signing_key"] = "whsec_not base64"
		self.api.redeliver_undelivered_event(name=name)
		with self.assertRaises(ValueError):
			self.queue.run_all()
		self.assertEqual(self.store.undelivered[name]["status"], webhooks.PENDING)

	def test_a_lost_redelivery_job_can_be_queued_again_after_the_timeout(self):
		name = self.store_failed_notification(b'{"order":"CCP241-B-0004"}')[1]
		self.receiver = Receiver(200)
		self.api.redeliver_undelivered_event(name=name)
		self.queue.jobs.clear()  # The worker lost the job.

		self.clock.now += webhooks.REDELIVERY_CLAIM_TIMEOUT - datetime.timedelta(seconds=1)
		with self.assertRaises(self.api.AlreadyQueuedError):
			self.api.redeliver_undelivered_event(name=name)
		self.clock.now += datetime.timedelta(seconds=1)
		self.api.redeliver_undelivered_event(name=name)
		self.queue.run_all()
		self.assertEqual(len(self.receiver.received), 1)
		self.assertEqual(self.store.undelivered[name]["status"], webhooks.REDELIVERED)

	def test_unknown_notification_is_not_found(self):
		with self.assertRaises(self.frappe.DoesNotExistError):
			self.api.redeliver_undelivered_event(name="UND-404")
		self.assertEqual(self.queue.jobs, [])


class TestInternalAddressIsRefused(WebhookCase):
	"""CC-P241-C: a subscription to an internal network address is refused."""

	def test_private_ip_address_is_refused(self):
		for url in (
			"https://10.24.1.7/hooks",
			"https://127.0.0.1/hooks",
			"https://169.254.169.254/latest/meta-data",
			"https://[fd00::7]/hooks",
			"http://hooks.cc-p241.example.invalid/events",
		):
			with self.subTest(url=url), self.assertRaises(self.frappe.ValidationError):
				self.subscribe(url=url)
		self.assertEqual(self.store.subscriptions, {})

	def test_host_name_that_resolves_to_an_internal_address_is_refused(self):
		with patch.object(socket, "getaddrinfo", dns_answer("192.168.40.12")):
			with self.assertRaises(self.frappe.ValidationError):
				self.subscribe(url="https://intranet.cc-p241.example.invalid/hooks")
		self.assertEqual(self.store.subscriptions, {})

	def test_public_address_is_stored_with_a_secret_shown_once(self):
		created = self.subscribe()
		self.assertEqual(list(self.store.subscriptions), [created["name"]])
		self.assertRegex(created["secret"], r"^whsec_[A-Za-z0-9+/]+=*$")
		self.assertGreaterEqual(len(base64.b64decode(created["secret"].removeprefix("whsec_"))), 32)


class TestOnlyAdministratorsManageSubscriptions(WebhookCase):
	roles = ("Employee",)

	def test_other_users_are_refused(self):
		with self.assertRaises(self.frappe.PermissionError):
			self.subscribe()
		with self.assertRaises(self.frappe.PermissionError):
			self.api.redeliver_undelivered_event(name="UND-1")
		self.assertEqual((self.store.subscriptions, self.queue.jobs), ({}, []))


if __name__ == "__main__":
	unittest.main()
