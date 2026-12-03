"""Check the local policy and the scheduling behavior of an optional Press checkout."""

import ast
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/press_tr"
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
		with patch.dict(sys.modules, {"frappe": SimpleNamespace(throw=throw)}):
			policy.groups = [Row(2, monday=1), Row(14, monday=1)]
			policy.validate()
			policy.groups.append(Row(2, tuesday=1))
			with self.assertRaisesRegex(RuntimeError, "alpha.*2"):
				policy.validate()


def definitions(path, scope, *, functions, class_name=None):
	tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
	body = tree.body
	if class_name:
		body = next(node.body for node in body if isinstance(node, ast.ClassDef) and node.name == class_name)
	selected = [node for node in body if isinstance(node, ast.FunctionDef) and node.name in functions]
	exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), scope)
	return [scope[name] for name in functions]


class PressContractTest(unittest.TestCase):
	def setUp(self):
		root = os.environ.get("PRESS_SOURCE")
		if not root:
			self.skipTest("not_run: PRESS_SOURCE is not configured")
		doctypes = Path(root) / "press/press/doctype"
		self.settings = doctypes / "scheduled_deploy_settings/scheduled_deploy_settings.py"
		self.group = doctypes / "scheduled_deploy_group/scheduled_deploy_group.py"

	def test_upstream_validation_still_exists(self):
		tree = ast.parse(self.settings.read_text(encoding="utf-8"))
		settings = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ScheduledDeploySettings")
		self.assertIn("validate", [node.name for node in settings.body if isinstance(node, ast.FunctionDef)])

	def test_dispatch_uses_each_rows_hour_and_day(self):
		weekdays = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
		(is_due,) = definitions(
			self.group, {"datetime": datetime, "WEEKDAYS": weekdays},
			functions=("is_due",), class_name="ScheduledDeployGroup",
		)
		rows = [Row(2, monday=1), Row(14, monday=1), Row(14, "beta", monday=1)]
		for row in rows:
			row.is_due = lambda now, row=row: is_due(row, now)
		frappe = Mock()
		deploy = Mock()
		(dispatch,) = definitions(
			self.settings,
			{"frappe": frappe, "deploy_release_group": deploy, "log_error": Mock(),
			 "ScheduledDeploySettings": Mock(return_value=SimpleNamespace(enabled=True, groups=rows))},
			functions=("deploy_scheduled_release_groups",),
		)
		schedules = (
			(7, 2, [call("alpha")]),
			(7, 3, []),
			(7, 14, [call("alpha"), call("beta")]),
			(8, 14, []),
		)
		for day, hour, expected in schedules:
			with self.subTest(day=day, hour=hour):
				deploy.reset_mock()
				frappe.utils.now_datetime.return_value = datetime(2026, 12, day, hour)
				dispatch()
				self.assertEqual(deploy.call_args_list, expected)

	def test_no_update_does_not_build(self):
		release_group = Mock()
		release_group.deploy_information.return_value.update_available = False
		build = Mock()
		(deploy,) = definitions(
			self.settings,
			{"ReleaseGroup": Mock(return_value=release_group), "get_bench_update": build},
			functions=("deploy_release_group",),
		)
		self.assertIsNone(deploy("alpha"))
		build.assert_not_called()
