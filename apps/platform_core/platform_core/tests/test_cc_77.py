# SPDX-License-Identifier: MIT
"""CC-77: each company site applies its own maintenance window to record writes.

The tests call the record hooks that `hooks.doc_events` registers. A temporary site provider stands in
for the per-site configuration, so no live site is created.
"""

import importlib
import sys
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from platform_core import hooks

SITE_A = "a.cc-77.example.test"
SITE_B = "b.cc-77.example.test"
# 02:00 to 04:00 in Istanbul (UTC+3) is 23:00 to 01:00 in UTC.
WINDOW_A = {"start": "02:00", "end": "04:00", "timezone": "Europe/Istanbul"}
WRITE_EVENTS = ("before_validate", "before_cancel", "before_update_after_submit", "before_rename", "on_trash")


class TemporarySiteProvider:
	"""Keeps separate site configurations and switches the stand-in Frappe between them."""

	def __init__(self, sites: dict[str, dict]):
		self._sites = {name: dict(config) for name, config in sites.items()}
		self.frappe = ModuleType("frappe")
		self.frappe.local = SimpleNamespace(site="")
		self.frappe.conf = {}
		self.frappe.flags = SimpleNamespace()
		self.frappe.ValidationError = Exception
		self.frappe._ = lambda text, context=None: text
		self.frappe.get_conf = lambda site=None: dict(self._sites.get(site, {}))
		self.frappe.utils = SimpleNamespace(get_system_timezone=lambda: "UTC")
		self.frappe.throw = self._throw

	@staticmethod
	def _throw(message, exc=Exception):
		raise exc(message)

	@contextmanager
	def active(self, site: str):
		self.frappe.local.site = site
		self.frappe.conf = dict(self._sites[site])
		try:
			yield
		finally:
			self.frappe.local.site = ""
			self.frappe.conf = {}


def _resolve(dotted: str):
	module_name, _, attribute = dotted.rpartition(".")
	return getattr(importlib.import_module(module_name), attribute)


class MaintenanceWindowPerSiteTest(unittest.TestCase):
	def setUp(self):
		self.provider = TemporarySiteProvider({SITE_A: {"maintenance_window": WINDOW_A}, SITE_B: {}})
		self.stack = patch.dict(sys.modules, {"frappe": self.provider.frappe})
		self.stack.start()
		self.addCleanup(self.stack.stop)
		sys.modules.pop("platform_core.maintenance_window", None)
		self.addCleanup(sys.modules.pop, "platform_core.maintenance_window", None)
		self.module = importlib.import_module("platform_core.maintenance_window")

	def write_hooks(self):
		"""Return each registered write hook of the maintenance window."""
		registered = hooks.doc_events["*"]
		found = []
		for event in WRITE_EVENTS:
			names = registered.get(event, [])
			if isinstance(names, str):
				names = [names]
			found.extend(
				(event, _resolve(name)) for name in names if name.startswith("platform_core.maintenance_window.")
			)
		return found

	def write(self, site: str, moment: datetime):
		"""Run every registered write hook for one record on `site` at `moment`."""
		doc = SimpleNamespace(doctype="Note", name="CC-77-NOTE")
		with self.provider.active(site), patch.object(self.module, "_utc_now", return_value=moment):
			for event, hook in self.write_hooks():
				hook(doc, event)

	def test_hooks_cover_every_write_event(self):
		self.assertEqual({event for event, _ in self.write_hooks()}, set(WRITE_EVENTS))

	def test_cc_77_a_site_a_outside_window_writes_normally(self):
		# 12:00 UTC is 15:00 in Istanbul, outside the window of site A.
		self.write(SITE_A, datetime(2026, 12, 25, 12, 0, tzinfo=UTC))
		# 02:30 UTC is 05:30 in Istanbul. A UTC reading of 02:00-04:00 would block it wrongly.
		self.write(SITE_A, datetime(2026, 12, 25, 2, 30, tzinfo=UTC))

	def test_cc_77_b_only_site_a_is_blocked_during_its_window(self):
		# 23:30 UTC on Thursday is 02:30 on Friday in Istanbul, inside the window of site A.
		moment = datetime(2026, 12, 24, 23, 30, tzinfo=UTC)
		for event, hook in self.write_hooks():
			with self.subTest(event=event), self.provider.active(SITE_A):
				with patch.object(self.module, "_utc_now", return_value=moment):
					with self.assertRaises(self.module.MaintenanceWindowActive):
						hook(SimpleNamespace(doctype="Note", name="CC-77-NOTE"), event)
		self.write(SITE_B, moment)

	def test_window_end_reopens_writes(self):
		# 01:00 UTC is exactly 04:00 in Istanbul. The window has ended.
		self.write(SITE_A, datetime(2026, 12, 25, 1, 0, tzinfo=UTC))

	def test_site_maintenance_steps_keep_writing(self):
		self.provider.frappe.flags.in_migrate = True
		self.write(SITE_A, datetime(2026, 12, 24, 23, 30, tzinfo=UTC))


class MaintenanceWindowRuleTest(unittest.TestCase):
	def setUp(self):
		self.stack = patch.dict(sys.modules, {"frappe": TemporarySiteProvider({}).frappe})
		self.stack.start()
		self.addCleanup(self.stack.stop)
		sys.modules.pop("platform_core.maintenance_window", None)
		self.addCleanup(sys.modules.pop, "platform_core.maintenance_window", None)
		self.module = importlib.import_module("platform_core.maintenance_window")

	def test_window_across_midnight(self):
		window = self.module.MaintenanceWindow.from_config(
			{"start": "23:00", "end": "01:00", "timezone": "Europe/Istanbul"}, default_timezone="UTC"
		)
		self.assertTrue(window.contains(datetime(2026, 12, 25, 20, 30, tzinfo=UTC)))
		self.assertTrue(window.contains(datetime(2026, 12, 25, 21, 30, tzinfo=UTC)))
		self.assertFalse(window.contains(datetime(2026, 12, 25, 22, 0, tzinfo=UTC)))
		self.assertFalse(window.contains(datetime(2026, 12, 25, 19, 59, tzinfo=UTC)))

	def test_missing_timezone_uses_site_timezone(self):
		window = self.module.MaintenanceWindow.from_config(
			{"start": "02:00", "end": "04:00"}, default_timezone="Europe/Istanbul"
		)
		self.assertTrue(window.contains(datetime(2026, 12, 24, 23, 30, tzinfo=UTC)))

	def test_invalid_settings_are_refused(self):
		for raw in (
			"02:00-04:00",
			{"start": "02:00"},
			{"start": "25:00", "end": "04:00"},
			{"start": "02:00", "end": "02:00"},
			{"start": "02:00", "end": "04:00", "timezone": "Mars/Base"},
		):
			with self.subTest(raw=raw), self.assertRaises(ValueError):
				self.module.MaintenanceWindow.from_config(raw, default_timezone="UTC")

	def test_naive_time_is_refused(self):
		window = self.module.MaintenanceWindow.from_config(WINDOW_A, default_timezone="UTC")
		with self.assertRaises(ValueError):
			window.contains(datetime(2026, 12, 25, 2, 30))


if __name__ == "__main__":
	unittest.main()
