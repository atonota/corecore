# SPDX-License-Identifier: MIT
"""CC-60: a queued job of a closed module does not run.

A module queues a job through the core. The job record keeps the module id.
The worker reads the module state again right before the job starts.
Each test builds its own site, queue and records, so the two examples share nothing.
The "etiket" module and its functions live only in this test. The core gets no business model.
"""

import inspect
from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import background_jobs

from platform_core import hooks as core_hooks
from platform_core.api.app_modules import call, set_module_state
from platform_core.shell import app_modules

MODULE = "etiket"
SITE = "cc60.example"
REAL_GET_ATTR = frappe.get_attr
REAL_ENQUEUE = frappe.enqueue


class _Site:
	"""One isolated test site with its own config, queue and tag records."""

	def __init__(self, tags: list[dict] | None = None):
		self.config = frappe._dict()
		self.tags: list[dict] = list(tags or [])
		self.handler_calls: list[dict] = []
		self.queue: list[dict] = []
		self.started: list[str] = []
		site = self

		def add_tag(record: str, tag: str):
			site.handler_calls.append({"record": record, "tag": tag})
			entry = {"record": record, "tag": tag}
			site.tags.append(entry)
			return entry

		def queue_tag(record: str, tag: str):
			"""Module code: queue the add_tag action through the core."""
			command = app_modules.ModuleCommand(MODULE, "add_tag", {"record": record, "tag": tag})
			return app_modules.LocalModuleDispatcher(app_modules.MonotonicClock()).enqueue(command)

		def queue_direct(record: str):
			"""Module code: queue its own function directly with frappe.enqueue."""
			frappe.enqueue("etiket.jobs.tag_later", record=record)
			return {"queued": record}

		def tag_later(record: str):
			site.handler_calls.append({"record": record, "tag": "later"})
			site.tags.append({"record": record, "tag": "later"})

		for function, module in (
			(add_tag, "etiket.api"),
			(queue_tag, "etiket.api"),
			(queue_direct, "etiket.api"),
			(tag_later, "etiket.jobs"),
		):
			function.__module__ = module
		self.functions = {
			"etiket.api.add_tag": add_tag,
			"etiket.api.queue_tag": queue_tag,
			"etiket.api.queue_direct": queue_direct,
			"etiket.jobs.tag_later": tag_later,
		}
		self.whitelisted = [add_tag, queue_tag, queue_direct]
		self.allowed_methods = {function: ["POST"] for function in self.whitelisted}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name == MODULE:
			return {
				"add_tag": ["etiket.api.add_tag"],
				"queue_tag": ["etiket.api.queue_tag"],
				"queue_direct": ["etiket.api.queue_direct"],
			}
		if hook == "before_job" and app_name is None:
			# The core's real registration. Only the CC-60 entry runs here.
			return [entry for entry in core_hooks.before_job if ".app_modules." in entry]
		return [] if app_name is None else {}

	def get_attr(self, path: str):
		return self.functions[path] if path in self.functions else REAL_GET_ATTR(path)

	def enqueue(self, method, **kwargs):
		"""Stands in for Redis. The arguments must also fit the real frappe.enqueue."""
		inspect.signature(REAL_ENQUEUE).bind(method, **kwargs)
		options = {"queue", "timeout", "event", "is_async", "job_name", "now", "enqueue_after_commit"}
		options |= {"on_success", "on_failure", "at_front", "job_id", "deduplicate", "at_front_when_starved"}
		self.queue.append(
			{
				"method": method,
				"job_name": kwargs.get("job_name") or method,
				"kwargs": {name: argument for name, argument in kwargs.items() if name not in options},
			}
		)

	def get_site_config(self, *args, **kwargs):
		return frappe._dict(self.config)

	def update_site_config(self, key, config_value, *args, **kwargs):
		self.config[key] = config_value

	def _context(self, stack: ExitStack, user: str) -> None:
		enter = stack.enter_context
		enter(patch("platform_core.api.app_modules.require_session"))
		enter(patch.object(frappe.local, "conf", self.config))
		enter(patch.object(frappe.local, "site", SITE))
		enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		enter(patch.object(frappe.local, "session", frappe._dict(user=user)))
		enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
		enter(patch.object(frappe.local, "db", MagicMock()))
		enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
		enter(patch.object(frappe, "whitelisted", self.whitelisted))
		enter(patch.object(frappe, "get_hooks", side_effect=self.hooks))
		enter(patch.object(frappe, "get_attr", side_effect=self.get_attr))
		enter(patch.object(frappe, "enqueue", side_effect=self.enqueue))
		enter(patch.object(frappe, "only_for", lambda *args, **kwargs: None))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", MODULE],
			)
		)
		enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
		enter(patch("platform_core.api.app_modules._", lambda message, **kw: message))
		enter(
			patch("platform_core.shell.app_modules.frappe.get_site_config", side_effect=self.get_site_config)
		)
		enter(
			patch("platform_core.shell.app_modules.update_site_config", side_effect=self.update_site_config)
		)
		enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
		enter(patch.object(frappe, "call", wraps=frappe.call))

	def request(self, endpoint, user: str = "member@example.com", **kwargs):
		"""One HTTP request to a module endpoint of this site."""
		with ExitStack() as stack:
			self._context(stack, user)
			return unwrap(endpoint)(**kwargs)

	def closed(self) -> list[str]:
		"""Read the module state of this site."""
		return list(self.config.get(app_modules.CLOSED_KEY) or [])

	def work(self) -> list:
		"""The worker takes each queued job once and runs it with Frappe's own job runner."""
		results = []
		with ExitStack() as stack:
			self._context(stack, "member@example.com")
			while self.queue:
				job = self.queue.pop(0)
				self.started.append(job["job_name"])
				try:
					results.append(
						background_jobs.execute_job(
							SITE, job["method"], None, job["job_name"], job["kwargs"], is_async=False
						)
					)
				except frappe.PermissionError as error:
					results.append(error)
		return results


