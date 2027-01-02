# SPDX-License-Identifier: MIT
"""CC-P707: a support ticket goes to its Helpdesk team through the built-in assignment rule.

- CC-P707-A: the customer API sets the routed queue's `HD Team` on the new `HD Ticket`. The
  `Assignment Rule` that Helpdesk v16.4.0 creates for the team then assigns the ticket once.
- CC-P707-B: after setup, an agent outside the ticket's team cannot open the ticket or its customer.

Helpdesk is not installed here. The stand-ins follow Helpdesk v16.4.0 (`251c77e`): `HD Team`
creates the rule `status == 'Open' and agent_group == <team>`, Frappe's rule assigns only an
unassigned document, and `hd_ticket._agent_has_permission` reads the two `HD Settings` flags.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p707 -v)
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests import test_cc_p315 as routing_trial
from platform_core.tests.test_cc_p384 import FakePermissionError
from platform_core.tests.test_cc_p387 import SupportAgentTrialCase, SupportTrialSite

TR_TEAM, GLOBAL_TEAM = "Turkish Support", "Global Support"
MEMBER, OUTSIDER = "uye@cc-p707.example.test", "disari@cc-p707.example.test"
TEAM_TICKET, UNTEAMED_TICKET = "HD-P707-0001", "HD-P707-0002"


class HelpdeskTeamRules:
	"""Tickets, teams and the assignment rules of Helpdesk teams on the trial site."""

	def __init__(self) -> None:
		self.teams = {TR_TEAM: {"disabled": 0, "users": ["tr-agent@cc-p707.example.test"]}}
		self.teams[GLOBAL_TEAM] = {"disabled": 0, "users": ["global-agent@cc-p707.example.test"]}
		self.tickets: dict[str, SimpleNamespace] = {}
		self.assignments: list[tuple[str, str]] = []

	def apply_rule(self, doc: SimpleNamespace) -> None:
		if any(ticket == doc.name for ticket, _user in self.assignments):
			return
		team = self.teams.get(doc.get("agent_group") or "")
		if doc.status == "Open" and team and not team["disabled"] and team["users"]:
			self.assignments.append((doc.name, team["users"][0]))

	def get_doc(self, fields: dict) -> SimpleNamespace:
		doc = SimpleNamespace(**fields, name="", modified="", check_permission=lambda ptype: None)
		doc.get = lambda key, default=None: getattr(doc, key, default)

		def insert() -> SimpleNamespace:
			doc.name = f"HD-P707-{len(self.tickets) + 1:04d}"
			self.tickets[doc.name] = doc
			self.apply_rule(doc)  # after_insert
			self.apply_rule(doc)  # on_update
			return doc

		doc.insert = insert
		return doc


class TestCcP707TeamAssignment(unittest.TestCase):
	def test_cc_p707_a_new_ticket_goes_to_the_queue_team_and_is_assigned_once(self):
		config = routing_trial.two_fake_queues_config()
		config["queues"][0]["helpdesk_team"] = TR_TEAM
		config["queues"][1]["helpdesk_team"] = GLOBAL_TEAM
		rules = HelpdeskTeamRules()
		gateway = routing_trial.support_harness.customer_support.FrappeHelpdeskTicketGateway()
		with routing_trial.open_cc_p315_trial(queue_config=config, helpdesk=gateway) as trial:
			runtime, read_value = trial.frappe_runtime, trial.frappe_runtime.db.get_value

			def get_value(doctype, filters, fieldname=None, **kwargs):
				if doctype == "HD Team":
					return rules.teams.get(filters, {}).get(fieldname)
				return read_value(doctype, filters, fieldname, **kwargs)

			body = {"subject": "Fatura sorusu", "description": "Aralik faturasi eksik."}
			customer = "ayse@cc-p315.example.test"
			with (
				patch.object(runtime, "get_doc", rules.get_doc, create=True),
				patch.object(runtime.db, "get_value", get_value),
			):
				day = datetime(2026, 12, 28, 8, 30, tzinfo=UTC)
				trial.switch_request(user=customer, moment=day, idempotency_key=str(uuid4()), payload=body)
				created = trial.support_api.create_ticket(**body)
				self.assertEqual(rules.tickets[created["name"]].agent_group, TR_TEAM)
				self.assertEqual(rules.assignments, [(created["name"], "tr-agent@cc-p707.example.test")])
				trial.support_api.create_ticket(**body)
				self.assertEqual(len(rules.tickets), 1)

				night = datetime(2026, 12, 28, 20, 30, tzinfo=UTC)
				trial.switch_request(user=customer, moment=night, idempotency_key=str(uuid4()), payload=body)
				late = trial.support_api.create_ticket(**body)
				self.assertEqual(rules.tickets[late["name"]].agent_group, GLOBAL_TEAM)
				self.assertIn((late["name"], "global-agent@cc-p707.example.test"), rules.assignments)

				rules.teams[GLOBAL_TEAM]["disabled"] = 1
				trial.switch_request(user=customer, moment=night, idempotency_key=str(uuid4()), payload=body)
				unrouted = trial.support_api.create_ticket(**body)
				self.assertFalse(rules.tickets[unrouted["name"]].agent_group)
				self.assertEqual(len(rules.assignments), 2)


class TeamRestrictedSite(SupportTrialSite):
	"""The `cc-p387` trial site with one Helpdesk team and the default `HD Settings` flags."""

	def __init__(self) -> None:
		super().__init__()
		self.tables["HD Team"] = {TR_TEAM: {"name": TR_TEAM, "users": [{"user": MEMBER}]}}
		for ticket, team in ((TEAM_TICKET, TR_TEAM), (UNTEAMED_TICKET, "")):
			self.tables["HD Ticket"][ticket] = {
				"doctype": "HD Ticket",
				"name": ticket,
				"subject": "Musteri yazisi",
				"status": "Open",
				"customer": "Musteri A",
				"agent_group": team,
			}
		# The Helpdesk v16.4.0 defaults are 0 and 0; the second flag is on to show that setup clears it.
		self.hd_settings = {
			"restrict_tickets_by_agent_group": 0,
			"do_not_restrict_tickets_without_an_agent_group": 1,
		}
		for agent in (MEMBER, OUTSIDER):
			self.roles[agent] = ["Agent"]
			self.permissions[agent] = {"HD Ticket": {"read"}}
		self.assigned = set()
		self.unrestricted = set()

	def has_permission(self, doctype, ptype="read", doc=None, user=None, throw=False, **_kwargs):
		caller = user or self.user
		allowed = ptype in self.permissions.get(caller, {}).get(doctype, set())
		settings = self.hd_settings
		restricted = settings["restrict_tickets_by_agent_group"]
		if allowed and doctype == "HD Ticket" and doc is not None and restricted:
			team = doc.get("agent_group")
			members = [row["user"] for row in self.tables["HD Team"].get(team, {}).get("users", [])]
			open_unteamed = not team and settings["do_not_restrict_tickets_without_an_agent_group"]
			allowed = bool(open_unteamed) or caller in members or caller in self.assigned or caller in self.unrestricted
		if not allowed and throw:
			raise FakePermissionError("Not permitted.")
		return allowed

	def runtime_modules(self):
		modules = super().runtime_modules()
		db = modules["frappe"].db
		def exists(doctype, name=None):
			if doctype == "HD Team Member":
				return name == {"parenttype": "HD Team", "parentfield": "users", "parent": TR_TEAM, "user": MEMBER}
			return doctype == "DocType" and name in {"HD Ticket", "HD Settings"}

		db.exists = exists
		db.get_single_value = lambda doctype, field: self.hd_settings[field]
		db.set_single_value = lambda doctype, field, flag: self.hd_settings.__setitem__(field, flag)
		custom_field = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
		custom_field.create_custom_field = lambda doctype, definition: None
		for name in ("frappe.custom", "frappe.custom.doctype", "frappe.custom.doctype.custom_field"):
			modules[name] = types.ModuleType(name)
		modules[custom_field.__name__] = custom_field
		return modules


class TestCcP707TeamBoundary(SupportAgentTrialCase):
	def test_assignment_and_broad_helpdesk_permissions_do_not_replace_membership(self):
		for permission in ("assigned", "unrestricted"):
			site = TeamRestrictedSite()
			site.user = OUTSIDER
			site.hd_settings["restrict_tickets_by_agent_group"] = 1
			getattr(site, permission).add(OUTSIDER)
			self.assertTrue(site.has_permission("HD Ticket", doc=site.tables["HD Ticket"][TEAM_TICKET]))
			with self.subTest(permission=permission), self.assertRaises(FakePermissionError):
				self.open_ticket(site, TEAM_TICKET)

	def test_cc_p707_b_agent_outside_the_team_cannot_open_the_ticket_or_customer(self):
		site = TeamRestrictedSite()
		site.user = OUTSIDER
		self.assertTrue(site.has_permission("HD Ticket", doc=site.tables["HD Ticket"][TEAM_TICKET]))
		with self.assertRaises(FakePermissionError):
			self.open_ticket(site, TEAM_TICKET)

		with patch.dict(sys.modules, site.runtime_modules()):
			importlib.reload(importlib.import_module("platform_core.setup.support")).ensure_fields("helpdesk")

		for ticket in (TEAM_TICKET, UNTEAMED_TICKET):
			with self.assertRaises(FakePermissionError) as refusal:
				self.open_ticket(site, ticket)
			self.assertEqual(refusal.exception.http_status_code, 403)
			self.assertNotIn("Musteri", str(refusal.exception))
		site.user = MEMBER
		shown = self.open_ticket(site, TEAM_TICKET)
		self.assertEqual((shown["name"], shown["customer_name"]), (TEAM_TICKET, "Musteri A"))


if __name__ == "__main__":
	unittest.main()
