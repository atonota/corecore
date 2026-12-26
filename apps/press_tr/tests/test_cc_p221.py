# SPDX-License-Identifier: AGPL-3.0
"""CC-P221: an operator stops expired trial sites over HTTP.

Expected behaviour comes from task CC-P221:

- CC-P221-C ("trial site whose trial ended"): the endpoint suspends the site and returns the count.
- An unauthorised user gets code 403 and no site changes.
- Out of scope: no `scheduler_events` entry, the 14-day trial stays.

The tests resolve the endpoint from its path in `contracts/press_tr.openapi.yaml` and call it the
way Frappe's `/api/method/` handler does. Frappe and Press are in-memory stand-ins. All site names
are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p221.py' -v
"""

import importlib
import re
import unittest
from datetime import timedelta
from types import ModuleType

from rate_stubs import APP_ROOT, TODAY, FakeFrappe, load

CONTRACT = APP_ROOT.parents[1] / "contracts" / "press_tr.openapi.yaml"
TRIAL_PLAN = "press-tr-trial"
PAID_PLAN = "press-tr-starter"


class PermissionDenied(PermissionError):
	"""Frappe's PermissionError: the `/api/method/` handler answers with its code."""

	http_status_code = 403


class HttpFrappe(FakeFrappe):
	"""The plan stand-in plus the parts the HTTP endpoint module needs."""

	def module(self):
		frappe = super().module()

		def whitelist(*args, **kwargs):
			def decorate(function):
				function.whitelisted_methods = kwargs.get("methods")
				return function

			return decorate

		frappe.whitelist = whitelist
		frappe.PermissionError = PermissionDenied
		return frappe

	def only_for(self, role):
		if role not in self.roles:
			raise PermissionDenied(role)


def frappe_submodules():
	sessions = ModuleType("frappe.sessions")
	sessions.get_expired_threshold = lambda: None
	frappe_utils = ModuleType("frappe.utils")
	frappe_utils.get_datetime = lambda moment: moment
	# press_tr/api/__init__.py imports the whole sign-in stack. The endpoint module does not use it.
	api = ModuleType("press_tr.api")
	api.__path__ = [str(APP_ROOT / "press_tr" / "api")]
	return {"frappe.sessions": sessions, "frappe.utils": frappe_utils, "press_tr.api": api}


class TrialEndpointCase(unittest.TestCase):
	roles = ("System Manager",)

	def setUp(self):
		self.fake = HttpFrappe(self, roles=self.roles)
		load(self, self.fake, "press_tr.plans", "press_tr.api.maintenance", extra_modules=frappe_submodules())
		self.fake.records["Site"] = {
			"cc-p221-ended.example.test": {
				"plan": TRIAL_PLAN,
				"status": "Active",
				"trial_end_date": TODAY - timedelta(days=1),
			},
			"cc-p221-last-day.example.test": {
				"plan": TRIAL_PLAN,
				"status": "Active",
				"trial_end_date": TODAY,
			},
			"cc-p221-paid.example.test": {"plan": PAID_PLAN, "status": "Active", "trial_end_date": None},
		}
		self.suspend = self.endpoint()

	def endpoint(self):
		"""Resolve the endpoint from its contract path, as `/api/method/<dotted path>` does."""
		text = CONTRACT.read_text(encoding="utf-8")
		match = re.search(r"^  /api/method/([\w.]+suspend_expired_trials):\n    post:", text, re.M)
		self.assertIsNotNone(match, "The contract has no POST path for suspend_expired_trials.")
		module_path, _dot, function_name = match.group(1).rpartition(".")
		function = getattr(importlib.import_module(module_path), function_name)
		self.assertEqual(getattr(function, "whitelisted_methods", None), ["POST"])
		return function

	def statuses(self):
		return {name: row["status"] for name, row in self.fake.records["Site"].items()}


class TestCCP221CExpiredTrialSiteIsSuspended(TrialEndpointCase):
	"""CC-P221-C: a trial site whose trial ended. The endpoint suspends it."""

	def test_cc_p221_c_endpoint_suspends_expired_trial_site_and_returns_count(self):
		reply = self.suspend()

		self.assertEqual(reply, {"suspended": 1, "sites": ["cc-p221-ended.example.test"]})
		self.assertEqual(self.fake.suspended, [("cc-p221-ended.example.test", "Trial ended")])
		self.assertEqual(
			self.statuses(),
			{
				"cc-p221-ended.example.test": "Suspended",
				"cc-p221-last-day.example.test": "Active",
				"cc-p221-paid.example.test": "Active",
			},
		)

	def test_second_call_suspends_nothing(self):
		self.suspend()
		self.assertEqual(self.suspend(), {"suspended": 0, "sites": []})


class TestCCP221TrialEndpointRefusesNonOperator(TrialEndpointCase):
	"""A customer of Press calls the operator endpoint."""

	roles = ("Press User",)

	def test_non_operator_gets_403_and_no_site_changes(self):
		with self.assertRaises(PermissionDenied) as raised:
			self.suspend()

		self.assertEqual(raised.exception.http_status_code, 403)
		self.assertEqual(self.fake.suspended, [])
		self.assertEqual(set(self.statuses().values()), {"Active"})


if __name__ == "__main__":
	unittest.main()
