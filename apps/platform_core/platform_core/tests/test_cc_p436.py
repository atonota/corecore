# SPDX-License-Identifier: MIT
"""CC-P436: the events of one customer join into one company profile.

- CC-P436-A: two modules report the same customer. The events appear in one profile, in order.
- CC-P436-B: two customers only share a name. Their profiles stay apart.
- CC-P436-C: the customer asks for erasure. The profile and its events are deleted.

The tests enter through the SDK path of `platform_core.api.app_modules.call_action`:
`Registry.current()` reads the real `customer_profiles/hooks.py`, then `check_permission` runs the
action as the session user. Frappe is an in-memory stand-in for one tenant site.
"""

import importlib
import itertools
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
APP = REPO / "apps" / "customer_profiles"
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.sdk import Registry  # noqa: E402

PROFILES = "customer_profiles.profiles"
COMPANY = "ornek-as"
OTHER_COMPANY = "baska-as"
USER = "crm.user@ornek.test"
SITE: dict = {}


class FakeValidationError(Exception):
	pass


class _FrappeProxy(types.ModuleType):
	def __getattr__(self, name):
		return getattr(SITE["current"], name)


FRAPPE_PROXY = _FrappeProxy("frappe")
OTHER_HOOKS = {
	"crm": [{"name": "leads", "version": "1.0.0", "actions": ["list_leads"]}],
	"shop": [{"name": "orders", "version": "1.0.0", "actions": ["list_orders"]}],
}


def site(*, contacts, permissions=("read", "write", "delete"), members=((COMPANY, USER),)):
	"""One tenant site. `contacts` maps a Contact name to (full name, emails, phones)."""
	apps = ["frappe", "platform_core", "customer_profiles", "crm", "shop"]
	tables = {
		"CPF Customer Event": [],
		"Contact Email": [{"parent": name, "parenttype": "Contact", "email_id": email}
			for name, (_full, emails, _phones) in contacts.items() for email in emails],
		"Contact Phone": [{"parent": name, "parenttype": "Contact", "phone": phone}
			for name, (_full, _emails, phones) in contacts.items() for phone in phones],
		"PLT Organization Membership": [{"name": f"M{i}", "organization": org, "user": user, "status": "active"}
			for i, (org, user) in enumerate(members)],
	}
	counter = itertools.count()

	def get_all(doctype, filters=None, fields=None, pluck=None, order_by=None):
		rows = [row for row in tables[doctype] if all(row.get(key) == wanted for key, wanted in (filters or {}).items())]
		if order_by:
			rows.sort(key=lambda row: (row["occurred_at"], row["seq"]))
		return [row[pluck] for row in rows] if pluck else [{key: row.get(key) for key in fields} for row in rows]

	def get_doc(values):
		row = {**values, "name": f"EV{next(counter)}", "seq": next(counter)}
		return SimpleNamespace(insert=lambda **_kw: tables[row.pop("doctype")].append(row))

	def set_value(doctype, name, field, new_value):
		next(row for row in tables[doctype] if row["name"] == name)[field] = new_value

	def delete_doc(doctype, name, **_kw):
		tables[doctype][:] = [row for row in tables[doctype] if row["name"] != name]

	def get_hooks(hook, app_name=None):
		if app_name == "customer_profiles":
			return getattr(importlib.import_module("customer_profiles.hooks"), hook, [])
		return OTHER_HOOKS.get(app_name, []) if hook == "sdk_modules" else []

	def get_attr(path):
		module_path, _dot, name = path.rpartition(".")
		return getattr(importlib.import_module(module_path), name)

	def throw(message, exc=None):
		raise (exc or FakeValidationError)(message)

	conf = {"sdk_enabled_apps": ["customer_profiles", "crm", "shop"]}
	fake = SimpleNamespace(
		conf=conf,
		local=SimpleNamespace(site="ornek.test", conf=conf),
		session=SimpleNamespace(user=USER),
		get_installed_apps=lambda **_kw: list(apps),
		get_hooks=get_hooks,
		get_attr=get_attr,
		get_all=get_all,
		get_doc=get_doc,
		delete_doc=delete_doc,
		db=SimpleNamespace(set_value=set_value),
		has_permission=lambda doctype, ptype="read", doc=None, **_kw: doctype == "Contact" and ptype in permissions,
		throw=throw,
		ValidationError=FakeValidationError,
		tables=tables,
		contacts=contacts,
	)
	vars(fake)["_"] = str
	return fake


@contextmanager
def on_site(fake):
	SITE["current"] = fake
	with patch.dict("sys.modules", {"frappe": FRAPPE_PROXY}):
		yield


def call(fake, action, *args):
	with on_site(fake):
		return Registry.current().check_permission(PROFILES, action)(*args)


def event(module, event_id, contact, occurred_at, company=COMPANY, **extra):
	return {"contract": "customer_profiles.event", "version": 1, "company": company, "module": module,
		"event_id": event_id, "event_type": "touch", "occurred_at": occurred_at, "contact": contact,
		"data": {"step": event_id}, **extra}


def timeline(profile):
	return [(entry["module"], entry["event_id"]) for entry in profile["events"]]


SAME_CUSTOMER = {
	"CONT-1": ("Deniz Kaya", ["deniz@ornek.test"], []),
	"CONT-2": ("D. Kaya", ["Deniz@Ornek.test"], []),
}
SAME_NAME = {
	"CONT-1": ("Ayşe Yılmaz", ["ayse.1@ornek.test"], ["+90 555 000 0001"]),
	"CONT-3": ("Ayşe Yılmaz", ["ayse.3@ornek.test"], ["+90 555 000 0003"]),
}


