# SPDX-License-Identifier: MIT
"""CC-P446: the onboarding steps of a new customer company.

Expected behaviour comes from task CC-P446:

- CC-P446-A: the customer submits its first invoice. The related step completes by itself.
- CC-P446-B: a step waits too long. The responsible person sees the waiting step in the list.
- CC-P446-C: a customer asks for the steps of another company. The request is refused.

The tests enter through the SDK path that `platform_core.api.app_modules.call_action` uses:
`Registry.current()` reads the real `customer_onboarding/hooks.py` declaration, then
`check_permission` runs the module action as the session user. Frappe is a local stand-in for one
tenant site whose customer stopped halfway through onboarding. No network is used.
"""

import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
ONBOARDING_APP = REPO / "apps" / "customer_onboarding"
if str(ONBOARDING_APP) not in sys.path:
	sys.path.insert(0, str(ONBOARDING_APP))

from platform_core.sdk import Registry  # noqa: E402

MODULE = "customer_onboarding.steps"
NOW = datetime(2027, 1, 20, 9, 0)
# The product owner defines the steps in the site config.
STEPS = [
	{"id": "first_user", "title": "Invite the first user", "doctype": "User", "company_field": None,
		"filters": {"user_type": "System User"},
		"owner_role": "Onboarding Manager", "wait_days": 3},
	{"id": "first_record", "title": "Add the first customer", "doctype": "Customer", "company_field": None,
		"owner_role": "Onboarding Manager", "wait_days": 3},
	{"id": "first_invoice", "title": "Submit the first invoice", "doctype": "Sales Invoice",
		"submitted": True, "owner_role": "Accounts Manager", "wait_days": 5},
]
SITE: dict = {}


class _FrappeProxy(types.ModuleType):
	def __getattr__(self, name: str):
		return getattr(SITE["current"], name)


FRAPPE_PROXY = _FrappeProxy("frappe")


