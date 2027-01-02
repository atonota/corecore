# SPDX-License-Identifier: MIT
"""CC-P709 (HYB-MKT01): a customer journey runs on the ready ERPNext campaign schedule.

The tests call the whitelisted endpoint `start_campaign_journey`. No bench exists here, so a
stand-in `frappe` module serves two tenant sites (`mkt01-a`, `mkt01-b`) with an allowed and a
denied role. The stand-in copies ERPNext 16.64.1 `erpnext/crm/doctype/email_campaign/
email_campaign.py`: `validate` (start date, end date from the longest step, consent, duplicate,
status) and `send_email_to_leads_or_contacts` with `send_mail` (one step on its day, no mail when
the Contact has `unsubscribed`). The CRM workspace of site A is hidden in every test.
"""

import importlib
import sys
import types
import unittest
from datetime import date, timedelta
from unittest.mock import patch

START = date(2027, 3, 1)
STEPS = [{"send_after_days": 0, "email_template": "Welcome"}, {"send_after_days": 3, "email_template": "Follow Up"}]
ALLOWED, DENIED = "Sales Manager", "Sales Clerk"


class ValidationError(Exception):
	pass


class PermissionError_(Exception):
	pass


class Doc(dict):
	def __init__(self, site, values):
		super().__init__(values)
		self.site = site

	def __getattr__(self, key):
		return self.get(key)

	def check_permission(self, ptype):
		if self.site.role != ALLOWED or self.get("foreign"):
			raise PermissionError_(f"{ptype} {self['doctype']}")

	def insert(self):
		site = self.site
		if site.role != ALLOWED:
			raise PermissionError_(f"create {self['doctype']}")
		start = date.fromisoformat(self["start_date"])
		if start < site.today:
			raise ValidationError("Start Date cannot be before the current date")
		self["end_date"] = start + timedelta(days=max(s["send_after_days"] for s in site.tables["Campaign"][self["campaign_name"]]))
		contact = site.tables["Contact"][self["recipient"]]
		if not contact["email_id"]:
			raise ValidationError("Please set a primary email ID")
		if contact["unsubscribed"]:
			raise ValidationError("has unsubscribed from emails")
		for row in site.tables["Email Campaign"].values():
			if (row["campaign_name"], row["recipient"], row["status"]) in (
				(self["campaign_name"], self["recipient"], "Scheduled"), (self["campaign_name"], self["recipient"], "In Progress")):
				raise ValidationError("The Campaign already exists")
		self["status"] = "Scheduled" if start > site.today else "In Progress"
		self["name"] = f"EC-{len(site.tables['Email Campaign']) + 1}"
		site.tables["Email Campaign"][self["name"]] = {k: v for k, v in self.items() if k != "doctype"}
		return self


class Site:
	def __init__(self, name, role=ALLOWED):
		self.name, self.role, self.today, self.sent = name, role, START, []
		self.tables = {
			"Contact": {
				"Ada Demo": {"email_id": f"ada@{name}.example.test", "unsubscribed": 0},
				"Bo Other": {"email_id": "bo@example.test", "unsubscribed": 0, "foreign": 1},
			},
			"Contact Email": [{"parent": "Ada Demo", "parenttype": "Contact", "email_id": f"ada@{name}.example.test"}],
			"CRM Deal": {
				"CRM-DEAL-1": {"contacts": [{"contact": "Ada Demo", "is_primary": 1}]},
				"CRM-DEAL-2": {"contacts": [{"contact": "Ada Demo", "is_primary": 1}], "foreign": 1},
			},
			"CRM Lead": {"CRM-LEAD-1": {"email": f"ada@{name}.example.test"}, "CRM-LEAD-2": {"email": "new@example.test"}},
			"Campaign": {"Spring": STEPS},
			"Email Campaign": {},
			"Lead": {},
			"Workspace": {"CRM": {"is_hidden": 1}},
		}

	def run_erpnext_day(self, day):
		"""Copy of `send_email_to_leads_or_contacts` and `send_mail` of ERPNext 16.64.1."""
		for row in self.tables["Email Campaign"].values():
			start = date.fromisoformat(row["start_date"])
			if row["status"] == "Unsubscribed" or not start <= day <= row["end_date"]:
				continue
			for step in self.tables["Campaign"][row["campaign_name"]]:
				contact = self.tables[row["email_campaign_for"]][row["recipient"]]
				if start + timedelta(days=step["send_after_days"]) == day and not contact["unsubscribed"]:
					self.sent.append((day, step["email_template"], contact["email_id"]))


