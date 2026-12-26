# SPDX-License-Identifier: AGPL-3.0
"""CC-P252 (G-34): an operator checks which sites are over their disk quota.

The tests call the product HTTP method ``press_tr.api.disk_quota.check_disk_quota``. It needs no
bench. ``frappe`` is a stub with in-memory Press tables: "Site", "Site Usage", "Site Plan" and the
new "PTR Disk Quota Overage". Press's ``get_communication_info`` is a stub that returns the team
address, the way Press falls back to the team owner. ``frappe.sendmail`` only records the e-mail.

The expected values come from the task:

- A: a site uses more disk than its plan allows. Its team gets one warning e-mail.
- B: the check runs twice. The second run sends no e-mail.
- C: the overage started more than 14 days ago. The report lists the site separately.

The check never suspends a site. An operator does that. All sites, teams and addresses are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p252.py' -v
"""

import importlib.util
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

OVERAGE = "PTR Disk Quota Overage"
TODAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 10, 0, 0)
OPERATOR = "operator@example.test"
# Press keeps the plan limits in MiB. The made-up plan allows 5 GB of files.
PLAN = "press-tr-starter"
LIMIT_MIB = 5 * 1024
EMAIL_KIND = "ptr_disk_quota_exceeded"
LOGIC_MODULES = ("press_tr.disk_quota", "press_tr.outbound_email.messages")


class PermissionDenied(Exception):
	pass


class ValidationFailed(Exception):
	pass


class DuplicateEntry(Exception):
	pass


def expect(condition, message):
	if not condition:
		raise AssertionError(message)


class FakePress:
	"""One made-up Press site: its tables, the user's roles and the e-mails it queued."""

	def __init__(self, roles=("System Manager",)):
		self.roles = set(roles)
		self.sites = {}
		self.usage = {}
		self.plans = {PLAN: {"max_storage_usage": LIMIT_MIB}}
		self.teams = {}
		self.overages = {}
		self.sent = []
		self.suspended = []
		self.locked = []
		self.overage_write_denied = False

	def add_site(self, name, team, *, public, private, status="Active", plan=PLAN):
		self.sites[name] = {"name": name, "team": team, "plan": plan, "status": status}
		self.teams.setdefault(team, f"owner@{team}.example.test")
		# The latest "Site Usage" record of the site, in MiB.
		self.usage[name] = {"public": public, "private": private, "database": 50}

	def module(self):
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.ValidationError = ValidationFailed
		frappe.DuplicateEntryError = DuplicateEntry
		frappe._ = lambda text, context=None: text
		frappe.whitelist = lambda **_options: lambda function: function
		frappe.session = SimpleNamespace(user=OPERATOR)
		frappe.flags = SimpleNamespace()

		def only_for(role):
			if role not in self.roles:
				raise PermissionDenied(role)

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None):
			filters = filters or {}
			if doctype == "Site":
				expect(filters.get("status") == ["!=", "Archived"], "the check must skip archived sites")
				rows = [row for row in self.sites.values() if row["status"] != "Archived"]
				if "name" in filters:
					rows = [row for row in rows if row["name"] > filters["name"][1]]
				rows = sorted(rows, key=lambda row: row["name"])[:limit]
				return [{field: row[field] for field in fields} for row in rows]
			if doctype == "Site Usage":
				expect(order_by == "creation desc" and limit == 1, "the check must read the latest usage")
				usage = self.usage.get(filters["site"])
				return [{field: usage[field] for field in fields}] if usage else []
			raise AssertionError(f"unexpected list {doctype}")

		def get_value(doctype, name, fields, as_dict=False, for_update=False):
			if doctype == "Site Plan":
				return self.plans.get(name, {}).get(fields)
			if doctype == OVERAGE:
				expect(for_update, "the check must lock the overage row before it decides")
				self.locked.append(name)
				row = self.overages.get(name)
				return SimpleNamespace(**{field: row.get(field) for field in fields}) if row else None
			raise AssertionError(f"unexpected value {doctype}")

		def set_value(doctype, name, values):
			expect(doctype == OVERAGE, f"the check must not change {doctype}")
			self.overages[name].update(values)

		def get_doc(values):
			expect(values.get("doctype") == OVERAGE, "the check creates only overage records")

			def insert():
				if values["site"] in self.overages:
					raise DuplicateEntry(values["site"])
				self.overages[values["site"]] = dict(values)

			return SimpleNamespace(insert=insert)

		def delete_doc(doctype, name):
			expect(doctype == OVERAGE, f"the check must not delete {doctype}")
			del self.overages[name]

		def sendmail(**kwargs):
			self.sent.append(kwargs)

		def log_error(title=None, message=None):
			raise AssertionError(f"unexpected error log: {title}: {message}")

		def has_permission(doctype, ptype):
			expect((doctype, ptype) == (OVERAGE, "write"), "the endpoint must check the overage write right")
			return "System Manager" in self.roles and not self.overage_write_denied

		def throw(message, exc=None):
			raise (exc or ValidationFailed)(message)

		frappe.only_for = only_for
		frappe.has_permission = has_permission
		frappe.throw = throw
		frappe.get_all = get_all
		frappe.get_doc = get_doc
		frappe.delete_doc = delete_doc
		frappe.sendmail = sendmail
		frappe.log_error = log_error
		frappe.db = SimpleNamespace(get_value=get_value, set_value=set_value)

		frappe_utils = ModuleType("frappe.utils")
		frappe_utils.today = lambda: TODAY.isoformat()
		# The endpoint asks only for today's date.
		frappe_utils.getdate = lambda: TODAY
		frappe_utils.now_datetime = lambda: NOW
		frappe.utils = frappe_utils

		# Press's own lookup. Without a site contact Press sends to the team owner.
		communication = ModuleType("press.press.doctype.communication_info.communication_info")

		def get_communication_info(channel, communication_type, resource_type, resource_name):
			expect(
				(channel, communication_type, resource_type) == ("Email", "Site Activity", "Site"), "lookup"
			)
			return [self.teams[self.sites[resource_name]["team"]]]

		communication.get_communication_info = get_communication_info
		return {
			"frappe": frappe,
			"frappe.utils": frappe_utils,
			"press.press.doctype.communication_info.communication_info": communication,
		}


