# SPDX-License-Identifier: MIT
"""CC-P338: the data protection rule of each market and the versioned sub-processor list.

Expected behaviour comes from task CC-P338 and `contracts/data_protection.schema.json`:

- CC-P338-A: the user's country is the United Kingdom. The UK GDPR rule and its retention
  period come back.
- CC-P338-B: a new entry is added to the sub-processor list. A new version opens and the old
  version stays as it was.
- CC-P338-C: a user from Russia signs up. The 152-FZ rule comes back with a data location warning.

The tests call the public endpoints in `platform_core.api.data_protection`, the place that the
sign-up screen and the legal text pages call. When no Frappe bench is installed, only the
framework boundary is stood in: a small table stands in for the `PLT Subprocessor List` records.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CONTRACT = PACKAGE.parents[2] / "contracts" / "data_protection.schema.json"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
DOCTYPE = "PLT Subprocessor List"
MODULES = ("platform_core.privacy.data_protection", "platform_core.api.data_protection")


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in the Frappe boundary when no bench is installed."""

	class ValidationError(Exception):
		pass

	class FrappePermissionError(Exception):
		pass

	def throw(message, exc=ValidationError):
		raise exc(message)

	table: list[dict] = []

	class Doc(dict):
		def insert(self, ignore_permissions=False):
			if any(row["list_version"] == self["list_version"] for row in table):
				raise ValidationError("Duplicate list_version")  # the unique field of the DocType
			table.append(dict(self))
			return self

	def get_all(doctype, order_by=None, limit=None, pluck=None):
		rows = sorted(table, key=lambda row: row["list_version"], reverse=True)[:limit]
		return [row[pluck] for row in rows]

	def get_value(doctype, filters, fields, as_dict=False):
		for row in table:
			if row["list_version"] == filters["list_version"]:
				return {field: row[field] for field in fields}
		return None

	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__dict__.update(
		_=lambda text, context=None: text,
		ValidationError=ValidationError,
		PermissionError=FrappePermissionError,
		throw=throw,
		whitelist=lambda **_kwargs: lambda fn: fn,
		get_all=get_all,
		get_doc=Doc,
		db=types.SimpleNamespace(get_value=get_value),
		subprocessor_table=table,
	)
	limiter = types.ModuleType("frappe.rate_limiter")
	limiter.rate_limit = lambda **_kwargs: lambda fn: fn
	frappe_mod.rate_limiter = limiter
	# The real `platform_core.api` package imports the whole Frappe session stack. Only the
	# package path is kept, so the endpoint file itself is imported unchanged.
	api_package = types.ModuleType("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {"frappe": frappe_mod, "frappe.rate_limiter": limiter, "platform_core.api": api_package}


def _load():
	if REAL_FRAPPE:
		import frappe

		return frappe, *(importlib.import_module(name) for name in MODULES)
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		for name in MODULES:
			sys.modules.pop(name, None)
		loaded = [importlib.import_module(name) for name in MODULES]
	return stand_ins["frappe"], *loaded


frappe, data_protection, endpoint = _load()


class CCP338Test(unittest.TestCase):
	def setUp(self):
		self.clear_lists()
		data_protection.ensure_first_list()

	def tearDown(self):
		self.clear_lists()

	def clear_lists(self):
		if REAL_FRAPPE:
			# The DocType refuses deletes, so the test clears its own rows directly.
			frappe.db.delete(DOCTYPE)
		else:
			frappe.subprocessor_table.clear()

	def test_cc_p338_a_united_kingdom_user_gets_uk_gdpr_rule_and_retention(self):
		rule = endpoint.country_rule("GB")
		self.assertEqual(rule["country"], "GB")
		self.assertEqual(rule["law_id"], "UK_GDPR")
		self.assertIn("UK GDPR", rule["name"])
		self.assertIsInstance(rule["retention_days"], int)
		self.assertGreater(rule["retention_days"], 0)
		# CC-P293 reads the same retention period through the module.
		self.assertEqual(data_protection.retention_days("gb"), rule["retention_days"])
		self.assertEqual(rule["consent_age"], 13)
		self.assertTrue(rule["portability"]["right"])
		self.assertEqual(rule["warnings"], [])
		self.assertEqual(rule["review"], "pending_legal_review")

	def test_cc_p338_b_new_subprocessor_opens_a_new_version_and_keeps_the_old_one(self):
		first = endpoint.subprocessors()
		self.assertEqual(first["list_version"], 1)
		self.assertEqual([row["name"] for row in first["subprocessors"]], ["Hetzner", "Amazon AWS"])

		data_protection.subprocessors().add({"name": "Example Mail Ltd", "location": "DE"})

		current = endpoint.subprocessors()
		self.assertEqual(current["list_version"], 2)
		self.assertEqual(
			[row["name"] for row in current["subprocessors"]], ["Hetzner", "Amazon AWS", "Example Mail Ltd"]
		)
		self.assertEqual(endpoint.subprocessors(list_version="1"), first)
		# Running the install hook again does not open a version.
		data_protection.ensure_first_list()
		self.assertEqual(endpoint.subprocessors()["list_version"], 2)

	def test_cc_p338_c_russian_user_signs_up_with_152_fz_rule_and_location_warning(self):
		rule = endpoint.country_rule("RU")
		self.assertEqual(rule["law_id"], "RU_152_FZ")
		self.assertIn("152-FZ", rule["name"])
		self.assertTrue(rule["data_location"]["in_country_storage"])
		self.assertEqual([warning["code"] for warning in rule["warnings"]], ["DATA_LOCATION_IN_COUNTRY"])
		self.assertTrue(rule["warnings"][0]["message"])

	def test_every_market_of_the_task_has_one_law(self):
		expected = {
			"TR": "KVKK",
			"GB": "UK_GDPR",
			"CH": "CH_NFADP",
			"US": "US_CCPA_CPRA",
			"CA": "CA_PIPEDA",
			"AU": "AU_PRIVACY_ACT",
			"RU": "RU_152_FZ",
			"SE": "GDPR",
			"NO": "GDPR",
			"FI": "GDPR",
			"FR": "GDPR",
			"DE": "GDPR",
			"ES": "GDPR",
		}
		for country, law_id in expected.items():
			with self.subTest(country=country):
				rule = endpoint.country_rule(country)
				self.assertEqual(rule["law_id"], law_id)
				self.assertGreater(rule["consent_age"], 0)
		# A member state age replaces the GDPR default.
		self.assertEqual(endpoint.country_rule("FR")["consent_age"], 15)
		self.assertEqual(endpoint.country_rule("IT")["consent_age"], 14)
		self.assertEqual(endpoint.country_rule("PL")["consent_age"], 16)

	def test_unknown_or_bad_country_is_refused(self):
		for country in ("TH", "", None, "GBR", "1A"):
			with self.subTest(country=country), self.assertRaises(data_protection.NoDataProtectionRuleError):
				endpoint.country_rule(country)

	def test_bad_or_duplicate_subprocessor_opens_no_version(self):
		for entry in (
			{},
			{"name": " "},
			{"name": "X", "location": "Germany"},
			{"name": "X", "owner": "Y"},
			"X",
		):
			with self.subTest(entry=entry), self.assertRaises(data_protection.SubprocessorListError):
				data_protection.subprocessors().add(entry)
		with self.assertRaises(data_protection.SubprocessorListError):
			data_protection.subprocessors().add({"name": "hetzner"})
		self.assertEqual(endpoint.subprocessors()["list_version"], 1)
		for version in ("0", "9", "abc"):
			with self.subTest(version=version), self.assertRaises(data_protection.SubprocessorListError):
				endpoint.subprocessors(list_version=version)

	def test_registry_follows_the_contract(self):
		contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
		registry = json.loads(data_protection.LAWS_FILE.read_text(encoding="utf-8"))
		law_ids = contract["$defs"]["law"]["properties"]["law_id"]["enum"]
		self.assertEqual(sorted(law["law_id"] for law in registry["laws"]), sorted(law_ids))
		self.assertEqual(
			list(data_protection.FIRST_SUBPROCESSORS), contract["x-first-subprocessor-list"]["subprocessors"]
		)
		try:
			import jsonschema
		except ImportError:
			return
		jsonschema.validate(registry, contract)
		rule_schema = {**contract["$defs"]["country_rule"], "$defs": contract["$defs"]}
		jsonschema.validate(endpoint.country_rule("RU"), rule_schema)
		list_schema = {**contract["$defs"]["subprocessor_list"], "$defs": contract["$defs"]}
		jsonschema.validate(endpoint.subprocessors(), list_schema)

	def test_a_country_under_two_laws_is_refused(self):
		law = json.loads(data_protection.LAWS_FILE.read_text(encoding="utf-8"))["laws"][0]
		with self.assertRaises(ValueError):
			data_protection.LawRegistry([law, {**law, "law_id": "GDPR"}], "test")


if __name__ == "__main__":
	unittest.main()
