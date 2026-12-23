"""G-9: the press_tr plan set, the trial and the plan limits.

The product owner gave the prices and the limits on 24 November 2026. CPU time holds a trial
value from 2 December 2026, so no plan warns about a missing limit. The test needs no Frappe
install: ``frappe`` is replaced with an in-memory stub.

This file holds the plan data and its functions. Wiring them to Press hooks is a separate step.
"""

import json
import os
import unittest
from datetime import date, timedelta
from pathlib import Path

from rate_stubs import TODAY, FakeFrappe, Rejected, load

NAMES = {
	"starter": "press-tr-starter",
	"growth": "press-tr-growth",
	"enterprise": "press-tr-enterprise",
	"trial": "press-tr-trial",
}
# Trial values in hours per day. They are not measured and they are not a sales promise.
CPU_HOURS_PER_DAY = {
	"press-tr-trial": 2,
	"press-tr-starter": 4,
	"press-tr-growth": 8,
	"press-tr-enterprise": 16,
}


class PlanSetTest(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		(self.plans,) = load(self, self.fake, "press_tr.plans")

	def site_plans(self):
		return self.fake.records.get("Site Plan", {})

	def test_four_plans_exist_after_migrate(self):
		self.plans.sync_plans()
		self.assertEqual(set(self.site_plans()), set(NAMES.values()))
		titles = {name: row["plan_title"] for name, row in self.site_plans().items()}
		self.assertEqual(
			titles,
			{
				NAMES["starter"]: "Başlangıç",  # noqa: RUF001
				NAMES["growth"]: "Büyüme",
				NAMES["enterprise"]: "Kurumsal",
				NAMES["trial"]: "Deneme",
			},
		)
		for row in self.site_plans().values():
			self.assertEqual(row["document_type"], "Site")
			self.assertEqual(row["interval"], "Monthly")
		trial = {name for name, row in self.site_plans().items() if row["is_trial_plan"]}
		self.assertEqual(trial, {NAMES["trial"]})

	def test_daily_outbound_email_quota_is_set_only_for_fixed_plans(self):
		field = self.plans.QUOTA_FIELD
		self.plans.sync_plans()
		for key, limit in (("starter", 500), ("growth", 2000)):
			with self.subTest(plan=key):
				plan = next(plan for plan in self.plans.PLANS if plan["name"] == NAMES[key])
				self.assertEqual(plan[field], limit)
				self.assertEqual(self.site_plans()[NAMES[key]][field], limit)
		enterprise = next(plan for plan in self.plans.PLANS if plan["name"] == NAMES["enterprise"])
		self.assertNotIn(field, enterprise)
		self.assertNotIn(field, self.site_plans()[NAMES["enterprise"]])

	def test_new_plans_stay_closed_until_an_operator_opens_them(self):
		# Migrate must not open a plan to customers on its own. An operator opens it.
		self.plans.sync_plans()
		self.assertTrue(all(row["enabled"] == 0 for row in self.site_plans().values()))

	def test_press_trial_plan_points_to_our_trial(self):
		self.fake.singles[("Press Settings", "press_trial_plan")] = "Press Trial Plan"
		for _attempt in range(2):
			self.plans.sync_plans()
			self.assertEqual(self.fake.singles[("Press Settings", "press_trial_plan")], NAMES["trial"])

	def test_second_migrate_keeps_existing_plan_records(self):
		self.plans.sync_plans()
		self.site_plans()[NAMES["starter"]].update(price_usd=999, enabled=1)
		inserted = len(self.fake.inserted)
		self.plans.sync_plans()
		# A price changes only through a new plan record, never through migrate.
		self.assertEqual(self.site_plans()[NAMES["starter"]]["price_usd"], 999)
		self.assertEqual(self.site_plans()[NAMES["starter"]]["enabled"], 1)
		self.assertEqual(len(self.fake.inserted), inserted)

	def test_press_limits_are_stored_in_mib(self):
		# Press labels both fields "(MiB)" (site_plan.json, Press 7a4384d5). One GB is 1024 MiB.
		self.assertEqual(self.plans.MIB_PER_GB, 1024)
		expected_gb = {"starter": 5, "growth": 10, "enterprise": 20, "trial": 1}
		by_name = {plan["name"]: plan for plan in self.plans.PLANS}
		for key, gigabytes in expected_gb.items():
			with self.subTest(plan=key):
				limits = by_name[NAMES[key]]["limits"]
				self.assertEqual(limits["max_storage_usage"], gigabytes * 1024)
				self.assertEqual(limits["max_database_usage"], gigabytes * 1024)

	def test_limits_are_written_to_press_in_mib(self):
		self.plans.sync_plans()
		starter = self.site_plans()[NAMES["starter"]]
		self.assertEqual(starter["max_storage_usage"], 5120)
		self.assertEqual(starter["max_database_usage"], 5120)
		self.assertEqual(self.site_plans()[NAMES["trial"]]["max_storage_usage"], 1024)
		self.assertEqual(self.site_plans()[NAMES["enterprise"]]["max_database_usage"], 20480)

	def test_each_plan_has_its_cpu_time_trial_value(self):
		# Press reads the field in hours: get_plan_config multiplies it by 3600 (Press 7a4384d5).
		self.assertEqual(
			self.plans.LIMIT_FIELDS, ("max_database_usage", "max_storage_usage", "cpu_time_per_day")
		)
		by_name = {plan["name"]: plan for plan in self.plans.PLANS}
		self.assertEqual(set(by_name), set(CPU_HOURS_PER_DAY))
		for name, hours in CPU_HOURS_PER_DAY.items():
			with self.subTest(plan=name):
				self.assertEqual(set(by_name[name]["limits"]), set(self.plans.LIMIT_FIELDS))
				self.assertEqual(by_name[name]["limits"]["cpu_time_per_day"], hours)

	def test_cpu_time_is_written_to_press(self):
		self.plans.sync_plans()
		written = {name: row.get("cpu_time_per_day") for name, row in self.site_plans().items()}
		self.assertEqual(written, CPU_HOURS_PER_DAY)
		# Press pushes the size limits to a site only when this value is above zero.
		self.assertTrue(all(hours > 0 for hours in written.values()))

	def test_no_plan_warns_about_missing_limits(self):
		for plan in self.plans.PLANS:
			with self.subTest(plan=plan["name"]):
				self.assertEqual(self.plans.missing_limits(plan), [])
		self.assertEqual(self.plans.limit_warnings(), [])
		self.assertEqual(self.plans.sync_plans(), [])

	def test_plan_with_an_empty_limit_still_warns_and_is_not_written(self):
		first = self.plans.PLANS[0]
		empty = dict(first, limits=dict(first["limits"], cpu_time_per_day=None))
		self.plans.PLANS = (empty, *self.plans.PLANS[1:])
		self.assertEqual(self.plans.missing_limits(empty), ["cpu_time_per_day"])
		warnings = self.plans.sync_plans()
		self.assertEqual(len(warnings), 1)
		self.assertIn(empty["title"], warnings[0])
		self.assertIn("missing limits: cpu_time_per_day.", warnings[0])
		self.assertNotIn("cpu_time_per_day", self.site_plans()[empty["name"]])

	def test_stored_plan_from_an_older_release_warns_about_its_empty_cpu_time(self):
		# An older release created the plan without cpu_time_per_day. sync_plans keeps the record,
		# so the warning must come from the stored Press value, not from the new plan data.
		for stored in ({}, {"cpu_time_per_day": None}, {"cpu_time_per_day": 0}):
			with self.subTest(stored=stored):
				self.fake.records["Site Plan"] = {
					NAMES["starter"]: {
						"plan_title": "Başlangıç",  # noqa: RUF001
						"max_database_usage": 5120,
						"max_storage_usage": 5120,
						"enabled": 0,
						**stored,
					}
				}
				warnings = self.plans.sync_plans()
				self.assertEqual(len(warnings), 1)
				self.assertIn("Başlangıç", warnings[0])  # noqa: RUF001
				self.assertIn("missing limits: cpu_time_per_day.", warnings[0])
				self.assertEqual(self.plans.limit_warnings(), warnings)

	def test_fake_get_value_returns_a_tuple_like_frappe(self):
		# Frappe returns a tuple for a field list unless as_dict is set. A tuple has no field names.
		self.fake.records["Site Plan"] = {"plan": {"max_storage_usage": 5120, "cpu_time_per_day": 3}}
		fields = ["max_storage_usage", "cpu_time_per_day"]
		self.assertEqual(self.fake.get_value("Site Plan", "plan", fields), (5120, 3))
		row = self.fake.get_value("Site Plan", "plan", fields, as_dict=True)
		self.assertEqual((row.max_storage_usage, row.cpu_time_per_day), (5120, 3))

	def test_stored_plans_with_their_cpu_time_do_not_warn(self):
		self.plans.sync_plans()
		self.assertEqual(self.plans.sync_plans(), [])
		stored = {name: row["cpu_time_per_day"] for name, row in self.site_plans().items()}
		self.assertEqual(stored, CPU_HOURS_PER_DAY)

	def test_plan_with_all_limits_does_not_warn(self):
		plan = dict(self.plans.PLANS[0], limits=dict.fromkeys(self.plans.LIMIT_FIELDS, 10))
		self.assertEqual(self.plans.missing_limits(plan), [])

	def test_every_plan_has_the_same_backup_schedule(self):
		schedule = self.plans.BACKUP_SCHEDULE
		self.assertEqual(
			[entry["kind"] for entry in schedule],
			[
				"on_demand",
				"daily",
				"twice_weekly",
				"fortnightly",
				"monthly",
				"quarterly",
				"half_yearly",
				"yearly",
			],
		)
		keep = {entry["kind"]: entry["keep"] for entry in schedule}
		self.assertEqual(keep.pop("twice_weekly"), 2)
		self.assertEqual(set(keep.values()), {1})
		twice_weekly = next(entry for entry in schedule if entry["kind"] == "twice_weekly")
		self.assertEqual(twice_weekly["weekdays"], ("Wednesday", "Saturday"))
		for plan in self.plans.PLANS:
			self.assertIs(plan["backups"], schedule)

	def test_every_plan_has_the_four_roles_without_a_count(self):
		self.assertEqual(
			self.plans.TENANT_ROLES,
			("Tenant Admin", "Tenant Admin Assistant", "Reseller Admin", "Reseller Admin Assistant"),
		)
		for plan in self.plans.PLANS:
			self.assertEqual(plan["tenant_roles"], self.plans.TENANT_ROLES)
			self.assertNotIn("role_count", plan["limits"])
			self.assertNotIn("app_count", plan["limits"])
			self.assertNotIn("backup_count", plan["limits"])

	def test_only_the_enterprise_plan_has_custom_apps(self):
		custom = {plan["name"] for plan in self.plans.PLANS if plan["custom_apps"]}
		self.assertEqual(custom, {NAMES["enterprise"]})
		self.plans.sync_plans()
		flags = {name: row["private_benches"] for name, row in self.site_plans().items()}
		self.assertEqual(flags.pop(NAMES["enterprise"]), 1)
		self.assertEqual(set(flags.values()), {0})
		panel = {plan["name"]: plan["custom_apps"] for plan in self.plans.public_plans()}
		self.assertEqual(panel[NAMES["enterprise"]], True)
		self.assertEqual(panel[NAMES["starter"]], False)

	def test_starter_and_growth_plans_carry_the_daily_email_quota(self):
		quotas = {plan["name"]: plan["outbound_email_daily"] for plan in self.plans.PLANS}
		self.assertEqual(quotas[NAMES["starter"]], 500)
		self.assertEqual(quotas[NAMES["growth"]], 2000)

	def test_enterprise_and_trial_plans_carry_no_daily_email_number(self):
		quotas = {plan["name"]: plan["outbound_email_daily"] for plan in self.plans.PLANS}
		self.assertIsNone(quotas[NAMES["enterprise"]])
		self.assertIsNone(quotas[NAMES["trial"]])

	def test_daily_email_quota_is_not_written_to_press(self):
		# Press has no field for it yet. The field comes in a later step.
		self.plans.sync_plans()
		for row in self.site_plans().values():
			self.assertNotIn("outbound_email_daily", row)

	def test_plan_names_are_not_press_fixture_names(self):
		names = {plan["name"] for plan in self.plans.PLANS}
		self.assertEqual(names, set(NAMES.values()))
		fixture = os.environ.get("PRESS_SITE_PLAN_FIXTURE")
		if fixture:
			press = {row["name"] for row in json.loads(Path(fixture).read_text(encoding="utf-8"))}
			self.assertFalse(names & press)


class EnterprisePlanTest(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self, roles=("Press User",))
		(self.plans,) = load(self, self.fake, "press_tr.plans")
		self.fake.roles = ["Administrator", "System Manager"]
		self.plans.sync_plans()
		self.fake.roles = ["Press User"]

	def subscription(self, plan):
		return self.fake.get_doc(
			{"doctype": "Subscription", "plan_type": "Site Plan", "plan": NAMES[plan], "enabled": 1}
		)

	def test_only_operators_see_the_enterprise_plan(self):
		roles = {name: row["roles"] for name, row in self.fake.records["Site Plan"].items()}
		self.assertEqual(roles[NAMES["enterprise"]], [{"role": "System Manager"}])
		for plan in ("starter", "growth", "trial"):
			self.assertEqual(roles[NAMES[plan]], [{"role": "Press User"}])

	def test_customer_cannot_choose_the_enterprise_plan(self):
		with self.assertRaises(Rejected):
			self.plans.reject_operator_plan(self.subscription("enterprise"))
		self.plans.reject_operator_plan(self.subscription("starter"))

	def test_operator_can_open_an_enterprise_tenant(self):
		self.fake.roles = ["System Manager"]
		self.plans.reject_operator_plan(self.subscription("enterprise"))


class TrialTest(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		(self.plans,) = load(self, self.fake, "press_tr.plans")
		self.plans.sync_plans()

	def site(self, **values):
		return self.fake.get_doc({"doctype": "Site", **values})

	def test_trial_is_fourteen_days(self):
		self.assertEqual(self.plans.TRIAL_DAYS, 14)
		site = self.site(subscription_plan=NAMES["trial"])
		self.plans.set_trial_end_date(site)
		self.assertEqual(site.trial_end_date, TODAY + timedelta(days=14))

	def test_paid_site_has_no_trial_end_date(self):
		site = self.site(subscription_plan=NAMES["starter"])
		self.plans.set_trial_end_date(site)
		self.assertIsNone(site.get("trial_end_date"))

	def test_existing_trial_end_date_stays(self):
		site = self.site(subscription_plan=NAMES["trial"], trial_end_date=date(2026, 12, 1))
		self.plans.set_trial_end_date(site)
		self.assertEqual(site.trial_end_date, date(2026, 12, 1))

	def test_site_stops_when_the_trial_ends(self):
		yesterday, today = TODAY - timedelta(days=1), TODAY
		self.fake.records["Site"] = {
			"ended": {"plan": NAMES["trial"], "status": "Active", "trial_end_date": yesterday},
			"last-day": {"plan": NAMES["trial"], "status": "Active", "trial_end_date": today},
			"paid": {"plan": NAMES["starter"], "status": "Active", "trial_end_date": None},
			"stopped": {"plan": NAMES["trial"], "status": "Suspended", "trial_end_date": yesterday},
		}
		self.assertEqual(self.plans.suspend_expired_trials(), ["ended"])
		self.assertEqual([name for name, _reason in self.fake.suspended], ["ended"])
		self.assertEqual(self.fake.records["Site"]["last-day"]["status"], "Active")
		self.assertEqual(self.fake.records["Site"]["paid"]["status"], "Active")

	def test_only_operators_stop_trial_sites(self):
		self.fake.roles = ["Press User"]
		with self.assertRaises(PermissionError):
			self.plans.suspend_expired_trials()


if __name__ == "__main__":
	unittest.main()