def call_check(press):
	"""Call the product HTTP method with the stub ``frappe`` of one made-up Press site.

	``press_tr.api`` imports the whole sign-in stack in its package file. The test loads the
	method's own file, ``api/disk_quota.py``, so only that file and the check module run.
	"""
	modules = press.module()
	package = ModuleType("press_tr.api")
	package.__path__ = [str(APP / "press_tr" / "api")]
	modules["press_tr.api"] = package
	with patch.dict(sys.modules, modules):
		for name in LOGIC_MODULES:
			sys.modules.pop(name, None)
		spec = importlib.util.spec_from_file_location(
			"press_tr.api.disk_quota", APP / "press_tr" / "api" / "disk_quota.py"
		)
		endpoint = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(endpoint)
		try:
			return endpoint.check_disk_quota()
		finally:
			for name in LOGIC_MODULES:
				sys.modules.pop(name, None)


class DiskQuotaCheckTest(unittest.TestCase):
	def test_cc_p252_a_site_over_its_disk_quota_warns_its_team(self):
		press = FakePress()
		# 4000 + 2000 MiB of files is more than the 5120 MiB of the plan.
		press.add_site("over.example.test", "team-a", public=4000, private=2000)
		press.add_site("fits.example.test", "team-b", public=1000, private=500)

		report = call_check(press)

		self.assertEqual(len(press.sent), 1)
		mail = press.sent[0]
		self.assertEqual(mail["recipients"], ["owner@team-a.example.test"])
		self.assertEqual(mail["template"], EMAIL_KIND)
		self.assertEqual(mail["args"]["site_name"], "over.example.test")
		self.assertEqual(mail["reference_doctype"], "Site")
		self.assertEqual(mail["reference_name"], "over.example.test")
		self.assertEqual(report["warned"], ["over.example.test"])
		self.assertEqual([row["site"] for row in report["over_quota"]], ["over.example.test"])
		self.assertEqual(report["over_quota"][0]["used_mib"], 6000)
		self.assertEqual(report["over_quota"][0]["limit_mib"], LIMIT_MIB)
		self.assertEqual(report["over_14_days"], [])
		# The first day of the overage is stored. The site stays active.
		self.assertEqual(press.overages["over.example.test"]["started_on"], TODAY)
		self.assertEqual(press.overages["over.example.test"]["team"], "team-a")
		self.assertEqual(press.sites["over.example.test"]["status"], "Active")
		self.assertNotIn("fits.example.test", press.overages)

	def test_cc_p252_b_second_run_sends_no_second_warning(self):
		press = FakePress()
		press.add_site("over.example.test", "team-a", public=6000, private=0)

		first = call_check(press)
		second = call_check(press)

		self.assertEqual(first["warned"], ["over.example.test"])
		self.assertEqual(second["warned"], [])
		self.assertEqual(len(press.sent), 1)
		self.assertEqual([row["site"] for row in second["over_quota"]], ["over.example.test"])
		# The second run keeps the first day of the overage.
		self.assertEqual(press.overages["over.example.test"]["started_on"], TODAY)

	def test_cc_p252_c_overage_older_than_14_days_is_listed_separately(self):
		press = FakePress()
		press.add_site("old.example.test", "team-a", public=6000, private=0)
		press.add_site("new.example.test", "team-b", public=5500, private=0)
		press.add_site("edge.example.test", "team-c", public=5200, private=0)
		started = TODAY - timedelta(days=15)
		press.overages["old.example.test"] = {
			"site": "old.example.test",
			"team": "team-a",
			"started_on": started,
			"warned_at": datetime(2026, 12, 10, 9, 0, 0),
		}
		# Exactly 14 days is not past the 14 days yet.
		press.overages["edge.example.test"] = {
			"site": "edge.example.test",
			"team": "team-c",
			"started_on": TODAY - timedelta(days=14),
			"warned_at": datetime(2026, 12, 11, 9, 0, 0),
		}

		report = call_check(press)

		self.assertEqual([row["site"] for row in report["over_14_days"]], ["old.example.test"])
		self.assertEqual(report["over_14_days"][0]["started_on"], started.isoformat())
		self.assertEqual(report["over_14_days"][0]["days_over"], 15)
		self.assertEqual(
			[row["site"] for row in report["over_quota"]], ["edge.example.test", "new.example.test"]
		)
		# Only the new overage is warned. The check never suspends a site.
		self.assertEqual(report["warned"], ["new.example.test"])
		self.assertEqual({site["status"] for site in press.sites.values()}, {"Active"})
		self.assertEqual(press.suspended, [])

	def test_cc_p252_site_back_under_its_quota_closes_the_overage(self):
		press = FakePress()
		press.add_site("cleaned.example.test", "team-a", public=1000, private=0)
		press.overages["cleaned.example.test"] = {
			"site": "cleaned.example.test",
			"team": "team-a",
			"started_on": TODAY - timedelta(days=3),
			"warned_at": datetime(2026, 12, 22, 9, 0, 0),
		}

		report = call_check(press)

		self.assertEqual(report["resolved"], ["cleaned.example.test"])
		self.assertNotIn("cleaned.example.test", press.overages)
		self.assertEqual(press.sent, [])

	def test_cc_p252_plan_without_limit_and_archived_site_are_skipped(self):
		press = FakePress()
		press.plans["press-tr-open"] = {"max_storage_usage": 0}
		press.add_site("open.example.test", "team-a", public=90000, private=0, plan="press-tr-open")
		press.add_site("gone.example.test", "team-b", public=90000, private=0, status="Archived")

		report = call_check(press)

		self.assertEqual(report["over_quota"], [])
		self.assertEqual(press.sent, [])
		self.assertEqual(press.overages, {})

	def test_cc_p252_user_without_operator_role_is_refused(self):
		press = FakePress(roles=())
		press.add_site("over.example.test", "team-a", public=6000, private=0)

		with self.assertRaises(PermissionDenied):
			call_check(press)
		self.assertEqual(press.sent, [])
		self.assertEqual(press.overages, {})

	def test_cc_p252_operator_without_overage_write_right_is_refused(self):
		press = FakePress()
		press.overage_write_denied = True
		press.add_site("over.example.test", "team-a", public=6000, private=0)

		with self.assertRaises(PermissionDenied):
			call_check(press)
		self.assertEqual(press.sent, [])
		self.assertEqual(press.overages, {})


if __name__ == "__main__":
	unittest.main()