class TestClosedModuleJobs(TestCase):
	def test_cc_60_a_pending_job_of_an_open_module_starts_once(self):
		"""CC-60-A: the pending job of an open module starts exactly once."""
		site = _Site()

		queued = site.request(
			call, module=MODULE, action="queue_tag", params={"record": "NOTE-0001", "tag": "acil"}
		)

		self.assertEqual(queued, {"module": MODULE, "action": "add_tag", "status": "queued"})
		# The job record keeps the module id.
		self.assertEqual(len(site.queue), 1)
		self.assertEqual(site.queue[0]["kwargs"]["module"], MODULE)
		self.assertEqual(site.queue[0]["kwargs"]["action"], "add_tag")
		self.assertEqual(site.handler_calls, [])
		# The state is read before the worker runs.
		self.assertEqual(site.closed(), [])

		results = site.work()
		site.work()

		self.assertEqual(results, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(len(site.started), 1)
		self.assertEqual(site.handler_calls, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.tags, [{"record": "NOTE-0001", "tag": "acil"}])

	def test_cc_60_b_job_queued_before_the_module_closed_leaves_user_data(self):
		"""CC-60-B: the module closes while its jobs wait. The jobs do not touch user data."""
		existing = [{"record": "NOTE-0002", "tag": "eski"}]
		site = _Site(tags=existing)
		site.request(call, module=MODULE, action="queue_tag", params={"record": "NOTE-0002", "tag": "yeni"})
		site.request(call, module=MODULE, action="queue_direct", params={"record": "NOTE-0002"})
		self.assertEqual([job["kwargs"].get("module") for job in site.queue], [MODULE, None])

		closed = site.request(set_module_state, user="admin@example.com", module=MODULE, enabled=0)

		self.assertEqual(closed, {"module": MODULE, "enabled": False})
		self.assertEqual(site.closed(), [MODULE])

		results = site.work()

		self.assertEqual(results[0], {"module": MODULE, "action": "add_tag", "status": "skipped"})
		self.assertIsInstance(results[1], frappe.PermissionError)
		self.assertEqual(site.handler_calls, [])
		self.assertEqual(site.tags, existing)
		self.assertEqual(site.queue, [])

	def test_a_closed_module_cannot_queue_a_new_job(self):
		site = _Site()
		site.config[app_modules.CLOSED_KEY] = [MODULE]
		with ExitStack() as stack:
			site._context(stack, "member@example.com")
			with self.assertRaises(frappe.PermissionError):
				app_modules.LocalModuleDispatcher(app_modules.MonotonicClock()).enqueue(
					app_modules.ModuleCommand(MODULE, "add_tag", {"record": "NOTE-0003", "tag": "x"})
				)
		self.assertEqual(site.queue, [])

	def test_a_job_of_another_open_app_still_runs(self):
		site = _Site()
		site.config[app_modules.CLOSED_KEY] = [MODULE]
		with ExitStack() as stack:
			site._context(stack, "member@example.com")
			self.assertIsNone(app_modules.refuse_closed_module_job(method="frappe.utils.now", kwargs={}))
			self.assertIsNone(app_modules.refuse_closed_module_job(method=None, kwargs=None))
			with self.assertRaises(frappe.PermissionError):
				app_modules.refuse_closed_module_job(method="etiket.jobs.tag_later", kwargs={})
