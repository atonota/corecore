# SPDX-License-Identifier: MIT
"""CC-P437: a customer segment uses only consented data.

Expected behaviour comes from task CC-P437:

- CC-P437-A: a customer without consent matches the conditions. The customer is not in the segment.
- CC-P437-B: a customer withdraws the consent. The next use of the segment leaves the customer out.
- CC-P437-C: a condition names a sensitive field. The condition is refused.

The tests enter through `current_customer_segments()`, the product entry point. The trial site
`cc-p437.test` is an in-memory stand-in with two made-up customers. One gave consent and one did not.
The withdrawal goes through `ConsentPreferences.withdraw`, the product path of the consent screen.
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

CONSENT = "PLT Consent Preference"
SOURCE_PATH = "cc_p437_source.TrialCustomerSource"
ADA = "ada.cc-p437@example.test"
BORA = "bora.cc-p437@example.test"
ADULT_IN_IZMIR = [{"field": "city", "op": "in", "value": ["Izmir", "Bursa"]}, {"field": "age", "op": "gte", "value": 18}]


def _stand_in(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _consent_module():
	def decorator(*_args, **_kwargs):
		return lambda function: function

	stand_ins = {
		"frappe": _stand_in("frappe", whitelist=decorator, _=lambda text, **_options: text),
		"frappe.rate_limiter": _stand_in("frappe.rate_limiter", rate_limit=decorator),
	}
	if getattr(sys.modules.get("frappe"), "__file__", None):
		stand_ins = {}
	with patch.dict(sys.modules, stand_ins):
		return importlib.import_module("platform_core.identity.consent_preferences")


consent_preferences = _consent_module()
segments = importlib.import_module("platform_core.sdk.segments")


class TrialSite:
	"""The isolated trial site `cc-p437.test`: customer rows, consent rows and a session user."""

	def __init__(self, conf: dict | None = None) -> None:
		self.customers = [
			{"customer": "CUST-ADA", "user": ADA, "city": "Izmir", "age": 34, "health_note": "x"},
			{"customer": "CUST-BORA", "user": BORA, "city": "Izmir", "age": 41, "health_note": "y"},
		]
		self.consents = {ADA: {"name": "CP-1", "consent_id": "c" * 24, "user": ADA, "personalization": 1}}
		self.reads: list[tuple] = []
		site = self

		class TrialCustomerSource:
			def customers(self, fields):
				site.reads.append(tuple(fields))
				return [{key: row[key] for key in ("customer", "user", *fields)} for row in site.customers]

		self.frappe = _stand_in(
			"frappe",
			session=SimpleNamespace(user="segment.owner@example.test"),
			conf=conf or {},
			get_hooks=lambda hook: [SOURCE_PATH] if hook == segments.SOURCE_HOOK else [],
			get_attr=lambda path: TrialCustomerSource,
			db=SimpleNamespace(get_value=self._get_value),
		)

	def _get_value(self, doctype, filters, fieldname, as_dict=False):
		row = self.consents.get(filters.get("user")) if doctype == CONSENT else None
		return {field: row.get(field) for field in fieldname} if row else None

	def segments(self):
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			return segments.current_customer_segments()

	def withdraw(self, user: str) -> None:
		store = SimpleNamespace(
			find_for_user=lambda found: self.consents.get(found),
			write=lambda name, values: self.consents[user].update(values) or dict(self.consents[user]),
		)
		audit = SimpleNamespace(append=lambda event: None)
		consent_preferences.ConsentPreferences(store=store, audit=audit, session_user=lambda: user).withdraw()


class CustomerSegmentTests(unittest.TestCase):
	def test_cc_p437_a_customer_without_consent_stays_out(self):
		site = TrialSite()
		built = site.segments().build("Adults in Izmir", ADULT_IN_IZMIR)
		self.assertEqual(built["members"], ["CUST-ADA"])
		self.assertEqual(built["segment"]["conditions"], ADULT_IN_IZMIR)

	def test_cc_p437_b_withdrawn_consent_leaves_segment_on_next_use(self):
		site = TrialSite()
		service = site.segments()
		segment = service.define("Adults in Izmir", ADULT_IN_IZMIR)
		self.assertEqual(service.members(segment), ["CUST-ADA"])
		site.withdraw(ADA)
		self.assertEqual(site.consents[ADA]["personalization"], 0)
		self.assertEqual(site.segments().members(segment), [])

	def test_cc_p437_c_sensitive_field_is_refused(self):
		site = TrialSite(conf={segments.SENSITIVE_SETTING: ["loyalty_score"]})
		service = site.segments()
		for field in ("health_note", "religion", "national_id", "loyalty_score"):
			with self.subTest(field=field), self.assertRaises(segments.SensitiveFieldError):
				service.build("Sensitive", [{"field": field, "op": "truthy"}])
		self.assertEqual(site.reads, [])

	def test_cc_p437_c_stored_sensitive_segment_is_refused_on_use(self):
		site = TrialSite()
		stored = segments.Segment("Old", (segments.Condition("health_note", "truthy"),))
		with self.assertRaises(segments.SensitiveFieldError):
			site.segments().members(stored)
		self.assertEqual(site.reads, [])

	def test_cc_p437_conditions_are_data_not_code(self):
		service = TrialSite().segments()
		for condition in (
			{"field": "city", "op": "eval", "value": "1"},
			{"field": "doc.city", "op": "eq", "value": "Izmir"},
			{"field": "city", "op": "eq", "value": {"$gt": 1}},
			{"field": "city", "op": "eq", "value": "Izmir", "script": "x"},
		):
			with self.subTest(condition=condition), self.assertRaises(segments.SegmentError):
				service.define("Bad", [condition])

	def test_cc_p437_guest_cannot_use_segments(self):
		site = TrialSite()
		site.frappe.session.user = "Guest"
		with self.assertRaises(PermissionError):
			site.segments()


if __name__ == "__main__":
	unittest.main()
