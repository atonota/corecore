# SPDX-License-Identifier: AGPL-3.0
"""A plan with only a US dollar price never becomes a lira amount.

Press v0.154.1 reads ``price_usd`` for every currency except INR (``site_plan/plan.py`` line 21,
``subscription.py`` lines 183 to 204, ``auto_scale_record.py`` line 806). Only "Site Plan" has a
lira price. So a team that pays in lira cannot take another paid plan, and usage that Press starts
on its own is not billed with the dollar number.

The tests build each class from the ``extend_doctype_class`` hook list, the way Frappe 16 does.
The stand-ins below follow the Press methods. No Frappe install is needed.
"""

import ast
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from rate_stubs import APP_ROOT, FakeFrappe, Rejected, load

HOOKS = APP_ROOT / "press_tr/hooks.py"
DOLLAR_PLANS = {
	"Server Plan": {"server-60": 60, "server-free": 0},
	"Marketplace App Plan": {"app-60": 60, "app-free": 0},
	"Server Storage Plan": {"Add-on Storage plan": 0.2},
	"Server Snapshot Plan": {"EBS Snapshot Plan": 0.08},
	"S3 Storage Plan": {"Audit Log Storage plan": 0.025},
	"Static IP Plan": {"ip-4": 4},
	"Site Plan": {"site-60": 60},
}
TEAMS = {
	"lira": {"currency": "TRY"},
	"dollar": {"currency": "USD"},
	"rupee": {"currency": "INR"},
	"lira-free": {"currency": "TRY", "free_account": 1},
	"lira-child": {"currency": "USD", "parent_team": "lira"},
	"lira-by-partner": {"currency": "TRY", "billing_team": "dollar", "payment_mode": "Paid By Partner"},
	"lira-with-partner": {"currency": "TRY", "billing_team": "dollar", "payment_mode": "Card"},
}


class PressSubscription:
	"""Press's ``Subscription``. ``create_usage_record`` keeps the order of its own checks."""

	def __init__(self, before=None, **values):
		self.enabled = 1
		self.interval = "Daily"
		self.document_type = None
		self.is_primary = 1
		self.nonrenewal_period_end = None
		self.validated = 0
		self.rows = []
		self.__dict__.update(values)
		self._before = before

	def get(self, field):
		return getattr(self, field, None)

	def get_doc_before_save(self):
		return self._before

	def validate(self):
		self.validated += 1

	def create_usage_record(self, date=None):
		if self.rows:
			return None
		if self.plan_type == "Server Plan" and self.document_type == "Server" and not self.is_primary:
			return None
		row = insert_usage(self.team, self.plan_type, self.plan, amount=2.0, interval=self.interval)
		self.rows.append(row)
		return row


def insert_usage(team, plan_type, plan, amount, interval):
	"""Insert a Usage Record and run the press_tr hooks, as Frappe does."""
	doc = SimpleNamespace(team=team, plan_type=plan_type, plan=plan, amount=amount, interval=interval)
	methods = hook_value("doc_events").get("Usage Record", {}).get("before_insert", [])
	for path in [methods] if isinstance(methods, str) else methods:
		module_name, function = path.rsplit(".", 1)
		getattr(importlib.import_module(module_name), function)(doc)
	return doc


class PressCluster:
	"""Press's ``Cluster``: both methods open a machine at the cloud provider first."""

	def __init__(self):
		self.machines = []

	def create_server(
		self, doctype, title, plan=None, domain=None, team=None, create_subscription=True, **kw
	):
		self.machines.append((doctype, title, getattr(plan, "name", None), team, create_subscription, kw))
		return "server", "job"

	def create_unified_server(self, title, plan, team=None, auto_increase_storage=False):
		self.machines.append((title, plan.name, team, auto_increase_storage))
		return "server", "database", "job"


def hook_value(name):
	for node in ast.parse(HOOKS.read_text()).body:
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == name:
			return ast.literal_eval(node.value)
	return {}


