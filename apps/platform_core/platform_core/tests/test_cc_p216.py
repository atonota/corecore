# SPDX-License-Identifier: MIT
"""CC-P216: endpoints that save, read and withdraw measurement consent (G-154).

The consent screen is not in this repository. It calls the endpoints of
`platform_core.identity.consent_preferences`. The record shape is
`contracts/consent_preference.schema.json`. The endpoints are in
`contracts/platform_core-identity.openapi.yaml`.

Expected behaviour comes from task CC-P216:

- CC-P216-A: a visitor allows only the performance purpose. Only this purpose is open in the record.
- CC-P216-B: a user withdraws the consent. Every purpose closes and an audit entry is written.
- CC-P216-C: a measurement event arrives without consent. The server does not send it to a vendor.

Each test builds its own `ConsentSite` with its own site, records, session and vendor stand-in,
so the samples share no state. No real measurement vendor is called. Every value is made up.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
BACKEND = PACKAGE.parents[2]
CONTRACTS = BACKEND / "contracts"
DOCTYPE = "PLT Consent Preference"
DOCTYPE_JSON = PACKAGE / "identity/doctype/plt_consent_preference/plt_consent_preference.json"
PURPOSES = ("performance", "product_analytics", "advertising_measurement", "personalization")
VENDOR_URL = "https://measure.cc-p216.example.test/collect"
USER = "cc-p216.kullanici@example.test"


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


class RefusedError(Exception):
	"""Stands in for `frappe.ValidationError`. Frappe answers it with HTTP 417."""

	http_status_code = 417


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Only the framework boundary, used when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		ValidationError=RefusedError,
		PermissionError=ForbiddenError,
	)
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
	}


def _load():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.identity.consent_preferences")
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	with patch.dict(sys.modules, _stand_ins()):
		for name in [name for name in sys.modules if name.startswith("platform_core.identity.consent")]:
			del sys.modules[name]
		return importlib.import_module("platform_core.identity.consent_preferences")


consent_preferences = _load()


class StoredDoc(SimpleNamespace):
	"""One stored row. `save` and `insert` write it back into its site."""

	def __init__(self, site: "ConsentSite", **fields):
		super().__init__(**fields)
		self._site = site

	def insert(self, ignore_permissions=False):
		if not self.__dict__.get("name"):
			self.name = f"CP-{len(self._site.rows(self.doctype)) + 1:04d}"
		self._site.tables.setdefault(self.doctype, {})[self.name] = self.fields()
		return self

	def save(self, ignore_permissions=False):
		self._site.tables[self.doctype][self.name] = self.fields()
		return self

	def db_insert(self):
		table = self._site.tables.setdefault(self.doctype, {})
		if self.name in table:
			raise AssertionError("an audit row was overwritten")
		table[self.name] = self.fields()

	def fields(self) -> dict:
		return {
			attribute: content
			for attribute, content in self.__dict__.items()
			if not attribute.startswith("_")
		}


class ConsentSite:
	"""One isolated trial site: its records, its session and a measurement vendor stand-in."""

	def __init__(self, site: str, user: str = "Guest", vendor_urls: dict | None = None):
		self.site = site
		self.tables: dict[str, dict[str, dict]] = {}
		self.vendor_calls: list[tuple] = []
		conf = {"measurement_vendor_urls": vendor_urls} if vendor_urls is not None else {}
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(site=site, session=SimpleNamespace(user=user, data={})),
			session=SimpleNamespace(user=user, data={}),
			conf=conf,
			ValidationError=RefusedError,
			PermissionError=ForbiddenError,
			_=lambda text, context=None: text,
			throw=self._throw,
			get_doc=self._get_doc,
			db=SimpleNamespace(get_value=self._get_value, exists=self._exists),
		)

	def rows(self, doctype: str) -> list[dict]:
		return list(self.tables.get(doctype, {}).values())

	def audit_rows(self) -> list[dict]:
		return [row for row in self.rows("Activity Log") if row["reference_doctype"] == DOCTYPE]

	def vendor_request(self, method, url, **options):
		self.vendor_calls.append((method, url, options.get("json")))
		return SimpleNamespace(status_code=204)

	@staticmethod
	def _throw(message, exception=RefusedError):
		raise exception(message)

	def _get_doc(self, *args, **kwargs):
		if kwargs:
			return StoredDoc(self, **kwargs)
		if isinstance(args[0], dict):
			return StoredDoc(self, **args[0])
		doctype, name = args
		return StoredDoc(self, **dict(self.tables[doctype][name]))

	def _get_value(self, doctype, filters, fieldname="name", as_dict=False):
		for row in self.rows(doctype):
			if all(row.get(field) == wanted for field, wanted in filters.items()):
				if as_dict:
					return {field: row.get(field) for field in fieldname}
				return row.get(fieldname)
		return None

	def _exists(self, doctype, name):
		return name if name in self.tables.get(doctype, {}) else None

	def call(self, endpoint: str, **arguments):
		"""Call a whitelisted endpoint of the module as Frappe would, with this site as `frappe`."""
		with (
			patch.object(consent_preferences, "frappe", self.frappe),
			patch.object(consent_preferences, "_", self.frappe._),
			patch.object(consent_preferences, "vendor_request", self.vendor_request),
		):
			return getattr(consent_preferences, endpoint)(**arguments)


def _schema_validator():
	try:
		import jsonschema
	except ModuleNotFoundError:
		return None
	schema = json.loads((CONTRACTS / "consent_preference.schema.json").read_text(encoding="utf-8"))
	return jsonschema.Draft202012Validator(schema)


@unittest.skipIf(REAL_FRAPPE, "The bench runs the same flow with the real database.")
class ConsentPreferenceEndpointTests(unittest.TestCase):
	def assert_contract_shape(self, answer):
		validator = _schema_validator()
		if validator is not None:
			self.assertEqual([error.message for error in validator.iter_errors(answer)], [])
		self.assertEqual(set(answer["purposes"]), set(PURPOSES))

	def test_cc_p216_a_visitor_allows_only_performance(self):
		site = ConsentSite("cc-p216-a.localhost")
		answer = site.call(
			"save_preferences",
			preferences={
				"performance": True,
				"product_analytics": False,
				"advertising_measurement": False,
				"personalization": False,
			},
		)

		self.assert_contract_shape(answer)
		self.assertTrue(answer["has_record"])
		self.assertEqual(
			answer["purposes"],
			{
				"performance": True,
				"product_analytics": False,
				"advertising_measurement": False,
				"personalization": False,
			},
		)
		[row] = site.rows(DOCTYPE)
		self.assertEqual(
			{purpose: row[purpose] for purpose in PURPOSES},
			{
				"performance": 1,
				"product_analytics": 0,
				"advertising_measurement": 0,
				"personalization": 0,
			},
		)
		self.assertEqual(row["consent_id"], answer["consent_id"])
		self.assertFalse(row.get("user"))
		# The visitor reads the same record back with the id the server gave.
		again = site.call("get_preferences", consent_id=answer["consent_id"])
		self.assertEqual(again["purposes"], answer["purposes"])
		# The change is in the audit history, without any visitor data beyond the values.
		[entry] = site.audit_rows()
		self.assertEqual(entry["reference_name"], row["name"])
		self.assertEqual(entry["user"], "Guest")
		self.assertEqual(json.loads(entry["content"])["purposes"], answer["purposes"])
		# The Activity Log date column takes a datetime. An ISO text fails on MariaDB.
		self.assertIsInstance(entry["communication_date"], datetime)

	def test_cc_p216_a_visitor_without_session_gets_a_random_id(self):
		site = ConsentSite("cc-p216-a2.localhost")
		first = site.call("save_preferences", preferences={"performance": True})
		second = site.call("save_preferences", preferences={"personalization": True})
		self.assertNotEqual(first["consent_id"], second["consent_id"])
		self.assertRegex(first["consent_id"], r"^[A-Za-z0-9_-]{22,64}$")
		self.assertEqual(len(site.rows(DOCTYPE)), 2)
		# A purpose the visitor did not name stays closed.
		self.assertEqual([p for p, open_ in first["purposes"].items() if open_], ["performance"])

	def test_cc_p216_a_unknown_purpose_is_refused_and_nothing_is_stored(self):
		site = ConsentSite("cc-p216-a3.localhost")
		with self.assertRaises(RefusedError):
			site.call("save_preferences", preferences={"performance": True, "fingerprint": True})
		with self.assertRaises(RefusedError):
			site.call("save_preferences", preferences={"performance": "yes"})
		self.assertEqual(site.rows(DOCTYPE), [])
		self.assertEqual(site.audit_rows(), [])

	def test_cc_p216_b_user_withdraws_consent_in_one_step(self):
		site = ConsentSite("cc-p216-b.localhost", user=USER)
		site.call("save_preferences", preferences={purpose: True for purpose in PURPOSES})
		answer = site.call("withdraw_consent")

		self.assert_contract_shape(answer)
		self.assertEqual(answer["purposes"], {purpose: False for purpose in PURPOSES})
		self.assertIsNotNone(answer["withdrawn_at"])
		[row] = site.rows(DOCTYPE)
		self.assertEqual(row["user"], USER)
		self.assertEqual({purpose: row[purpose] for purpose in PURPOSES}, dict.fromkeys(PURPOSES, 0))
		saved, withdrawn = site.audit_rows()
		self.assertEqual(withdrawn["user"], USER)
		self.assertEqual(withdrawn["reference_name"], row["name"])
		self.assertEqual(
			json.loads(withdrawn["content"]),
			{
				"action": "withdraw",
				"purposes": dict.fromkeys(PURPOSES, False),
			},
		)
		self.assertEqual(json.loads(saved["content"])["action"], "save")
		# The user reads the closed record back from the session, with no id.
		self.assertEqual(site.call("get_preferences")["purposes"], dict.fromkeys(PURPOSES, False))

	def test_cc_p216_b_visitor_cannot_reach_the_record_of_a_user(self):
		site = ConsentSite("cc-p216-b2.localhost", user=USER)
		owned = site.call("save_preferences", preferences={"performance": True})
		site.frappe.session.user = site.frappe.local.session.user = "Guest"

		read = site.call("get_preferences", consent_id=owned["consent_id"])
		self.assertFalse(read["has_record"])
		self.assertNotEqual(read["consent_id"], owned["consent_id"])
		site.call("withdraw_consent", consent_id=owned["consent_id"])
		user_row = next(row for row in site.rows(DOCTYPE) if row.get("user") == USER)
		self.assertEqual(user_row["performance"], 1)

	def test_cc_p216_c_event_without_consent_is_not_sent(self):
		site = ConsentSite("cc-p216-c.localhost", vendor_urls={purpose: VENDOR_URL for purpose in PURPOSES})
		event = {"name": "page_view", "properties": {"route": "/panel"}}

		# No record at all.
		answer = site.call("measure", purpose="product_analytics", event=event)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_consent"})
		# A record that allows only performance does not open product analytics.
		saved = site.call("save_preferences", preferences={"performance": True})
		answer = site.call(
			"measure", consent_id=saved["consent_id"], purpose="product_analytics", event=event
		)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_consent"})
		self.assertEqual(site.vendor_calls, [])

	def test_cc_p216_c_event_with_consent_is_sent_once_and_stops_after_withdrawal(self):
		site = ConsentSite("cc-p216-c2.localhost", vendor_urls={"performance": VENDOR_URL})
		saved = site.call("save_preferences", preferences={"performance": True})
		event = {"name": "page_load", "properties": {"lcp_ms": 1200}}

		answer = site.call("measure", consent_id=saved["consent_id"], purpose="performance", event=event)
		self.assertEqual(answer, {"forwarded": True, "reason": "sent"})
		# The vendor gets only the event. No consent id, user or address is added.
		self.assertEqual(site.vendor_calls, [("POST", VENDOR_URL, event)])

		site.call("withdraw_consent", consent_id=saved["consent_id"])
		answer = site.call("measure", consent_id=saved["consent_id"], purpose="performance", event=event)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_consent"})
		self.assertEqual(len(site.vendor_calls), 1)

	def test_cc_p216_c_open_purpose_without_vendor_sends_nothing(self):
		site = ConsentSite("cc-p216-c3.localhost")
		saved = site.call("save_preferences", preferences={"performance": True})
		answer = site.call(
			"measure", consent_id=saved["consent_id"], purpose="performance", event={"name": "page_load"}
		)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_vendor"})
		with self.assertRaises(RefusedError):
			site.call("measure", consent_id=saved["consent_id"], purpose="performance", event={"user": USER})
		self.assertEqual(site.vendor_calls, [])


class ConsentPreferenceDocTypeTests(unittest.TestCase):
	def test_doctype_keeps_the_four_purposes_apart(self):
		doctype = json.loads(DOCTYPE_JSON.read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in doctype["fields"]}
		for purpose in PURPOSES:
			with self.subTest(purpose=purpose):
				self.assertEqual(fields[purpose]["fieldtype"], "Check")
				self.assertEqual(fields[purpose]["default"], "0")
		self.assertEqual(fields["consent_id"]["unique"], 1)
		self.assertTrue(all(field.get("description") for field in doctype["fields"]))

	def test_contract_names_the_same_four_purposes(self):
		schema = json.loads((CONTRACTS / "consent_preference.schema.json").read_text(encoding="utf-8"))
		self.assertEqual(tuple(schema["properties"]["purposes"]["required"]), PURPOSES)
		self.assertEqual(tuple(consent_preferences.PURPOSES), PURPOSES)


if __name__ == "__main__":
	unittest.main()
