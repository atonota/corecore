# SPDX-License-Identifier: MIT
"""CC-59: a module event reaches its listeners only after the record is committed.

The module's handler publishes the event while the transaction is open. The core keeps it in memory.
A commit hands it to each listener once. A rollback drops it.
Each test builds its own site, so the two examples share nothing.
The "etiket" and "rapor" modules live only in this test. The core gets no business model.
"""

from contextlib import ExitStack, nullcontext
from inspect import unwrap
from types import FunctionType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.utils import CallbackManager

from platform_core.api.app_modules import call, set_module_state
from platform_core.shell import app_modules

MODULE = "etiket"
LISTENER_APP = "rapor"
HANDLER = "etiket.api.add_tag"
LISTENER = "rapor.events.on_tag_added"


def _add_tag(record: str, tag: str):
	"""Body of the "add_tag" action. It writes the tag and publishes "tag_added"."""
	entry = {"record": record, "tag": tag}
	save(entry)  # noqa: F821 - bound per site below
	publish_module_event("tag_added", entry)  # noqa: F821 - bound per site below
	if tag == "yasak":
		# A check after the write fails. The request ends with a rollback.
		frappe.throw("This tag is not allowed.", frappe.ValidationError)  # noqa: F821
	return entry


class _Transaction:
	"""Stands in for the site database. It runs the callbacks in the same order as Frappe."""

	def __init__(self):
		self.after_commit = CallbackManager()
		self.after_rollback = CallbackManager()
		self.pending: list[dict] = []
		self.saved: list[dict] = []

	def commit(self):
		self.after_rollback.reset()
		self.saved.extend(self.pending)
		self.pending.clear()
		self.after_commit.run()

	def rollback(self):
		self.after_commit.reset()
		self.pending.clear()
		self.after_rollback.run()


class _Site:
	"""One isolated site. "etiket" publishes "tag_added". "rapor" listens to it."""

	def __init__(self):
		self.db = _Transaction()
		self.received: list = []
		# Each site keeps its own closed list and the roles of its signed-in member.
		self.conf = frappe._dict(closed_app_modules=[])
		self.roles = ["System Manager"]
		self.handler = self._module_function(MODULE, "api", _add_tag)

		def on_tag_added(event):
			# The listener reads the committed rows, so it sees the record the event names.
			self.received.append((event, list(self.db.saved)))

		on_tag_added.__module__ = "rapor.events"
		self.functions = {HANDLER: self.handler, LISTENER: on_tag_added}

	def _module_function(self, app: str, module: str, body):
		namespace = {
			"__name__": f"{app}.{module}",
			"__builtins__": __builtins__,
			"frappe": frappe,
			"save": self.db.pending.append,
			"publish_module_event": app_modules.publish_module_event,
		}
		function = FunctionType(body.__code__, namespace, body.__name__.lstrip("_"))
		function.__module__ = f"{app}.{module}"
		return function

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name == MODULE:
			return {"add_tag": [HANDLER]}
		if hook == "module_event_listeners" and app_name == LISTENER_APP:
			return {"etiket.tag_added": [LISTENER]}
		return {}

	def _enter_site(self, stack: ExitStack) -> None:
		enter = stack.enter_context
		enter(patch("platform_core.api.app_modules.require_session"))
		enter(patch.object(frappe.local, "db", self.db))
		enter(patch.object(frappe.local, "conf", self.conf))
		enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		enter(patch.object(frappe.local, "session", frappe._dict(user="member@example.com")))
		enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", MODULE, LISTENER_APP],
			)
		)
		enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
		enter(patch("platform_core.api.app_modules._", lambda message, **kw: message))
		enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))

	def set_listener_state(self, enabled: bool):
		"""One HTTP request to the module state entry. It closes or opens "rapor" on this site only."""

		def write(key, closed_list, validate=True):
			self.conf[key] = closed_list

		with ExitStack() as stack:
			self._enter_site(stack)
			enter = stack.enter_context
			enter(patch("frappe.get_roles", return_value=self.roles))
			enter(patch("platform_core.api.app_modules.require_capabilities"))
			enter(patch("platform_core.api.app_modules.market_gate", return_value=Mock()))
			enter(patch("platform_core.shell.app_modules.filelock", return_value=nullcontext()))
			enter(patch("platform_core.shell.app_modules.frappe.get_site_config", return_value=self.conf))
			enter(patch("platform_core.shell.app_modules.update_site_config", side_effect=write))
			response = unwrap(set_module_state)(module=LISTENER_APP, enabled=enabled)
			self.db.commit()
			return response

	def request(self, **kwargs):
		"""One HTTP request to the module call entry. Like Frappe, it commits or rolls back at the end."""
		with ExitStack() as stack:
			self._enter_site(stack)
			enter = stack.enter_context
			enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", {self.handler: ["POST"]}))
			enter(patch.object(frappe, "whitelisted", [self.handler]))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__
				)
			)
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			try:
				response = unwrap(call)(**kwargs)
			except Exception:
				self.db.rollback()
				raise
			# The listener has nothing while the transaction is open.
			self.received_before_commit = list(self.received)
			self.db.commit()
			return response