def fake_frappe():
	module = types.ModuleType("frappe")
	module.site = None
	module.ValidationError, module.PermissionError = ValidationError, PermissionError_
	setattr(module, "_", str)
	module.whitelist = lambda **kwargs: (lambda fn: fn)

	def has_permission(doctype, ptype, throw=False):
		return module.site.role == ALLOWED

	def throw(message, exc=ValidationError):
		raise exc(message)

	def get_doc(doctype, name=None):
		if isinstance(doctype, dict):
			return Doc(module.site, doctype)
		return Doc(module.site, {"doctype": doctype, "name": name, **module.site.tables[doctype][name]})

	def get_value(doctype, filters, field):
		rows = [r for r in module.site.tables[doctype] if all(r.get(k) == v for k, v in filters.items())]
		return rows[0][field] if rows else None

	module.throw, module.get_doc, module.has_permission = throw, get_doc, has_permission
	module.db = types.SimpleNamespace(get_value=get_value)
	return module


FRAPPE = fake_frappe()
with patch.dict(sys.modules, {"frappe": FRAPPE}):
	api = importlib.import_module("erpnext_bridge.api.campaign_journey")


class TestCampaignJourney(unittest.TestCase):
	def start(self, site, doctype, name):
		FRAPPE.site = site
		return api.start_campaign_journey("Spring", doctype, name, START.isoformat())

	def run_days(self, site, days=5, revoke_after=None):
		for offset in range(days):
			if revoke_after is not None and offset > revoke_after:
				site.tables["Contact"]["Ada Demo"]["unsubscribed"] = 1
			site.run_erpnext_day(START + timedelta(days=offset))

	def test_deal_runs_two_steps_with_crm_menu_hidden(self):
		site_a, site_b = Site("mkt01-a"), Site("mkt01-b")
		reply = self.start(site_a, "CRM Deal", "CRM-DEAL-1")
		self.run_days(site_a)
		self.run_days(site_b)
		self.assertEqual((reply["contact"], reply["status"], reply["end_date"]), ("Ada Demo", "In Progress", "2027-03-04"))
		self.assertEqual(site_a.sent, [(START, "Welcome", "ada@mkt01-a.example.test"),
			(START + timedelta(days=3), "Follow Up", "ada@mkt01-a.example.test")])
		self.assertEqual((site_b.sent, site_b.tables["Email Campaign"]), ([], {}))
		self.assertEqual(site_a.tables["Workspace"]["CRM"]["is_hidden"], 1)

	def test_lead_reuses_contact_and_revoked_consent_stops_second_step(self):
		site = Site("mkt01-a")
		self.start(site, "CRM Lead", "CRM-LEAD-1")
		self.run_days(site, revoke_after=0)
		self.assertEqual(site.sent, [(START, "Welcome", "ada@mkt01-a.example.test")])
		self.assertEqual((len(site.tables["Contact"]), site.tables["Lead"]), (2, {}))
		self.assertEqual([r["recipient"] for r in site.tables["Email Campaign"].values()], ["Ada Demo"])
		with self.assertRaisesRegex(ValidationError, "unsubscribed"):
			self.start(site, "Contact", "Ada Demo")

	def test_denied_role_and_lead_without_contact_write_nothing(self):
		denied, site = Site("mkt01-a", role=DENIED), Site("mkt01-b")
		with self.assertRaises(PermissionError_):
			self.start(denied, "CRM Deal", "CRM-DEAL-1")
		with self.assertRaisesRegex(ValidationError, "does not copy CRM records"):
			self.start(site, "CRM Lead", "CRM-LEAD-2")
		with self.assertRaises(ValidationError):
			self.start(site, "Lead", "LEAD-1")
		for one in (denied, site):
			self.assertEqual((one.tables["Email Campaign"], one.tables["Lead"], len(one.tables["Contact"])), ({}, {}, 2))
		self.start(site, "Contact", "Ada Demo")
		with self.assertRaisesRegex(ValidationError, "already exists"):
			self.start(site, "CRM Deal", "CRM-DEAL-1")

	def test_start_campaign_journey_guest_denied(self):
		guest = Site("mkt01-a", role="Guest")
		for doctype, name in (("CRM Deal", "CRM-DEAL-1"), ("Contact", "Ada Demo")):
			with self.assertRaises(PermissionError_):
				self.start(guest, doctype, name)
		self.assertEqual((guest.tables["Email Campaign"], guest.sent), ({}, []))

	def test_start_campaign_journey_foreign_data_denied(self):
		site = Site("mkt01-a")
		for doctype, name in (("CRM Deal", "CRM-DEAL-2"), ("Contact", "Bo Other")):
			with self.assertRaises(PermissionError_):
				self.start(site, doctype, name)
		self.run_days(site)
		self.assertEqual((site.tables["Email Campaign"], site.sent), ({}, []))


if __name__ == "__main__":
	unittest.main()
