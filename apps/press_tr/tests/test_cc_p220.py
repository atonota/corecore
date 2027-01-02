# SPDX-License-Identifier: AGPL-3.0
"""CC-P220: moving a trial site to a paid plan needs a stored card of the team.

Press changes a site plan with ``Site.change_plan``. press_tr adds its rule through
``extend_doctype_class``, so the tests build the Site class the same way: the press_tr class first,
then a stand-in for Press's own ``Site`` class. The panel calls ``Site.set_plan``, so the tests call
it there too. The card is stored through ``press_tr.api.billing`` and a fake iyzico server, with fake
keys only.

Acceptance criteria:
- CC-P220-A: a team with a stored card moves its trial site to a paid plan. Expected: the plan
  changes.
- CC-P220-B: a team without a stored card asks for the same move. Expected: the plan stays and
  the answer opens the payment form.
"""

import ast
import sys
import unittest

from iyzico_stubs import APP_ROOT, load_file
from test_cc_p206 import StoredCardCase

TRIAL_PLAN = "press-tr-trial"
PAID_PLAN = "press-tr-starter"
SITE = "acme.example.test"


class FakePressSite:
	"""Stands in for Press's ``Site`` document (Press 7a4384d5, ``site.py`` 3086 and 3103)."""

	def __init__(self, fake, name):
		self._fake = fake
		self.doctype = "Site"
		self.name = name
		row = fake.records["Site"][name]
		self.team = row["team"]
		self.plan = row["plan"]
		self.trial_end_date = row.get("trial_end_date")

	def set_plan(self, plan=None):
		# Press drops the answer of change_plan here.
		self.change_plan(plan)

	def change_plan(self, plan, ignore_card_setup=False):
		self._fake.counter += 1
		change = f"spc-{self._fake.counter:04d}"
		self._fake.records.setdefault("Site Plan Change", {})[change] = {
			"site": self.name,
			"from_plan": self.plan,
			"to_plan": plan,
		}
		self._fake.records["Site"][self.name].update({"plan": plan, "trial_end_date": None})
		self.plan, self.trial_end_date = plan, None
		return change


class TrialUpgradeCase(StoredCardCase):
	def setUp(self):
		super().setUp()
		self.fake.records["Site Plan"].update(
			{TRIAL_PLAN: {"enabled": 1, "is_trial_plan": 1, "price_usd": 0}}
		)
		self.fake.records["Site Plan"][PAID_PLAN]["is_trial_plan"] = 0
		self.fake.records["Site"] = {
			SITE: {"team": "team-a", "plan": TRIAL_PLAN, "trial_end_date": "2026-12-30"},
		}
		self.fake.commit()
		self.roles = ["Press User"]
		# StoredCardCase already installed Frappe and the payment providers. A second load()
		# would give the trial rule and the checkout different provider classes.
		self.trial_upgrade = load_file("press_tr/trial_upgrade.py")
		self.rule_frappe = sys.modules["frappe"]
		self.rule_frappe.get_roles = lambda user=None: list(self.roles)
		# Frappe's extend_doctype_class puts the press_tr class before Press's class.
		self.site_class = type("Site", (self.trial_upgrade.TrialUpgradeCardPolicy, FakePressSite), {})

	def site(self):
		return self.site_class(self.fake, SITE)

	def plan_changes(self):
		return self.fake.records.get("Site Plan Change", {})


class TeamWithStoredCard(TrialUpgradeCase):
	"""CC-P220-A: the team has a stored card, so the trial site moves to the paid plan."""

	def test_cc_p220_a_stored_card_lets_trial_site_move_to_paid_plan(self):
		self.finish_stored_card_checkout()

		self.site().set_plan(PAID_PLAN)

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], PAID_PLAN)
		self.assertIsNone(self.fake.records["Site"][SITE]["trial_end_date"])
		(change,) = self.plan_changes().values()
		self.assertEqual(change, {"site": SITE, "from_plan": TRIAL_PLAN, "to_plan": PAID_PLAN})

	def test_card_of_parent_team_counts(self):
		self.finish_stored_card_checkout()
		self.fake.records["Team"]["team-child"] = {"user": "child@example.test", "parent_team": "team-a"}
		self.fake.records["Site"][SITE]["team"] = "team-child"

		self.site().change_plan(PAID_PLAN)

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], PAID_PLAN)