class TestModuleEventAfterCommit(TestCase):
	def test_cc_59_a_committed_create_gives_the_listener_one_event(self):
		"""CC-59-A: a committed create gives the listener exactly one event."""
		site = _Site()

		site.request(module=MODULE, action="add_tag", params={"record": "NOTE-0001", "tag": "acil"})

		self.assertEqual(site.received_before_commit, [])
		self.assertEqual(len(site.received), 1)
		event, saved_rows = site.received[0]
		self.assertIsInstance(event, app_modules.ModuleEvent)
		self.assertEqual((event.module, event.name, event.key), (MODULE, "tag_added", "etiket.tag_added"))
		self.assertEqual(dict(event.payload), {"record": "NOTE-0001", "tag": "acil"})
		with self.assertRaises(TypeError):
			event.payload["tag"] = "changed"
		# The record was already committed when the listener ran.
		self.assertEqual(saved_rows, [{"record": "NOTE-0001", "tag": "acil"}])
		# A later commit does not send the same event again.
		site.db.commit()
		self.assertEqual(len(site.received), 1)

	def test_cc_59_b_rolled_back_record_sends_no_event(self):
		"""CC-59-B: the record is rolled back, so no event reaches the listener."""
		site = _Site()

		with self.assertRaises(frappe.ValidationError):
			site.request(module=MODULE, action="add_tag", params={"record": "NOTE-0002", "tag": "yasak"})

		self.assertEqual(site.db.saved, [])
		self.assertEqual(site.received, [])
		# The next commit of the same connection does not bring the dropped event back.
		site.db.commit()
		self.assertEqual(site.received, [])


class TestModuleEventAfterReopen(TestCase):
	"""CC-P470: closing and opening the listener module on one site does not replay or double an event."""

	def _tag(self, site: _Site, record: str):
		site.request(module=MODULE, action="add_tag", params={"record": record, "tag": "acil"})

	def test_cc_p470_a_closed_listener_gets_no_event(self):
		"""CC-P470-A: a site that closed "rapor" keeps the record but gives "rapor" no event."""
		closed_site, open_site = _Site(), _Site()
		# A member without the System Manager role cannot close the module on the other site.
		open_site.roles = ["Employee"]
		with self.assertRaises(frappe.PermissionError):
			open_site.set_listener_state(False)
		self.assertEqual(open_site.conf.closed_app_modules, [])

		closed_site.set_listener_state(False)
		self._tag(closed_site, "NOTE-0101")
		self._tag(open_site, "NOTE-0201")

		self.assertEqual(closed_site.conf.closed_app_modules, [LISTENER_APP])
		self.assertEqual(closed_site.db.saved, [{"record": "NOTE-0101", "tag": "acil"}])
		self.assertEqual(closed_site.received, [])
		self.assertEqual([dict(event.payload)["record"] for event, _rows in open_site.received], ["NOTE-0201"])

	def test_cc_p470_b_reopened_listener_does_not_get_an_event_twice(self):
		"""CC-P470-B: after "rapor" opens again, the event from the closed time does not come back.
		The next event arrives exactly once."""
		site = _Site()
		site.set_listener_state(False)
		self._tag(site, "NOTE-0301")

		site.set_listener_state(True)
		site.db.commit()
		self.assertEqual(site.conf.closed_app_modules, [])
		self.assertEqual(site.received, [])

		self._tag(site, "NOTE-0302")
		site.db.commit()

		self.assertEqual([dict(event.payload)["record"] for event, _rows in site.received], ["NOTE-0302"])
		# The committed rows hold both records, so only the event was skipped while "rapor" was closed.
		self.assertEqual([row["record"] for row in site.received[0][1]], ["NOTE-0301", "NOTE-0302"])