class LiraPriceCase(unittest.TestCase):
	def setUp(self):
		records = {"Team": {name: dict(row) for name, row in TEAMS.items()}}
		for doctype, prices in DOLLAR_PLANS.items():
			records[doctype] = {
				name: {"price_usd": price, "price_inr": price * 80} for name, price in prices.items()
			}
		self.fake = FakeFrappe(self, records)
		press = {
			name: SimpleNamespace()
			for name in ("press", "press.api", "press.api.developer", "press.utils", "frappe.rate_limiter")
		}
		press["press.api.developer.marketplace"] = SimpleNamespace(DeveloperApiHandler=None)
		press["frappe.rate_limiter"].rate_limit = lambda **kwargs: lambda function: function
		press["press.utils"].get_current_team = lambda: "lira"
		press["press_tr.entitlement"] = SimpleNamespace()
		press["press_tr.press_identity.customer"] = SimpleNamespace(team_admin=None)
		patcher = patch.dict(sys.modules, press)
		patcher.start()
		self.addCleanup(patcher.stop)
		load(self, self.fake)
		sys.modules.pop("press_tr.lira_price", None)
		self.errors = []
		# frappe.flags answers None for a name that was never set.
		sys.modules["frappe"].flags = type("Flags", (), {"__getattr__": lambda flags, name: None})()
		sys.modules["frappe"].log_error = lambda *args, **kwargs: self.errors.append((args, kwargs))

	def extended(self, doctype, base):
		classes = []
		for path in reversed(hook_value("extend_doctype_class").get(doctype, [])):
			module_name, class_name = path.rsplit(".", 1)
			classes.append(getattr(importlib.import_module(module_name), class_name))
		return type(doctype, (*classes, base), {})

	def subscription(self, team, plan_type, plan, before=None, **values):
		cls = self.extended("Subscription", PressSubscription)
		return cls(before, team=team, plan_type=plan_type, plan=plan, **values)

	def cluster(self):
		return self.extended("Cluster", PressCluster)()


class ChosenPlanTest(LiraPriceCase):
	def test_a_lira_team_cannot_take_a_plan_priced_in_dollars(self):
		for plan_type, plan in (("Server Plan", "server-60"), ("Marketplace App Plan", "app-60")):
			with self.subTest(plan_type=plan_type), self.assertRaises(Rejected):
				self.subscription("lira", plan_type, plan).validate()

	def test_the_team_that_pays_the_bill_decides(self):
		with self.assertRaises(Rejected):
			self.subscription("lira-child", "Server Plan", "server-60").validate()
		self.subscription("lira-by-partner", "Server Plan", "server-60").validate()
		with self.assertRaises(Rejected):
			self.subscription("lira-with-partner", "Server Plan", "server-60").validate()

	def test_other_teams_and_free_plans_stay_open(self):
		for team, plan_type, plan in (
			("dollar", "Server Plan", "server-60"),
			("rupee", "Marketplace App Plan", "app-60"),
			("lira-free", "Server Plan", "server-60"),
			("lira", "Server Plan", "server-free"),
			("lira", "Marketplace App Plan", "app-free"),
			("lira", "Site Plan", "site-60"),
		):
			with self.subTest(team=team, plan=plan):
				subscription = self.subscription(team, plan_type, plan)
				subscription.validate()
				self.assertEqual(subscription.validated, 1)

	def test_an_existing_subscription_can_be_saved_and_closed(self):
		before = PressSubscription(team="lira", plan_type="Server Plan", plan="server-60")
		self.subscription("lira", "Server Plan", "server-60", before).validate()
		self.subscription("lira", "Server Plan", "server-60", before, enabled=0).validate()

	def test_a_move_to_a_dollar_plan_is_refused(self):
		row = {"team": "lira", "plan_type": "Marketplace App Plan", "plan": "app-60", "enabled": 1}
		for change in ({"plan": "app-free"}, {"team": "dollar"}, {"enabled": 0}):
			before = PressSubscription(**{**row, **change})
			with self.subTest(change=change), self.assertRaises(Rejected):
				self.subscription("lira", "Marketplace App Plan", "app-60", before).validate()