class TestTwoModulesFillOneProfile(unittest.TestCase):
	"""CC-P436-A."""

	def test_cc_p436_a_events_of_two_modules_appear_in_one_profile_in_order(self):
		fake = site(contacts=SAME_CUSTOMER, members=((COMPANY, USER), (OTHER_COMPANY, USER)))
		call(fake, "record_event", event("shop.orders", "O-1", "CONT-1", "2026-12-02T09:00:00"))
		call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		repeated = call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		self.assertFalse(repeated["stored"])
		profile = call(fake, "customer_profile", COMPANY, "CONT-1")
		self.assertEqual(profile["profile"], "CONT-1")
		self.assertEqual(timeline(profile), [("crm.leads", "L-1"), ("shop.orders", "O-1")])
		self.assertEqual(profile["events"][0]["data"], {"step": "L-1"})
		self.assertEqual(call(fake, "customer_profile", OTHER_COMPANY, "CONT-1")["events"], [])

	def test_cc_p436_a_exact_identifier_merges_and_split_undoes_it(self):
		fake = site(contacts=SAME_CUSTOMER)
		call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		call(fake, "record_event", event("shop.orders", "O-1", "CONT-2", "2026-12-02T09:00:00"))
		merged = call(fake, "merge_profiles", COMPANY, "CONT-2", "CONT-1")
		self.assertEqual(merged["contacts"], ["CONT-1", "CONT-2"])
		call(fake, "record_event", event("shop.orders", "O-2", "CONT-2", "2026-12-03T09:00:00"))
		joined = call(fake, "customer_profile", COMPANY, "CONT-2")
		self.assertEqual(timeline(joined), [("crm.leads", "L-1"), ("shop.orders", "O-1"), ("shop.orders", "O-2")])
		split = call(fake, "split_profile", COMPANY, "CONT-2")
		self.assertEqual(timeline(split), [("shop.orders", "O-1"), ("shop.orders", "O-2")])
		self.assertEqual(timeline(call(fake, "customer_profile", COMPANY, "CONT-1")), [("crm.leads", "L-1")])

	def test_cc_p436_a_contract_module_and_company_are_checked(self):
		fake = site(contacts=SAME_CUSTOMER)
		for wrong in (event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00", version=2),
				event("hr.leaves", "H-1", "CONT-1", "2026-12-01T10:00:00"),
				event("crm.leads", "L-1", "CONT-1", "dün")):
			with self.assertRaises(FakeValidationError):
				call(fake, "record_event", wrong)
		with self.assertRaises(PermissionError):
			call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00", company=OTHER_COMPANY))
		fake.session.user = "Guest"
		with self.assertRaises(PermissionError):
			call(fake, "customer_profile", COMPANY, "CONT-1")
		self.assertEqual(fake.tables["CPF Customer Event"], [])


class TestSameNameStaysApart(unittest.TestCase):
	"""CC-P436-B."""

	def test_cc_p436_b_same_name_keeps_two_profiles_and_refuses_merge(self):
		fake = site(contacts=SAME_NAME)
		call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		call(fake, "record_event", event("shop.orders", "O-3", "CONT-3", "2026-12-02T09:00:00"))
		self.assertEqual(timeline(call(fake, "customer_profile", COMPANY, "CONT-1")), [("crm.leads", "L-1")])
		self.assertEqual(timeline(call(fake, "customer_profile", COMPANY, "CONT-3")), [("shop.orders", "O-3")])
		with self.assertRaises(FakeValidationError):
			call(fake, "merge_profiles", COMPANY, "CONT-3", "CONT-1")
		self.assertEqual(call(fake, "customer_profile", COMPANY, "CONT-1")["contacts"], ["CONT-1"])


class TestErasureDeletesProfile(unittest.TestCase):
	"""CC-P436-C."""

	def test_cc_p436_c_erasure_deletes_profile_and_events(self):
		fake = site(contacts={**SAME_CUSTOMER, **{"CONT-3": SAME_NAME["CONT-3"]}})
		call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		call(fake, "record_event", event("shop.orders", "O-1", "CONT-2", "2026-12-02T09:00:00"))
		call(fake, "record_event", event("shop.orders", "O-3", "CONT-3", "2026-12-02T11:00:00"))
		call(fake, "merge_profiles", COMPANY, "CONT-2", "CONT-1")
		erased = call(fake, "erase_profile", COMPANY, "CONT-2")
		self.assertEqual((erased["erased_events"], erased["contacts"]), (2, ["CONT-1", "CONT-2"]))
		self.assertEqual(call(fake, "customer_profile", COMPANY, "CONT-1")["events"], [])
		self.assertEqual([row["contact"] for row in fake.tables["CPF Customer Event"]], ["CONT-3"])

	def test_cc_p436_c_erasure_needs_delete_permission(self):
		fake = site(contacts=SAME_CUSTOMER, permissions=("read", "write"))
		call(fake, "record_event", event("crm.leads", "L-1", "CONT-1", "2026-12-01T10:00:00"))
		with self.assertRaises(PermissionError):
			call(fake, "erase_profile", COMPANY, "CONT-1")
		self.assertEqual(len(fake.tables["CPF Customer Event"]), 1)


if __name__ == "__main__":
	unittest.main()
