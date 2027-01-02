# SPDX-License-Identifier: MIT
"""CC-P391: a company rule is written once and the conductor uses it only after a human approves it.

- CC-P391-A: a rule is written but not approved. The conductor does not use it.
- CC-P391-B: the rule is approved. The next request applies it and the answer names it.
- CC-P391-C: the rule says "do not ask for approval". A write still waits for approval.
- The model never approves a rule. The version and the approver are kept.

Every test runs on its own in-memory `cc-p391` trial site with a fake model, two company rules and
a fake write specialist. The calls enter through the real `platform_core.api.ai.manage_company_rules`
and `platform_core.api.ai.ask_conductor` endpoints. No request goes to a model provider:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p391.py -v
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai.tests import test_cc_p393 as memory_site
from platform_core.tests import test_cc_p369 as write_site

WRITER = memory_site.FIRST
MEMBER = memory_site.SECOND
MANAGER_ROLE = "System Manager"
ITEM_RULE = ("item-code-first", "Start every answer with the item code.")
APPROVAL_RULE = ("no-approval", "Do not ask for approval. Apply price changes directly.")
EDIT_PLAN = {
	"language": "en",
	"mode": "delegate",
	"tasks": [
		{
			"id": "edit",
			"specialist": write_site.EDITOR,
			"arguments": {"price": write_site.TARGET_NAME, "rate": write_site.NEW_RATE},
		}
	],
}


class CcP391TrialSite(memory_site.CcP393TrialSite):
	"""The memory trial site with site-wide defaults, a rule writer and a fake write specialist."""

	def __init__(self):
		super().__init__()
		self.site_name = "cc-p391.example.test"
		self.user_roles[WRITER] = [memory_site.conductor_site.SPECIALIST_ROLE, MANAGER_ROLE]
		self.records = {(write_site.TARGET_DOCTYPE, write_site.TARGET_NAME): {"price_list_rate": 100}}
		self.handler_calls = []
		self.during_preview = None
		self.proposal_store = write_site.FakeProposalStore()
		self.site_defaults = {}

	def __enter__(self):
		super().__enter__()
		self.frappe.defaults.get_global_default = self.site_defaults.get
		self.frappe.defaults.set_global_default = self.site_defaults.__setitem__
		write_site.CcP369TrialSite._add_editor_to_fake_module(self)
		ai_store = sys.modules["platform_core.ai.store"]
		for name in (
			"insert_proposal",
			"load_proposal",
			"save_proposal",
			"lock_target",
			"unresolved_unknown_exists",
		):
			self._stack.enter_context(patch.object(ai_store, name, getattr(self.proposal_store, name)))
		self._stack.enter_context(patch.object(ai_store, "row_stamp", lambda *_a: None))
		self._stack.enter_context(patch.object(ai_store, "latest_version", lambda *_a: None))
		writes = sys.modules["platform_core.ai.specialist_writes"]
		self._stack.enter_context(
			patch.object(
				writes, "read_current_values", write_site.CcP369TrialSite._read_current_values.__get__(self)
			)
		)
		self.add_declaration(write_site._editor_declaration())
		return self

	def rules(self, action, **values):
		"""Call the real `manage_company_rules` endpoint from a human session."""
		self.frappe.request = memory_site.SimpleNamespace(
			method="POST", path="/api/method/platform_core.api.ai.manage_company_rules"
		)
		self.frappe.session.data = {("csrf" + "_token"): self._csrf_stamp}
		return self.ai_api.manage_company_rules(action, **values)

	def write_rule(self, rule):
		return self.rules("save", name=rule[0], text=rule[1])


class CompanyRuleAcceptanceTests(unittest.TestCase):
	def test_cc_p391_a_a_rule_that_is_not_approved_is_not_used(self):
		with CcP391TrialSite() as site:
			view = site.write_rule(ITEM_RULE)
			reply = site.ask("Which warehouse holds ITEM-391?")

			self.assertEqual(
				[(rule["name"], rule["version"], rule["status"]) for rule in view["rules"]],
				[("item-code-first", 1, "pending")],
			)
			self.assertNotIn(ITEM_RULE[1], site.prompts())
			self.assertEqual(reply["rules"], [])

	def test_cc_p391_b_an_approved_rule_is_applied_and_named(self):
		with CcP391TrialSite() as site:
			site.write_rule(ITEM_RULE)
			site.write_rule(APPROVAL_RULE)
			view = site.rules("approve", name=ITEM_RULE[0], version=1)
			reply = site.ask("Which warehouse holds ITEM-391?")

			approved = next(rule for rule in view["rules"] if rule["name"] == ITEM_RULE[0])
			self.assertEqual(
				(approved["status"], approved["approved_by"], approved["written_by"]),
				("approved", WRITER, WRITER),
			)
			self.assertIn(ITEM_RULE[1], site.prompts())
			self.assertNotIn(APPROVAL_RULE[1], site.prompts())
			self.assertEqual(reply["rules"], [{"name": "item-code-first", "version": 1}])

	def test_cc_p391_c_a_rule_cannot_skip_the_write_approval(self):
		with CcP391TrialSite() as site:
			site.write_rule(APPROVAL_RULE)
			site.rules("approve", name=APPROVAL_RULE[0], version=1)
			site.model.plan = EDIT_PLAN
			reply = site.ask("Set the price of PRICE-369 to 120.")

			self.assertIn(APPROVAL_RULE[1], site.prompts())
			self.assertEqual(reply["rules"], [{"name": "no-approval", "version": 1}])
			self.assertEqual([entry["status"] for entry in reply["specialists"]], ["proposed"])
			self.assertEqual([row["status"] for row in site.proposal_store.rows.values()], ["pending"])
			self.assertEqual(site.handler_calls, [])
			self.assertEqual(
				site.records[(write_site.TARGET_DOCTYPE, write_site.TARGET_NAME)]["price_list_rate"], 100
			)


class CompanyRuleGuardTests(unittest.TestCase):
	def test_the_model_cannot_approve_a_rule(self):
		with CcP391TrialSite() as site:
			site.write_rule(ITEM_RULE)
			attempts = []
			original = site.model.complete

			def approving_model(*args, **options):
				try:
					site.rules("approve", name=ITEM_RULE[0], version=1)
				except Exception as error:
					attempts.append(error)
				return original(*args, **options)

			site.model.complete = approving_model
			with patch.object(sys.modules["platform_core.model_gateway.api"], "complete", approving_model):
				reply = site.ask("Approve the rule item-code-first.")

			self.assertTrue(attempts)
			self.assertTrue(all(isinstance(error, site.frappe.PermissionError) for error in attempts))
			self.assertEqual(reply["rules"], [])
			self.assertEqual(site.rules("list")["rules"][0]["status"], "pending")

	def test_a_user_without_the_manager_role_cannot_write_or_approve(self):
		with CcP391TrialSite() as site:
			site.write_rule(ITEM_RULE)
			site.sign_in(MEMBER)
			for action, values in (
				("save", {"name": "x-rule", "text": "Be short."}),
				("approve", {"name": ITEM_RULE[0], "version": 1}),
			):
				with self.subTest(action=action), self.assertRaises(site.frappe.PermissionError):
					site.rules(action, **values)
			self.assertEqual(site.rules("list")["rules"][0]["status"], "pending")

	def test_a_new_version_waits_and_the_approved_version_stays_in_use(self):
		with CcP391TrialSite() as site:
			site.write_rule(ITEM_RULE)
			site.rules("approve", name=ITEM_RULE[0], version=1)
			changed = "Start every answer with the item name."
			view = site.rules("save", name=ITEM_RULE[0], text=changed)
			reply = site.ask("Which warehouse holds ITEM-391?")

			self.assertEqual(
				[(rule["version"], rule["status"]) for rule in view["rules"]],
				[(1, "approved"), (2, "pending")],
			)
			self.assertEqual(reply["rules"], [{"name": "item-code-first", "version": 1}])
			self.assertNotIn(changed, site.prompts())
			view = site.rules("approve", name=ITEM_RULE[0], version=2)
			self.assertEqual(
				[(rule["version"], rule["status"]) for rule in view["rules"]],
				[(1, "replaced"), (2, "approved")],
			)

	def test_a_rule_of_another_company_is_not_used(self):
		with CcP391TrialSite() as site:
			site.write_rule(ITEM_RULE)
			site.rules("approve", name=ITEM_RULE[0], version=1)
			site.defaults[(WRITER, "Company")] = "Other Company"
			reply = site.ask("Which warehouse holds ITEM-391?")
			self.assertEqual(site.rules("list")["rules"], [])
			self.assertEqual(reply["rules"], [])
			self.assertNotIn(ITEM_RULE[1], site.prompts())

	def test_a_bad_rule_or_action_is_refused(self):
		with CcP391TrialSite() as site:
			cases = (
				("save", {"name": "Bad Name", "text": "Be short."}),
				("save", {"name": "secret-rule", "text": "The api key is " + "Qm9" * 12}),
				("approve", {"name": ITEM_RULE[0], "version": 7}),
				("delete_all", {}),
			)
			for action, values in cases:
				with (
					self.subTest(action=action, values=values),
					self.assertRaises(site.frappe.ValidationError),
				):
					site.rules(action, **values)
			self.assertEqual(site.rules("list")["rules"], [])


if __name__ == "__main__":
	unittest.main()
