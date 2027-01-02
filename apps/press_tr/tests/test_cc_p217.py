# SPDX-License-Identifier: AGPL-3.0
"""CC-P217 (G-25, SA-4): a new Turkish team gets its spending limit from a Turkish lira amount.

Press v0.154.1 ``Team.create_new`` (``press/press/doctype/team/team.py``) sets ``apply_limits`` to 1
and ``spending_limit`` to 100 USD before ``team.insert``. ``PressTeam.open_team`` below copies
those steps. The tests then run the Team ``before_insert`` and ``validate`` hooks in the order that
``hooks.py`` lists them, as Frappe does. The Turkish lira amounts come from "Press Settings". All
teams, users and amounts are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p217.py' -v
"""

import ast
import importlib
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

from rate_stubs import APP_ROOT, TODAY, FakeFrappe, Rejected, load
sys.path.insert(0, str(APP_ROOT.parents[1] / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

HOOKS = APP_ROOT / "press_tr" / "hooks.py"
SETTINGS = "Press Settings"
RATE = "PTR Exchange Rate"
OPERATOR = "ops-cc-p217@example.test"


def hooks():
	values = {}
	for node in ast.parse(HOOKS.read_text()).body:
		if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				continue
	return values


def team_hooks(event):
	paths = hooks()["doc_events"]["Team"].get(event, [])
	paths = [paths] if isinstance(paths, str) else paths
	functions = []
	for path in paths:
		module_name, function_name = path.rsplit(".", 1)
		sys.modules.pop(module_name, None)
		functions.append(getattr(importlib.import_module(module_name), function_name))
	return functions


class PressTeam(SimpleNamespace):
	"""The Press v0.154.1 Team steps that set the limit, run through press_tr's hooks."""

	def __init__(self, store, **values):
		super().__init__(**values)
		self._store = store
		self._before = None

	def get(self, field, default=None):
		return getattr(self, field, default)

	def get_doc_before_save(self):
		return self._before

	@classmethod
	def open_team(cls, store, email, country):
		"""Press ``Team.create_new`` without the user, Stripe and invoice steps."""
		team = cls(store, doctype="Team", user=email, country=country, enabled=1)
		team.team_title = "Parent Team"
		team.apply_limits = 1
		team.spending_limit = 100
		team.tier = "Beginner"
		team.insert()
		return team

	def insert(self):
		for hook in team_hooks("before_insert"):
			hook(self)
		self.validate()
		self.name = self.user
		self._before = PressTeam(self._store, **self.values())
		self._store.records.setdefault("Team", {})[self.name] = self.values()

	def save(self):
		self.validate()
		self._before = PressTeam(self._store, **self.values())
		self._store.records["Team"][self.name] = self.values()

	def validate(self):
		for hook in team_hooks("validate"):
			hook(self)

	def values(self):
		return {key: field_value for key, field_value in vars(self).items() if not key.startswith("_")}


class TeamLimitCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.singles[(SETTINGS, "try_team_spending_limit")] = 4300
		self.fake.singles[(SETTINGS, "try_budget_alert_threshold")] = 2150
		self.fake.records["Has Role"] = {
			"role-cc-p217": {"role": "System Manager", "parenttype": "User", "parent": OPERATOR},
		}
		self.add_rate(TODAY, "43.0000")
		self.mails, self.errors = [], []
		load(self, self.fake, extra_modules=self.press_modules())
		frappe = sys.modules["frappe"]
		frappe.sendmail = lambda **kwargs: self.mails.append(kwargs)
		frappe.log_error = lambda **kwargs: self.errors.append(kwargs)
		frappe.whitelist = lambda **_kwargs: lambda function: function

	def press_modules(self):
		return {
			"babel": SimpleNamespace(),
			"babel.dates": SimpleNamespace(format_date=Mock()),
			"babel.numbers": SimpleNamespace(format_decimal=Mock()),
			"press": SimpleNamespace(),
			"press.press": SimpleNamespace(),
			"press.press.doctype": SimpleNamespace(),
			"press.press.doctype.communication_info": SimpleNamespace(),
			"press.press.doctype.communication_info.communication_info": SimpleNamespace(
				get_communication_info=Mock()
			),
		}

	def add_rate(self, day: date, rate: str, source="TCMB"):
		self.fake.records.setdefault(RATE, {})[f"{source}-{day.isoformat()}"] = {
			"source": source,
			"rate_date": day,
			"rate": rate,
		}

	def new_team(self, country="Türkiye", email="owner-cc-p217@example.test"):
		return PressTeam.open_team(self.fake, email, country)


class CcP217Test(TeamLimitCase):
	def test_cc_p217_a_new_turkish_team_gets_the_usd_value_of_the_try_setting(self):
		team = self.new_team()
		self.assertEqual(team.apply_limits, 1)
		# 4300 TRY at 43.0000 TRY per USD is 100 USD. Press writes 100 too, so check another amount.
		self.assertEqual(team.spending_limit, 100.0)
		self.fake.singles[(SETTINGS, "try_team_spending_limit")] = 10000
		team = self.new_team(email="second-cc-p217@example.test")
		self.assertEqual(team.spending_limit, 232.56)
		self.assertEqual(team.currency, "TRY")
		self.assertEqual(self.mails, [])
		self.assertEqual(self.errors, [])

	def test_cc_p217_b_team_opens_and_operator_is_told_without_a_rate(self):
		self.fake.records[RATE] = {}
		team = self.new_team()
		self.assertIn(team.name, self.fake.records["Team"])
		self.assertEqual(team.apply_limits, 1)
		self.assertEqual(team.spending_limit, 100)
		self.assertEqual(len(self.mails), 1)
		self.assertEqual(self.mails[0]["recipients"], [OPERATOR])
		self.assertIn(team.user, self.mails[0]["message"])
		self.assertEqual(len(self.errors), 1)


class SpendingLimitTest(TeamLimitCase):
	def test_rate_of_the_day_is_used(self):
		self.add_rate(date(2026, 11, 20), "40.0000")
		self.add_rate(TODAY, "50.0000", source="ECB")
		self.fake.records[RATE].pop(f"TCMB-{TODAY.isoformat()}")
		self.assertEqual(self.new_team().spending_limit, 86.0)

	def test_other_country_keeps_press_limit(self):
		team = self.new_team(country="Germany")
		self.assertEqual((team.apply_limits, team.spending_limit), (1, 100))
		self.assertIsNone(team.get("monthly_alert_threshold"))
		self.assertIsNone(team.get("budget_alert_threshold_try"))
		self.assertEqual(self.mails, [])

	def test_missing_setting_keeps_press_limit_and_tells_operator(self):
		self.fake.singles.pop((SETTINGS, "try_team_spending_limit"))
		team = self.new_team()
		self.assertEqual((team.apply_limits, team.spending_limit), (1, 100))
		self.assertEqual(len(self.mails), 1)

	def test_old_rate_is_used_and_operator_is_told(self):
		self.fake.records[RATE] = {}
		self.add_rate(date(2026, 11, 1), "43.0000")
		self.fake.singles[(SETTINGS, "try_team_spending_limit")] = 8600
		team = self.new_team()
		self.assertEqual(team.spending_limit, 200.0)
		self.assertEqual(len(self.mails), 1)


class BudgetAlertTest(TeamLimitCase):
	def test_new_turkish_team_gets_the_try_alert_threshold_in_usd(self):
		team = self.new_team()
		self.assertEqual(team.budget_alert_threshold_try, 2150)
		self.assertEqual(team.monthly_alert_threshold, 50.0)

	def test_changed_try_threshold_is_converted_again(self):
		team = self.new_team()
		team.budget_alert_threshold_try = 860
		team.save()
		self.assertEqual(team.monthly_alert_threshold, 20.0)

	def test_unchanged_try_threshold_keeps_the_usd_value(self):
		team = self.new_team()
		self.add_rate(date(2026, 11, 23), "1.0000", source="ECB")
		self.fake.records[RATE][f"TCMB-{TODAY.isoformat()}"]["rate"] = "86.0000"
		team.save()
		self.assertEqual(team.monthly_alert_threshold, 50.0)

	def test_changed_try_threshold_without_a_rate_is_refused(self):
		team = self.new_team()
		self.fake.records[RATE] = {}
		team.budget_alert_threshold_try = 860
		with self.assertRaises(Rejected):
			team.save()

	def test_negative_try_threshold_is_refused(self):
		team = self.new_team()
		team.budget_alert_threshold_try = -1
		with self.assertRaises(Rejected):
			team.save()

	def test_no_threshold_setting_leaves_the_alert_empty(self):
		self.fake.singles.pop((SETTINGS, "try_budget_alert_threshold"))
		team = self.new_team()
		self.assertIsNone(team.get("budget_alert_threshold_try"))
		self.assertIsNone(team.get("monthly_alert_threshold"))
		self.assertEqual(self.mails, [])


class TeamLimitSchemaTest(unittest.TestCase):
	def setUp(self):
		self.fields = Mock()
		modules = {
			"frappe": SimpleNamespace(),
			"frappe.custom": SimpleNamespace(),
			"frappe.custom.doctype": SimpleNamespace(),
			"frappe.custom.doctype.custom_field": SimpleNamespace(),
			"frappe.custom.doctype.custom_field.custom_field": SimpleNamespace(
				create_custom_fields=self.fields
			),
		}
		(self.schema,) = load(self, FakeFrappe(self), "press_tr.invoice_schema", extra_modules=modules)

	def test_try_fields_are_installed(self):
		self.schema.sync_invoice_fields()
		fields = self.fields.call_args.args[0]
		settings = {field["fieldname"]: field for field in fields[SETTINGS]}
		team = {field["fieldname"]: field for field in fields["Team"]}
		for field in (
			settings["try_team_spending_limit"],
			settings["try_budget_alert_threshold"],
			team["budget_alert_threshold_try"],
		):
			with self.subTest(field=field["fieldname"]):
				self.assertEqual((field["fieldtype"], field["options"]), ("Currency", "TRY"))
				self.assertTrue(field["description"])

	def test_labels_have_turkish_translations(self):
		self.schema.sync_invoice_fields()
		fields = self.fields.call_args.args[0]
		keys = {(row[0], row[2]) for row in translation_catalog.read_rows(APP_ROOT / "press_tr" / "locale" / "tr.po")}
		for doctype in (SETTINGS, "Team"):
			for field in fields[doctype]:
				if field["fieldname"] == "vat_percentage":
					continue
				with self.subTest(field=field["fieldname"]):
					self.assertIn((field["label"], doctype), keys)
					self.assertIn((field["description"], doctype), keys)


if __name__ == "__main__":
	unittest.main()