class ServerCreationTest(LiraPriceCase):
	def test_no_machine_is_opened_for_a_refused_plan(self):
		cluster = self.cluster()
		plan = SimpleNamespace(name="server-60")
		with self.assertRaises(Rejected):
			cluster.create_server("Database Server", "db", plan, team="lira")
		with self.assertRaises(Rejected):
			cluster.create_server("Server", "app", plan)  # Press falls back to the current team.
		with self.assertRaises(Rejected):
			cluster.create_unified_server("one", plan, team="lira")
		self.assertEqual(cluster.machines, [])

	def test_server_setup_still_works(self):
		cluster = self.cluster()
		paid, free = SimpleNamespace(name="server-60"), SimpleNamespace(name="server-free")
		self.assertEqual(cluster.create_server("Proxy Server", "First"), ("server", "job"))
		cluster.create_server("Server", "app", paid, team="lira-free", is_secondary=True)
		cluster.create_server("Server", "app", paid, team="dollar")
		cluster.create_server("Server", "app", free, team="lira")
		cluster.create_server("Database Server", "copy", paid, team="lira", create_subscription=False)
		cluster.create_unified_server("one", paid, team="lira-free", auto_increase_storage=True)
		self.assertEqual(len(cluster.machines), 6)
		self.assertEqual(cluster.machines[1][-1], {"is_secondary": True})


class AutomaticUsageTest(LiraPriceCase):
	AUTOMATIC = (
		("Server Storage Plan", "Add-on Storage plan"),
		("Server Snapshot Plan", "EBS Snapshot Plan"),
		("S3 Storage Plan", "Audit Log Storage plan"),
		("Static IP Plan", "ip-4"),
	)

	def test_press_can_still_open_its_own_subscriptions(self):
		for plan_type, plan in self.AUTOMATIC:
			with self.subTest(plan_type=plan_type):
				self.subscription("lira", plan_type, plan).validate()

	def test_dollar_numbers_are_not_billed_as_lira(self):
		plans = (*self.AUTOMATIC, ("Server Plan", "server-60"), ("Marketplace App Plan", "app-60"))
		for plan_type, plan in plans:
			with self.subTest(plan_type=plan_type):
				self.errors.clear()
				self.assertEqual(self.subscription("lira", plan_type, plan).create_usage_record().amount, 0)
				self.assertEqual(len(self.errors), 1)

	def test_the_job_that_runs_every_15_minutes_reports_a_day_once(self):
		# The kept row tells Press that the day is done, so the next run does not pick it again.
		subscription = self.subscription("lira", "Server Plan", "server-60")
		self.assertIsNotNone(subscription.create_usage_record())
		self.assertIsNone(subscription.create_usage_record())
		self.assertEqual(len(self.errors), 1)

	def test_correct_prices_are_still_billed(self):
		for team, plan_type, plan in (
			("dollar", "Server Plan", "server-60"),
			("rupee", "Server Storage Plan", "Add-on Storage plan"),
			("lira-free", "Server Plan", "server-60"),
			("lira-by-partner", "Server Plan", "server-60"),
			("lira", "Site Plan", "site-60"),
		):
			with self.subTest(team=team, plan=plan):
				self.assertEqual(self.subscription(team, plan_type, plan).create_usage_record().amount, 2.0)
		self.assertEqual(self.errors, [])

	def test_a_second_server_is_not_reported_by_the_daily_plan(self):
		# Press opens this subscription as Daily and skips it because the server is not primary.
		subscription = self.subscription(
			"lira", "Server Plan", "server-60", document_type="Server", is_primary=0
		)
		self.assertIsNone(subscription.create_usage_record())
		self.assertEqual(self.errors, [])

	def test_scale_down_finishes_without_a_dollar_amount(self):
		# Press's Auto Scale Record writes this row itself after it stops the second server.
		self.assertEqual(insert_usage("lira", "Server Plan", "server-60", 1.5, "Hourly").amount, 0)
		self.assertEqual(len(self.errors), 1)
		self.assertEqual(insert_usage("dollar", "Server Plan", "server-60", 1.5, "Hourly").amount, 1.5)
		self.assertEqual(insert_usage("lira-free", "Server Plan", "server-60", 1.5, "Hourly").amount, 1.5)

	def test_an_operator_can_write_a_lira_amount_by_hand(self):
		self.subscription("lira", "Server Plan", "server-60").create_usage_record()
		row = insert_usage("lira", "Server Plan", "server-60", 2000, "Daily")
		self.assertEqual(row.amount, 2000)


if __name__ == "__main__":
	unittest.main()
