# SPDX-License-Identifier: MIT
"""Check the local policy and the scheduling behavior of an optional Press checkout."""

import os
import sys
import unittest
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/press_tr"
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

sys.path.insert(0, str(APP))


class Row(dict):
	def __init__(self, hour, release_group="alpha", **days):
		super().__init__(days)
		self.hour = hour
		self.release_group = release_group
		self.idx = 1


class SchedulePolicyTest(unittest.TestCase):
	def setUp(self):
		from press_tr import hooks
		from press_tr.scheduled_deploy import validate_groups

		self.validate = validate_groups
		self.extensions = hooks.extend_doctype_class

	def test_two_hours_and_single_hour_are_accepted(self):
		self.validate([Row(2, monday=1), Row(14, monday=1), Row(8, "beta", monday=1)])

	def test_duplicate_group_and_hour_are_rejected_even_on_different_days(self):
		with self.assertRaisesRegex(ValueError, "alpha.*2"):
			self.validate([Row(2, monday=1), Row(2, tuesday=1)])

	def test_hour_limits_are_preserved(self):
		self.validate([Row(0, monday=1), Row(23, sunday=1)])
		for hour in (-1, 24):
			with self.subTest(hour=hour), self.assertRaisesRegex(ValueError, "0.*23"):
				self.validate([Row(hour, monday=1)])

	def test_at_least_one_day_is_required(self):
		with self.assertRaisesRegex(ValueError, "day"):
			self.validate([Row(2, monday=0)])

	def test_hook_extends_only_validation(self):
		from press_tr.scheduled_deploy import ScheduledDeploySettingsPolicy

		self.assertEqual(
			self.extensions["Scheduled Deploy Settings"],
			["press_tr.scheduled_deploy.ScheduledDeploySettingsPolicy"],
		)
		self.assertEqual(
			[name for name in vars(ScheduledDeploySettingsPolicy) if not name.startswith("__")],
			["validate"],
		)

		def throw(message):
			raise RuntimeError(message)

		policy = ScheduledDeploySettingsPolicy()
		fake_frappe = SimpleNamespace(throw=throw, _=lambda message, context=None: message)
		with patch.dict(sys.modules, {"frappe": fake_frappe}):
			policy.groups = [Row(2, monday=1), Row(14, monday=1)]
			policy.validate()
			policy.groups.append(Row(2, tuesday=1))
			with self.assertRaisesRegex(RuntimeError, "alpha.*2"):
				policy.validate()

	def test_messages_are_translated(self):
		messages = []

		def translate(message, context=None):
			messages.append((message, context))
			return message

		rows = ([Row(24, monday=1)], [Row(2, monday=0)], [Row(2, monday=1), Row(2, tuesday=1)])
		for group in rows:
			with self.assertRaises(ValueError):
				self.validate(group, translate=translate)
		known = {(line[0], line[2]) for line in translation_catalog.read_rows(APP / "press_tr/locale/tr.po")}
		self.assertEqual(len(messages), 3)
		for message in messages:
			with self.subTest(message=message[0]):
				self.assertIn(message, known)


def load_press_module(path, dependencies):
	spec = spec_from_file_location(path.stem, path)
	module = module_from_spec(spec)
	with patch.dict(sys.modules, dependencies):
		spec.loader.exec_module(module)
	return module


class PressContractTest(unittest.TestCase):
	def setUp(self):
		root = os.environ.get("PRESS_SOURCE")
		if not root:
			self.skipTest("not_run: PRESS_SOURCE is not configured")
		doctypes = Path(root) / "press/press/doctype"
		self.frappe = Mock()
		self.frappe.whitelist.return_value = lambda method: method
		dependencies = {
			"frappe": self.frappe,
			"frappe.model.document": SimpleNamespace(Document=object),
			"frappe.utils.background_jobs": Mock(),
			"rq.job": Mock(),
			"press.press.doctype.bench_update.bench_update": Mock(),
			"press.press.doctype.release_group.release_group": Mock(),
			"press.utils": Mock(),
		}
		self.group = load_press_module(
			doctypes / "scheduled_deploy_group/scheduled_deploy_group.py", dependencies,
		)
		dependencies["press.press.doctype.scheduled_deploy_group.scheduled_deploy_group"] = self.group
		self.settings = load_press_module(
			doctypes / "scheduled_deploy_settings/scheduled_deploy_settings.py", dependencies,
		)

	def test_upstream_validation_still_exists(self):
		self.assertIn("validate", vars(self.settings.ScheduledDeploySettings))

	def test_dispatch_uses_each_rows_hour_and_day(self):
		rows = [Row(2, monday=1), Row(14, monday=1), Row(14, "beta", monday=1)]
		for row in rows:
			row.is_due = self.group.ScheduledDeployGroup.is_due.__get__(row)
		self.settings.ScheduledDeploySettings = Mock(return_value=SimpleNamespace(enabled=True, groups=rows))
		deploy = self.settings.deploy_release_group = Mock()
		schedules = (
			(7, 2, [call("alpha")]),
			(7, 3, []),
			(7, 14, [call("alpha"), call("beta")]),
			(8, 14, []),
		)
		for day, hour, expected in schedules:
			with self.subTest(day=day, hour=hour):
				deploy.reset_mock()
				self.frappe.utils.now_datetime.return_value = datetime(2026, 12, day, hour)
				self.settings.deploy_scheduled_release_groups()
				self.assertEqual(deploy.call_args_list, expected)

	def test_no_update_does_not_build(self):
		group = self.settings.ReleaseGroup.return_value
		group.deploy_information.return_value.update_available = False
		self.assertIsNone(self.settings.deploy_release_group("alpha"))
		self.settings.get_bench_update.assert_not_called()
