# SPDX-License-Identifier: MIT
"""CC-P711: bulk email to an Email Group reaches only consenting recipients.

Each tenant is a fake Frappe site that keeps Email Group Member, Email Unsubscribe and Email
Queue rows in memory. Lookups ignore letter case like the MariaDB collation. The outbound block
list is the real `notification_email_blocked` hook of CC-P243 with a fake store behind it.
"""

import fnmatch
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

GROUP = "Spring Offers"


def _match(stored, wanted):
	if isinstance(wanted, tuple):
		op, arg = wanted
		if op == "in":
			return str(stored).casefold() in {str(choice).casefold() for choice in arg}
		if op == "!=":
			return stored != arg
		if op == "like":
			return fnmatch.fnmatch(str(stored).casefold(), str(arg).casefold().replace("%", "*"))
	return str(stored).casefold() == str(wanted).casefold()


class TenantSite(SimpleNamespace):
	"""One tenant database. Nothing is shared between two instances."""

	ValidationError = ValueError

	def __init__(self, name, blocked=()):
		super().__init__(**{"_": str})  # frappe._ translates nothing here.
		self.local = SimpleNamespace(site=name)
		self.tables = {"Email Group Member": [], "Email Unsubscribe": [], "Email Queue": [], "Email Queue Recipient": []}
		self.blocked = {email.casefold() for email in blocked}
		self.allowed = True
		self.db = SimpleNamespace(delete=self._delete)

	def rows(self, doctype, filters):
		return [row for row in self.tables[doctype] if all(_match(row.get(key), val) for key, val in filters.items())]

	def get_all(self, doctype, filters=None, fields=None, pluck=None, **kwargs):
		found = self.rows(doctype, filters or {})
		return [row[pluck] for row in found] if pluck else [SimpleNamespace(**row) for row in found]

	def _delete(self, doctype, filters):
		doomed = self.rows(doctype, filters)
		self.tables[doctype] = [row for row in self.tables[doctype] if row not in doomed]

	def has_permission(self, doctype, ptype="read", doc=None, throw=False):
		if not self.allowed and throw:
			raise PermissionError(doctype)
		return self.allowed

	def sendmail(self, recipients, reference_doctype=None, reference_name=None, **kwargs):
		name = f"queue-{len(self.tables['Email Queue']) + 1}"
		self.tables["Email Queue"].append(
			{"name": name, "status": "Not Sent", "reference_doctype": reference_doctype, "reference_name": reference_name}
		)
		for index, email in enumerate(recipients):
			self.tables["Email Queue Recipient"].append(
				{"name": f"{name}-{index}", "parent": name, "recipient": email, "status": "Not Sent"}
			)

	def pending(self):
		return [row["recipient"] for row in self.tables["Email Queue Recipient"] if row["status"] != "Sent"]

	def get_hooks(self, key=None):
		return {"notification_email_blocked": ["tenant.is_blocked"], "doc_events": self.registry.doc_events}[key]

	def get_attr(self, path):
		if path == "tenant.is_blocked":
			return lambda email: email.strip().casefold() in self.blocked
		module, attr = path.rsplit(".", 1)
		return getattr(importlib.import_module(module), attr)

	def fire(self, doctype, event, doc):
		for path in [self.get_hooks("doc_events")[doctype][event]]:
			self.get_attr(path)(doc, event)


class ConsentFilterTest(unittest.TestCase):
	def use(self, site):
		self.enterContext(patch.dict(sys.modules, {"frappe": site}))
		for name in ("platform_core.bulk_email_consent", "platform_core.notification_email", "platform_core.hooks"):
			sys.modules.pop(name, None)
		site.registry = importlib.import_module("platform_core.hooks")
		return importlib.import_module("platform_core.bulk_email_consent")

	def tenant(self, name, members, blocked=()):
		site = TenantSite(name, blocked)
		for email, unsubscribed in members:
			site.tables["Email Group Member"].append({"email_group": GROUP, "email": email, "unsubscribed": unsubscribed})
		return site

	def test_permitted_duplicate_and_left_addresses_leave_one_target(self):
		members = [
			("ayse@tenant-a.test", 0),
			(" AYSE@tenant-a.test", 0),
			("mehmet@tenant-a.test", 0),
			("Mehmet@Tenant-A.test", 1),
			("zeynep@tenant-a.test", 0),
			("can@tenant-a.test", 0),
			("ali@tenant-a.test", 0),
		]
		site_a = self.tenant("a.test", members, blocked=["ali@tenant-a.test"])
		site_a.tables["Email Unsubscribe"] += [
			{"email": "zeynep@tenant-a.test", "global_unsubscribe": 1},
			{"email": "can@tenant-a.test", "reference_doctype": "Email Group", "reference_name": GROUP},
		]
		site_b = self.tenant("b.test", members)
		site_b.tables["Email Unsubscribe"].append({"email": "ayse@tenant-a.test", "global_unsubscribe": 1})
		consent = self.use(site_a)
		self.assertEqual(consent.queue_group_email(GROUP, subject="Offer", message="<p>Offer</p>"), ["ayse@tenant-a.test"])
		self.assertEqual(site_a.pending(), ["ayse@tenant-a.test"])
		self.assertEqual(site_b.pending(), [])
		site_a.allowed = False
		with self.assertRaises(PermissionError):
			consent.queue_group_email(GROUP, subject="Offer", message="<p>Offer</p>")
		self.assertEqual(len(site_a.tables["Email Queue"]), 1)

	def test_recipient_who_leaves_after_queueing_is_not_sent(self):
		members = [(f"user{index}@tenant-a.test", 0) for index in range(4)]
		site_a = self.tenant("a.test", members)
		site_b = self.tenant("b.test", members)
		consent = self.use(site_b)
		consent.queue_group_email(GROUP, subject="Offer", message="<p>Offer</p>")
		sys.modules.pop("platform_core.bulk_email_consent")
		consent = self.use(site_a)
		consent.queue_group_email(GROUP, subject="Offer", message="<p>Offer</p>")
		site_a.tables["Email Queue Recipient"][0]["status"] = "Sent"
		site_a.fire("Email Group Member", "on_update", SimpleNamespace(email="USER1@tenant-a.test", email_group=GROUP, unsubscribed=1))
		site_a.fire("Email Group Member", "on_update", SimpleNamespace(email="user2@tenant-a.test", email_group=GROUP, unsubscribed=0))
		leave = {"email": "user3@tenant-a.test", "reference_doctype": "Email Group", "reference_name": GROUP}
		site_a.fire("Email Unsubscribe", "after_insert", SimpleNamespace(global_unsubscribe=0, **leave))
		site_a.fire("Email Unsubscribe", "after_insert", SimpleNamespace(email="user0@tenant-a.test", global_unsubscribe=1))
		self.assertEqual(site_a.pending(), ["user2@tenant-a.test"])
		self.assertEqual([row["status"] for row in site_a.tables["Email Queue Recipient"]], ["Sent", "Not Sent"])
		self.assertEqual(len(site_b.pending()), 4)


if __name__ == "__main__":
	unittest.main()
