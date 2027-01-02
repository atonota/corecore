# SPDX-License-Identifier: MIT
"""CC-66: every module call has its own time budget.

The call entry measures each module action with a monotonic clock. A late answer is not returned.
A late module does not use up the time of another module, because each call starts its own budget.
Each test builds its own site, so the two examples share nothing.
The "etiket" and "rapor" modules live only in this test. The core gets no business model.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call, call_action
from platform_core.shell import app_modules


class _Clock:
	"""A test clock. Time moves only when a handler says so."""

	def __init__(self):
		self.now = 1000.0

	def seconds(self) -> float:
		return self.now

	def advance(self, seconds: float) -> None:
		self.now += seconds


class _Cache:
	"""The site cache of one test site, with expiry on the test clock. No state leaks between tests."""

	def __init__(self, clock):
		self.clock = clock
		self.values = {}

	def get_value(self, key):
		stored, until = self.values.get(key, (None, None))
		if until is not None and self.clock.seconds() >= until:
			self.values.pop(key, None)
			return None
		return stored

	def set_value(self, key, stored, expires_in_sec=None):
		until = None if expires_in_sec is None else self.clock.seconds() + expires_in_sec
		self.values[key] = (stored, until)

	def delete_value(self, key):
		self.values.pop(key, None)


class _Site:
	"""One isolated test site with two modules.

	"etiket" reads tags from local records. "rapor" builds a report and may run long.
	"""

	def __init__(self, budgets: dict[str, dict[str, int]] | None = None):
		self.clock = _Clock()
		self.cache = _Cache(self.clock)
		self.budgets = budgets or {}
		self.tags = [{"record": "NOTE-0001", "tag": "acil"}]
		self.handler_calls: list[str] = []
		self.read_seconds = 0.02
		self.report_seconds = 0.0

		def list_tags(record: str):
			self.handler_calls.append("etiket.list_tags")
			self.clock.advance(self.read_seconds)
			return [entry for entry in self.tags if entry["record"] == record]

		def build_report():
			self.handler_calls.append("rapor.build_report")
			self.clock.advance(self.report_seconds)
			return {"rows": 3}

		list_tags.__module__ = "etiket.api"
		build_report.__module__ = "rapor.api"
		self.functions = {"etiket.api.list_tags": list_tags, "rapor.api.build_report": build_report}
		self.whitelisted = [list_tags, build_report]
		self.allowed_methods = {list_tags: ["POST"], build_report: ["POST"]}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions":
			return {
				"etiket": {"list_tags": ["etiket.api.list_tags"]},
				"rapor": {"build_report": ["rapor.api.build_report"]},
			}.get(app_name, {})
		if hook == app_modules.TIME_BUDGET_HOOK:
			return self.budgets.get(app_name, {})
		return {}

	def request(self, **kwargs):
		"""One HTTP request to the module call entry of this site."""
		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session"))
			enter(patch.object(frappe.local, "conf", frappe._dict()))
			enter(patch.object(frappe, "cache", self.cache, create=True))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			enter(patch.object(frappe.local, "session", frappe._dict(user="member@example.com")))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
			enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
			enter(patch.object(frappe, "whitelisted", self.whitelisted))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_installed_apps",
					return_value=["frappe", "platform_core", "etiket", "rapor"],
				)
			)
			enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.api.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__
				)
			)
			enter(
				patch("platform_core.shell.app_modules.frappe.get_site_config", return_value=frappe._dict())
			)
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			# The production clock is replaced, so the test does not depend on the machine's speed.
			enter(patch.object(app_modules.MonotonicClock, "seconds", lambda clock: self.clock.seconds()))
			return unwrap(call)(**kwargs)


class TestModuleTimeBudget(TestCase):
	def test_cc_66_a_local_read_of_20_ms_finishes_within_budget(self):
		"""CC-66-A: a local read of 20 milliseconds finishes within its budget."""
		site = _Site(budgets={"etiket": {"list_tags": 50}})
		site.read_seconds = 0.02

		tags = site.request(module="etiket", action="list_tags", params={"record": "NOTE-0001"})

		self.assertEqual(tags, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.handler_calls, ["etiket.list_tags"])
		self.assertEqual(app_modules.time_budget_seconds("etiket", "list_tags", site.hooks), 0.05)

	def test_cc_66_b_late_answer_is_dropped_and_other_module_keeps_its_time(self):
		"""CC-66-B: an answer over the budget is not used. Another module's time is not used up."""
		site = _Site(budgets={"rapor": {"build_report": 100}})
		site.report_seconds = 0.5

		with self.assertRaises(app_modules.ModuleTimeBudgetExceeded) as raised:
			site.request(module="rapor", action="build_report")

		self.assertEqual(raised.exception.http_status_code, 504)
		self.assertEqual(site.handler_calls, ["rapor.build_report"])

		# "etiket" gets the default budget of its own. It runs 1.5 seconds after "rapor" used 0.5 seconds.
		# One shared budget of 2 seconds would refuse this answer. A separate budget accepts it.
		site.read_seconds = 1.5
		tags = site.request(module="etiket", action="list_tags", params={"record": "NOTE-0001"})

		self.assertEqual(tags, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.handler_calls, ["rapor.build_report", "etiket.list_tags"])

	def test_nested_module_call_has_its_own_budget(self):
		"""A module that calls another module does not pass its late time to the inner call."""
		site = _Site(budgets={"rapor": {"build_report": 100}, "etiket": {"list_tags": 50}})
		inner_results = []

		def build_report():
			site.handler_calls.append("rapor.build_report")
			site.clock.advance(0.5)
			command = app_modules.ModuleCommand("etiket", "list_tags", {"record": "NOTE-0001"})
			inner_results.append(
				app_modules.LocalModuleDispatcher(app_modules.MonotonicClock()).dispatch(command)
			)
			return {"rows": 3}

		build_report.__module__ = "rapor.api"
		site.functions["rapor.api.build_report"] = build_report
		site.whitelisted = [*site.whitelisted, build_report]
		site.allowed_methods = {**site.allowed_methods, build_report: ["POST"]}

		with self.assertRaises(app_modules.ModuleTimeBudgetExceeded):
			site.request(module="rapor", action="build_report")

		self.assertEqual(inner_results, [[{"record": "NOTE-0001", "tag": "acil"}]])

	def test_sdk_module_action_has_a_budget_too(self):
		"""The SDK entry drops a late answer as well. A quick answer of the same action is returned."""
		clock = _Clock()
		spent = []

		def list_notes():
			clock.advance(spent[-1])
			return ["NOTE-0001"]

		registry = SimpleNamespace(check_permission=lambda module, action: list_notes)
		budgets = {"notlar": {"list_notes": 50}}
		with (
			patch("platform_core.api.app_modules.require_session"),
			patch.object(frappe.local, "conf", frappe._dict()),
			patch.object(frappe, "cache", _Cache(clock), create=True),
			patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
			patch("platform_core.api.app_modules.Registry.current", return_value=registry),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, app_name=None: (
					budgets.get(app_name, {}) if hook == app_modules.TIME_BUDGET_HOOK else {}
				),
			),
			patch("platform_core.shell.app_modules._", lambda message, **kw: message),
			patch.object(app_modules.MonotonicClock, "seconds", lambda self: clock.seconds()),
		):
			spent.append(0.02)
			self.assertEqual(unwrap(call_action)("notlar.notes", "list_notes"), ["NOTE-0001"])
			spent.append(0.08)
			with self.assertRaises(app_modules.ModuleTimeBudgetExceeded):
				unwrap(call_action)("notlar.notes", "list_notes")

	def test_budget_declaration_is_bounded(self):
		"""A missing, wrong or too large declaration gets the default budget. The upper limit is 10 seconds."""
		default = app_modules.DEFAULT_TIME_BUDGET_MS / 1000
		for declared in (None, 0, -5, True, "50", 1.5, app_modules.MAX_TIME_BUDGET_MS + 1):
			with self.subTest(declared=declared):

				def hooks(hook, app_name=None, declared_ms=declared):
					return {} if declared_ms is None else {"list_tags": declared_ms}

				self.assertEqual(app_modules.time_budget_seconds("etiket", "list_tags", hooks), default)
		self.assertEqual(
			app_modules.time_budget_seconds(
				"etiket", "list_tags", lambda hook, app_name=None: {"list_tags": [50, 80]}
			),
			0.08,
		)

	def test_dispatcher_needs_a_clock(self):
		with self.assertRaises(app_modules.MissingClockError):
			app_modules.LocalModuleDispatcher(None)