class TeamWithoutStoredCard(TrialUpgradeCase):
	"""CC-P220-B: the team has no stored card, so the plan stays and the payment form opens."""

	def test_cc_p220_b_missing_card_keeps_plan_and_returns_payment_form(self):
		# Press's set_plan drops the answer. Frappe sends frappe.local.response to the panel.
		self.assertIsNone(self.site().set_plan(PAID_PLAN))
		answer = self.rule_frappe.local.response["card_required"]

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], TRIAL_PLAN)
		self.assertEqual(self.fake.records["Site"][SITE]["trial_end_date"], "2026-12-30")
		self.assertEqual(self.plan_changes(), {})
		self.assertEqual(
			answer,
			{
				"plan_changed": False,
				"card_required": True,
				"site": SITE,
				"plan": PAID_PLAN,
				"payment_form": {
					"method": "billing.start_plan_checkout",
					"plan": PAID_PLAN,
					"store_card": True,
				},
			},
		)

		# The answer leads to a form that stores the card. After it, the same move works.
		form = self.start_checkout(
			**{field: setting for field, setting in answer["payment_form"].items() if field != "method"}
		)
		(initialize_body,) = self.initialize_calls()
		self.assertEqual(initialize_body["registerCard"], 1)
		self.deliver_webhook(form)
		self.site().set_plan(PAID_PLAN)
		self.assertEqual(self.fake.records["Site"][SITE]["plan"], PAID_PLAN)

	def test_card_of_another_team_does_not_count(self):
		self.customer.team = "team-b"
		self.finish_stored_card_checkout()

		answer = self.site().change_plan(PAID_PLAN)

		self.assertEqual(answer, self.rule_frappe.local.response["card_required"])
		self.assertTrue(answer["card_required"])
		self.assertEqual(self.fake.records["Site"][SITE]["plan"], TRIAL_PLAN)

	def test_ignore_card_setup_does_not_skip_the_rule(self):
		answer = self.site().change_plan(PAID_PLAN, ignore_card_setup=True)

		self.assertTrue(answer["card_required"])
		self.assertEqual(self.plan_changes(), {})

	def test_operator_moves_the_site_without_a_card(self):
		self.roles = ["System Manager"]

		self.site().change_plan(PAID_PLAN)

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], PAID_PLAN)

	def test_paid_site_changes_plan_without_the_rule(self):
		self.fake.records["Site Plan"]["press-tr-growth"] = {"enabled": 1, "is_trial_plan": 0}
		self.fake.records["Site"][SITE]["plan"] = PAID_PLAN

		self.site().change_plan("press-tr-growth")

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], "press-tr-growth")

	def test_trial_to_trial_move_needs_no_card(self):
		self.fake.records["Site Plan"]["press-trial-old"] = {"enabled": 1, "is_trial_plan": 1}

		self.site().change_plan("press-trial-old")

		self.assertEqual(self.fake.records["Site"][SITE]["plan"], "press-trial-old")


class HookRegistration(unittest.TestCase):
	def test_site_class_is_extended_by_the_trial_upgrade_policy(self):
		tree = ast.parse((APP_ROOT / "press_tr" / "hooks.py").read_text(encoding="utf-8"))
		(hook_table,) = [
			node.value
			for node in tree.body
			if isinstance(node, ast.Assign)
			and any(getattr(target, "id", None) == "extend_doctype_class" for target in node.targets)
		]
		extensions = ast.literal_eval(hook_table)
		self.assertIn("press_tr.trial_upgrade.TrialUpgradeCardPolicy", extensions["Site"])


if __name__ == "__main__":
	unittest.main()
