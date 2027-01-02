# SPDX-License-Identifier: MIT
"""HYB-ISO02: a module that keeps running over its time budget is kept apart from the others.

A: after three late answers in a row the module is paused. Its handler is not called any more,
   so it cannot hold the worker. Another module still saves its record. A second tenant site
   keeps its own state.
B: when the pause ends, the call goes through the full permission check again. A member who lost
   the role during the pause is refused. A member with the role reaches the module again.
The "etiket" and "rapor" modules live only in these tests. Each test builds its own two sites.
"""

from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.shell import app_modules, module_circuit
from platform_core.tests import test_cc_66 as budget_tests


class _Site(budget_tests._Site):
	"""A test site whose "rapor" module needs a role and whose "etiket" module saves a tag."""

	def __init__(self):
		super().__init__(budgets={"rapor": {"build_report": 100}})
		self.roles = ["rapor.run_reports"]

		def add_tag(record: str, tag: str):
			self.handler_calls.append("etiket.add_tag")
			entry = {"record": record, "tag": tag}
			self.tags.append(entry)
			return entry

		add_tag.__module__ = "etiket.api"
		self.functions["etiket.api.add_tag"] = add_tag
		self.whitelisted = [*self.whitelisted, add_tag]
		self.allowed_methods = {**self.allowed_methods, add_tag: ["POST"]}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name == "etiket":
			return {"list_tags": ["etiket.api.list_tags"], "add_tag": ["etiket.api.add_tag"]}
		if hook == app_modules.PERMISSION_HOOK:
			return {"build_report": "run_reports"} if app_name == "rapor" else {}
		return super().hooks(hook, app_name)

	def request(self, **kwargs):
		with patch("platform_core.shell.app_modules.frappe.get_roles", side_effect=lambda user: self.roles):
			return super().request(**kwargs)

	def late_reports(self, times: int) -> None:
		"""Let "rapor" answer late `times` times in a row. Each late answer is refused."""
		self.report_seconds = 0.5
		for _attempt in range(times):
			try:
				self.request(module="rapor", action="build_report")
			except app_modules.ModuleTimeBudgetExceeded:
				continue
			raise AssertionError("A late answer was accepted.")


class TestFaultyModuleIsolation(TestCase):
	def test_hyb_iso02_a_paused_module_is_not_called_and_other_module_saves(self):
		"""HYB-ISO02-A: the late module is paused. Another module and another tenant keep working."""
		tenant, other_tenant = _Site(), _Site()
		tenant.late_reports(module_circuit.LATE_LIMIT)

		with self.assertRaises(app_modules.ModuleUnavailable) as raised:
			tenant.request(module="rapor", action="build_report")
		self.assertEqual(raised.exception.http_status_code, 503)
		self.assertEqual(tenant.handler_calls.count("rapor.build_report"), module_circuit.LATE_LIMIT)

		saved = tenant.request(
			module="etiket", action="add_tag", params={"record": "NOTE-0001", "tag": "yeni"}
		)
		self.assertEqual(saved, {"record": "NOTE-0001", "tag": "yeni"})
		self.assertIn(saved, tenant.tags)

		other_tenant.report_seconds = 0.0
		self.assertEqual(other_tenant.request(module="rapor", action="build_report"), {"rows": 3})

	def test_hyb_iso02_b_permission_is_checked_again_when_the_pause_ends(self):
		"""HYB-ISO02-B: after the pause the role is checked again before the module runs."""
		site = _Site()
		site.late_reports(module_circuit.LATE_LIMIT)
		site.report_seconds = 0.0
		calls_before = len(site.handler_calls)
		with self.assertRaises(app_modules.ModuleUnavailable):
			site.request(module="rapor", action="build_report")

		# During the pause the role is still checked first. The pause state is not shown to a stranger.
		site.roles = []
		with self.assertRaises(frappe.PermissionError) as refused:
			site.request(module="rapor", action="build_report")
		self.assertNotIsInstance(refused.exception, app_modules.ModuleUnavailable)

		site.clock.advance(module_circuit.PAUSE_SECONDS)
		with self.assertRaises(frappe.PermissionError):
			site.request(module="rapor", action="build_report")
		self.assertEqual(len(site.handler_calls), calls_before)

		site.roles = ["rapor.run_reports"]
		self.assertEqual(site.request(module="rapor", action="build_report"), {"rows": 3})
		self.assertEqual(site.handler_calls[-1], "rapor.build_report")

	def test_single_late_answer_does_not_pause_and_a_quick_answer_resets(self):
		"""Late answers must follow each other. One quick answer clears the count."""
		site = _Site()
		site.late_reports(module_circuit.LATE_LIMIT - 1)
		site.report_seconds = 0.0
		self.assertEqual(site.request(module="rapor", action="build_report"), {"rows": 3})
		site.late_reports(module_circuit.LATE_LIMIT - 1)
		site.report_seconds = 0.0
		self.assertEqual(site.request(module="rapor", action="build_report"), {"rows": 3})

	def test_broken_cache_does_not_stop_module_calls(self):
		"""The pause is best effort. A cache error never blocks a module call."""

		class _BrokenCache:
			def get_value(self, key):
				raise ConnectionError("cache is down")

			set_value = delete_value = get_value

		circuit = module_circuit.ModuleCircuit(_BrokenCache())
		self.assertFalse(circuit.paused("rapor"))
		circuit.late("rapor")
		circuit.answered("rapor")