def tenant(*, user="owner@acme.test", readable=("Acme",), roles=(), records=None, form=None):
	"""One tenant site with two companies. The Acme customer stopped after its first customer record."""
	records = records if records is not None else {
		"User": [{"user_type": "System User", "creation": datetime(2027, 1, 2, 10, 0)}],
		"Customer": [{"creation": datetime(2027, 1, 4, 10, 0)}],
		"Sales Invoice": [{"company": "Acme", "docstatus": 0, "creation": datetime(2027, 1, 5, 10, 0)}],
	}
	companies = {"Acme": datetime(2027, 1, 1, 9, 0), "Beta": datetime(2027, 1, 18, 9, 0)}

	def get_all(doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		rows = [row for row in records.get(doctype, []) if all(row.get(k) == v for k, v in (filters or {}).items())]
		return sorted(rows, key=lambda row: row["creation"])[:limit_page_length]

	def has_permission(doctype, ptype="read", doc=None, user=None, **_kw):
		return doctype == "Company" and doc in readable

	conf = {"sdk_enabled_apps": ["customer_onboarding"], "customer_onboarding_steps": STEPS}
	site = SimpleNamespace(
		conf=conf,
		local=SimpleNamespace(site="acme.example.test", conf=conf),
		session=SimpleNamespace(user=user),
		form_dict=dict(form or {}),
		get_installed_apps=lambda **_kw: ["frappe", "platform_core", "customer_onboarding"],
		get_hooks=lambda hook, app_name=None: list(
			getattr(importlib.import_module("customer_onboarding.hooks"), hook, []) or []
		) if app_name == "customer_onboarding" else [],
		get_attr=lambda path: getattr(importlib.import_module(path.rpartition(".")[0]), path.rpartition(".")[2]),
		get_all=get_all,
		get_list=lambda doctype, pluck=None, **_kw: [name for name in companies if name in readable],
		get_roles=lambda user=None: list(roles),
		has_permission=has_permission,
		db=SimpleNamespace(
			exists=lambda doctype, name: doctype == "DocType" and name in records,
			get_value=lambda doctype, name, field: companies.get(name) if doctype == "Company" else None,
		),
		defaults=SimpleNamespace(get_user_default=lambda key, user=None: "Acme"),
		utils=SimpleNamespace(now_datetime=lambda: NOW),
		PermissionError=PermissionError,
	)
	return site


@contextmanager
def on_site(site):
	SITE["current"] = site
	with patch.dict("sys.modules", {"frappe": FRAPPE_PROXY}):
		yield


def call_module(site, action):
	"""Run one module action as `call_action` does: registry, permission check, then the method."""
	with on_site(site):
		return Registry.current().check_permission(MODULE, action)()


def by_id(steps):
	return {step["id"]: step for step in steps}


class TestFirstInvoiceCompletesStep(unittest.TestCase):
	"""CC-P446-A."""

	def test_cc_p446_a_first_submitted_invoice_completes_the_step_by_itself(self):
		site = tenant()
		before = by_id(call_module(site, "company_steps")["steps"])
		self.assertEqual(before["first_record"]["status"], "completed")
		# A draft invoice is not a real invoice yet.
		self.assertEqual(before["first_invoice"]["status"], "pending")

		records = {
			"User": [{"user_type": "System User", "creation": datetime(2027, 1, 2, 10, 0)}],
			"Customer": [{"creation": datetime(2027, 1, 4, 10, 0)}],
			"Sales Invoice": [{"company": "Acme", "docstatus": 1, "creation": datetime(2027, 1, 19, 15, 30)}],
		}
		reply = call_module(tenant(records=records), "company_steps")
		self.assertEqual(reply["company"], "Acme")
		invoice = by_id(reply["steps"])["first_invoice"]
		self.assertEqual(invoice["status"], "completed")
		self.assertEqual(invoice["completed_at"], "2027-01-19T15:30:00")
		self.assertEqual(invoice["owner_role"], "Accounts Manager")
		self.assertIsNone(invoice["waiting_days"])

	def test_cc_p446_a_a_user_cannot_mark_a_step_and_another_company_invoice_does_not_count(self):
		hooks = importlib.import_module("customer_onboarding.hooks")
		self.assertEqual(hooks.sdk_modules[0]["actions"], ["company_steps", "waiting_steps"])
		records = {"Sales Invoice": [{"company": "Beta", "docstatus": 1, "creation": datetime(2027, 1, 11, 9, 0)}]}
		invoice = by_id(call_module(tenant(records=records), "company_steps")["steps"])["first_invoice"]
		self.assertEqual(invoice["status"], "pending")
		with on_site(tenant()), self.assertRaises(PermissionError):
			Registry.current().check_permission(MODULE, "mark_complete")
		# Out of scope: the module sends no message to the customer and registers no timer or event.
		for name in ("scheduler_events", "doc_events"):
			self.assertFalse(hasattr(hooks, name), name)
		source = (ONBOARDING_APP / "customer_onboarding" / "tracker.py").read_text(encoding="utf-8")
		for call in ("sendmail", "publish_realtime", "enqueue"):
			self.assertNotIn(call, source)


class TestWaitingStepIsListed(unittest.TestCase):
	"""CC-P446-B."""

	def test_cc_p446_b_responsible_person_sees_the_long_waiting_step(self):
		reply = call_module(tenant(user="accounts@acme.test", roles=("Accounts Manager",)), "waiting_steps")
		self.assertEqual(
			reply["steps"],
			[{"company": "Acme", "id": "first_invoice", "title": "Submit the first invoice",
				"owner_role": "Accounts Manager", "waiting_since": "2027-01-04T10:00:00", "waiting_days": 15,
				"wait_days": 5}],
		)
		step = by_id(call_module(tenant(), "company_steps")["steps"])["first_invoice"]
		self.assertEqual((step["waiting_days"], step["overdue"]), (15, True))

	def test_cc_p446_b_other_roles_and_fresh_steps_stay_off_the_list(self):
		self.assertEqual(call_module(tenant(roles=("Onboarding Manager",)), "waiting_steps")["steps"], [])
		self.assertEqual(call_module(tenant(roles=()), "waiting_steps")["steps"], [])
		guest = tenant(user="Guest", roles=("Accounts Manager",))
		with on_site(guest), self.assertRaises(PermissionError):
			Registry.current().check_permission(MODULE, "waiting_steps")
		# Beta opened two days ago. Its first user step has not passed its three day limit yet.
		both_roles_beta = tenant(readable=("Beta",), roles=("Onboarding Manager", "Accounts Manager"), records={})
		self.assertEqual(call_module(both_roles_beta, "waiting_steps")["steps"], [])


class TestOtherCompanyIsRefused(unittest.TestCase):
	"""CC-P446-C."""

	def test_cc_p446_c_steps_of_another_company_are_refused(self):
		site = tenant(form={"company": "Beta"})
		with self.assertRaises(PermissionError):
			call_module(site, "company_steps")
		# The waiting list of the same user never names the other company.
		both_roles = tenant(roles=("Onboarding Manager", "Accounts Manager"))
		self.assertEqual({row["company"] for row in call_module(both_roles, "waiting_steps")["steps"]}, {"Acme"})

	def test_cc_p446_c_own_company_by_name_is_allowed_and_the_core_does_not_import_the_app(self):
		self.assertEqual(call_module(tenant(form={"company": "Acme"}), "company_steps")["company"], "Acme")
		with self.assertRaises(PermissionError):
			call_module(tenant(form={"company": ["Acme"]}), "company_steps")
		core = REPO / "apps" / "platform_core" / "platform_core"
		for path in core.rglob("*.py"):
			if path.name != "test_cc_p446.py" and "customer_onboarding" in path.read_text(encoding="utf-8"):
				self.fail(f"{path} names customer_onboarding")


if __name__ == "__main__":
	unittest.main()
