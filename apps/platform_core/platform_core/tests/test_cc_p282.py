# SPDX-License-Identifier: MIT
"""CC-P282: country, subdivision and macro region codes come from one catalogue.

Expected behaviour comes from task CC-P282 and `contracts/region_catalogue.json`:

- CC-P282-A: the code TR-34 returns the Istanbul subdivision of the country TR.
- CC-P282-B: the macro region of TR is the UN M.49 code 145.
- CC-P282-C: a fake boundary policy gives readers of two countries two views. Each reader gets
  their own view.

The tests call the HTTP endpoints in `platform_core.api.region_catalogue`, where the product reads
the catalogue. Each test uses its own sample data. When no Frappe bench is installed, only the
framework boundary is stood in. The boundary policy is always a fake: the core has no map data.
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
ROOT = PACKAGE.parents[2]
CONTRACT_TABLE = ROOT / "contracts" / "region_catalogue.json"
APP_TABLE = PACKAGE / "config" / "region_catalogue.json"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

POLICY_PATH = "platform_core.tests.test_cc_p282.FakeBoundaryPolicy"


class FakeBoundaryPolicy:
	"""Stands in for a site's boundary policy. Readers in AA and BB see two different made up views."""

	VIEWS = {"AA": "view-of-aa", "BB": "view-of-bb"}

	def view_for(self, reader_country):
		return self.VIEWS.get(reader_country, "neutral")


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in the Frappe boundary when no bench is installed."""

	class ValidationError(Exception):
		pass

	class PermissionError(ValidationError):
		pass

	class DoesNotExistError(ValidationError):
		pass

	def throw(message, exc=ValidationError):
		raise exc(message)

	whitelisted = []
	guest_methods = []

	def whitelist(allow_guest=False, **_kwargs):
		"""Record the endpoint like Frappe does: guests may call only the functions in guest_methods."""

		def register(function):
			whitelisted.append(function)
			if allow_guest:
				guest_methods.append(function)
			return function

		return register

	def rate_limit(**_kwargs):
		return lambda function: function

	defaults = {}
	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__dict__.update(
		_=lambda text, context=None: text,
		ValidationError=ValidationError,
		PermissionError=PermissionError,
		DoesNotExistError=DoesNotExistError,
		throw=throw,
		whitelist=whitelist,
		whitelisted=whitelisted,
		guest_methods=guest_methods,
		conf={},
		hooks={},
		session=types.SimpleNamespace(user="reader@example.com"),
		db=types.SimpleNamespace(
			get_default=lambda key, user=None: defaults.get((key, user)),
			get_value=lambda *_args, **_kwargs: None,
		),
		get_hooks=lambda name: frappe_mod.hooks.get(name, []),
		get_attr=lambda path: getattr(
			importlib.import_module(path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1]
		),
		defaults=defaults,
	)
	rate_limiter = types.ModuleType("frappe.rate_limiter")
	rate_limiter.rate_limit = rate_limit
	frappe_mod.rate_limiter = rate_limiter
	# The package start file of platform_core.api loads the identity endpoints. They are not needed.
	api_pkg = types.ModuleType("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {"frappe": frappe_mod, "frappe.rate_limiter": rate_limiter, "platform_core.api": api_pkg}


def _load():
	if REAL_FRAPPE:
		import frappe

		return frappe, importlib.import_module("platform_core.api.region_catalogue"), {}
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		for name in (
			"platform_core.api.region_catalogue",
			"platform_core.sdk.region_catalogue",
			"platform_core.shell.session_locale",
		):
			sys.modules.pop(name, None)
		module = importlib.import_module("platform_core.api.region_catalogue")
	return stand_ins["frappe"], module, stand_ins


frappe, api, STAND_INS = _load()


class CCP282Test(unittest.TestCase):
	def setUp(self):
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
		else:
			# The SDK imports Frappe only when it reads the site's policy, so keep the stand in loaded.
			modules = patch.dict(sys.modules, STAND_INS)
			modules.start()
			self.addCleanup(modules.stop)

	def use_policy(self):
		"""Choose the fake policy as the site's boundary policy."""
		if REAL_FRAPPE:
			hooks = patch("frappe.get_hooks", side_effect=lambda name: [POLICY_PATH])
			conf = patch.dict(frappe.conf, {"boundary_policy": POLICY_PATH})
		else:
			hooks = patch.dict(frappe.hooks, {"boundary_policies": [POLICY_PATH]})
			conf = patch.dict(frappe.conf, {"boundary_policy": POLICY_PATH})
		hooks.start()
		conf.start()
		self.addCleanup(hooks.stop)
		self.addCleanup(conf.stop)

	def as_reader(self, country):
		"""Make the session user a reader whose own country setting is `country`."""
		user = f"reader-{country.lower()}@example.com"
		if REAL_FRAPPE:
			reader = patch("platform_core.api.region_catalogue.user_country", return_value=country)
			reader.start()
			self.addCleanup(reader.stop)
		else:
			frappe.defaults[("country", user)] = country
			self.addCleanup(frappe.defaults.pop, ("country", user), None)
			frappe.session.user = user
		return user

	def test_cc_p282_a_subdivision_code_returns_istanbul_of_tr(self):
		answer = api.get_region_catalogue(code="tr-34")

		self.assertEqual(answer["label"], "Country / Region")
		entry = answer["entry"]
		self.assertEqual(entry["kind"], "subdivision")
		self.assertEqual(entry["code"], "TR-34")
		self.assertEqual(entry["name"], "İstanbul")
		self.assertEqual(entry["standard"], "ISO 3166-2")
		self.assertEqual(entry["country"]["code"], "TR")
		self.assertEqual(entry["country"]["standard"], "ISO 3166-1")

	def test_cc_p282_b_macro_region_of_tr_is_m49_145(self):
		entry = api.get_region_catalogue(code="TR")["entry"]

		self.assertEqual(entry["kind"], "country")
		self.assertEqual((entry["alpha3"], entry["numeric"]), ("TUR", "792"))
		self.assertEqual(entry["macro_region"]["code"], "145")
		self.assertEqual(entry["macro_region"]["standard"], "UN M.49")
		self.assertEqual([region["code"] for region in entry["regions"]], ["145", "142", "001"])

	def test_cc_p282_c_fake_policy_gives_each_reader_their_own_view(self):
		self.use_policy()

		self.as_reader("AA")
		first = api.get_boundary_view()
		self.as_reader("BB")
		second = api.get_boundary_view()

		self.assertEqual((first["reader_country"], first["view"]), ("AA", "view-of-aa"))
		self.assertEqual((second["reader_country"], second["view"]), ("BB", "view-of-bb"))
		self.assertEqual(first["policy"], POLICY_PATH)

	def test_without_site_policy_every_reader_gets_the_neutral_view(self):
		self.as_reader("AA")
		answer = api.get_boundary_view()

		self.assertEqual((answer["view"], answer["policy"]), ("neutral", "default"))

	def test_policy_not_listed_in_the_hook_is_not_loaded(self):
		conf = patch.dict(frappe.conf, {"boundary_policy": POLICY_PATH})
		conf.start()
		self.addCleanup(conf.stop)
		self.as_reader("AA")

		with self.assertRaises(frappe.ValidationError):
			api.get_boundary_view()

	def test_unknown_code_is_not_found(self):
		for code in ("TR-99", "ZZ", "999", "not a code"):
			with self.subTest(code=code), self.assertRaises(frappe.ValidationError):
				api.get_region_catalogue(code=code)

	def test_full_catalogue_lists_all_three_standards(self):
		answer = api.get_region_catalogue()

		self.assertEqual(answer["label"], "Country / Region")
		self.assertIn("TR", {country["code"] for country in answer["countries"]})
		self.assertEqual(sum(row["country"] == "TR" for row in answer["subdivisions"]), 81)
		self.assertIn("145", {region["code"] for region in answer["regions"]})

	@unittest.skipUnless(CONTRACT_TABLE.exists(), "contracts/ is not installed with the app")
	def test_app_copy_equals_contract_table(self):
		contract = json.loads(CONTRACT_TABLE.read_text(encoding="utf-8"))
		copy = json.loads(APP_TABLE.read_text(encoding="utf-8"))
		contract.pop("$comment", None)
		copy.pop("$comment", None)
		self.assertEqual(copy, contract)


if __name__ == "__main__":
	unittest.main()