class TestModuleEventRules(TestCase):
	def _bus(self, apps, hooks, functions, closed=()):
		db = _Transaction()
		stack = ExitStack()
		enter = stack.enter_context
		enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		enter(patch.object(frappe.local, "conf", frappe._dict(closed_app_modules=list(closed))))
		enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
		enter(patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=apps))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, app_name=None: hooks.get(app_name, {}),
			)
		)
		enter(patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=functions.__getitem__))
		self.addCleanup(stack.close)
		return db, app_modules.ModuleEventBus(db)

	def test_closed_module_and_foreign_path_get_no_event(self):
		calls = []

		def listener(event):
			calls.append(event.key)

		listener.__module__ = "rapor.events"
		hooks = {
			"rapor": {"etiket.tag_added": ["rapor.events.on_tag", "baska.events.on_tag"]},
			"arsiv": {"etiket.tag_added": "arsiv.events.on_tag"},
		}
		functions = {"rapor.events.on_tag": listener, "arsiv.events.on_tag": listener}
		db, bus = self._bus(["frappe", "etiket", "rapor", "arsiv"], hooks, functions, closed=["arsiv"])

		bus.publish(app_modules.ModuleEvent("etiket", "tag_added", {}))
		db.commit()

		self.assertEqual(calls, ["etiket.tag_added"])

	def test_failing_listener_does_not_stop_the_next_one(self):
		calls = []

		def broken(event):
			raise RuntimeError("listener failed")

		def working(event):
			calls.append(event.key)

		broken.__module__ = "rapor.events"
		working.__module__ = "arsiv.events"
		hooks = {
			"rapor": {"etiket.tag_added": "rapor.events.broken"},
			"arsiv": {"etiket.tag_added": "arsiv.events.working"},
		}
		functions = {"rapor.events.broken": broken, "arsiv.events.working": working}
		db, bus = self._bus(["frappe", "etiket", "rapor", "arsiv"], hooks, functions)

		with patch("platform_core.shell.app_modules.frappe.log_error") as log_error:
			bus.publish(app_modules.ModuleEvent("etiket", "tag_added", {}))
			db.commit()

		self.assertEqual(calls, ["etiket.tag_added"])
		log_error.assert_called_once()

	def test_event_rejects_a_bad_name_or_data(self):
		for name, payload in (("Tag Added", {}), ("", {}), ("tag_added", ["x"]), ("tag_added", {1: "x"})):
			with (
				self.subTest(name=name, payload=payload),
				patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
				patch("platform_core.shell.app_modules._", lambda message, **kw: message),
				self.assertRaises(frappe.ValidationError),
			):
				app_modules.ModuleEvent("etiket", name, payload)

	def test_core_code_cannot_publish_as_a_module(self):
		with (
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch("platform_core.shell.app_modules._", lambda message, **kw: message),
			self.assertRaises(frappe.PermissionError),
		):
			app_modules.publish_module_event("tag_added", {})
