# SPDX-License-Identifier: MIT
"""CC-P339: place a new tenant in a Hetzner or AWS data region that may serve its market.

Expected behaviour comes from task CC-P339:

- CC-P339-A: a tenant in Germany is opened. The tenant is placed in an EU region.
- CC-P339-B: a tenant in Russia is opened. The registration stops and warns about the data
  location.

Both samples go through the product entry point `platform_core.api.reseller.request_customer`.
Each test builds its own `CCP339Sandbox` with its own site and a fake region setting
(`cc-p339.example.test`). Only the Frappe framework boundary is stood in, so no bench is needed.
All data is synthetic. No AWS account or server is used.
"""

import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

SITE = "cc-p339.example.test"
EU_MARKETS = ["DE", "FR", "ES", "SE", "FI", "NO", "CH", "GB"]
FAKE_SETTING = {
	"providers": {"hetzner": "Hetzner", "aws": "Amazon Web Services"},
	"regions": [
		{
			"code": "aws:us-east-1",
			"provider": "aws",
			"provider_region": "us-east-1",
			"location": "Fake Virginia",
			"country": "US",
			"zone": "US",
			"markets": ["US"],
		},
		{
			"code": "aws:eu-central-1",
			"provider": "aws",
			"provider_region": "eu-central-1",
			"location": "Fake Frankfurt",
			"country": "DE",
			"zone": "EU",
			"markets": EU_MARKETS,
		},
		{
			"code": "hetzner:hel1",
			"provider": "hetzner",
			"provider_region": "hel1",
			"location": "Fake Helsinki",
			"country": "FI",
			"zone": "EU",
			"markets": EU_MARKETS,
		},
	],
}


class StandInValidationError(Exception):
	pass


def _module(name, **attributes):
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class CCP339Sandbox:
	"""One stand-in Frappe site. Inserted records are kept, nothing leaves the process."""

	def __init__(self, setting):
		self.setting = setting
		self.inserted = []
		self.frappe = self._frappe()

	def _frappe(self):
		sandbox = self

		class Doc(SimpleNamespace):
			def insert(self, ignore_permissions=False):
				self.name = f"req-{len(sandbox.inserted) + 1}"
				sandbox.inserted.append(self)
				return self

		def throw(message, exc=None):
			raise (exc or StandInValidationError)(message)

		framework_utils = _module(
			"frappe.utils",
			now_datetime=lambda: "2026-12-26 12:00:00",
			validate_email_address=lambda email: "@" in email,
		)
		return _module(
			"frappe",
			_=lambda text, context=None: text,
			whitelist=lambda *a, **k: (lambda function: function),
			ValidationError=StandInValidationError,
			PermissionError=PermissionError,
			DoesNotExistError=LookupError,
			throw=throw,
			get_roles=lambda: ["Reseller Admin"],
			get_doc=lambda doctype=None, **values: Doc(doctype=doctype, **values),
			session=SimpleNamespace(user="bayi.yonetici@example.test"),
			local=SimpleNamespace(site=SITE, response={}),
			conf={},
			utils=framework_utils,
		)

	def __enter__(self):
		self._patch = patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": self.frappe.utils})
		self._patch.start()
		for name in list(sys.modules):
			if name == "platform_core.api" or name.startswith(
				("platform_core.api.", "platform_core.reseller", "platform_core.data_region")
			):
				del sys.modules[name]
		api_pkg = _module("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		sys.modules["platform_core.api"] = api_pkg
		self.data_region = importlib.import_module("platform_core.data_region")
		self._setting = patch.object(self.data_region, "read_setting", lambda: self.setting)
		self._setting.start()
		self.api = importlib.import_module("platform_core.api.reseller")
		return self

	def __exit__(self, *exc):
		self._setting.stop()
		self._patch.stop()
		for name in list(sys.modules):
			if name == "platform_core.api" or name.startswith(
				("platform_core.api.", "platform_core.reseller", "platform_core.data_region")
			):
				del sys.modules[name]
		return False


class CCP339Test(unittest.TestCase):
	def test_german_tenant_is_placed_in_an_eu_region(self):
		"""CC-P339-A."""
		with CCP339Sandbox(json.loads(json.dumps(FAKE_SETTING))) as site:
			answer = site.api.request_customer("Örnek Alman GmbH", "kontakt@example.test", market="DE")

		self.assertEqual(answer["status"], "Pending")
		self.assertEqual(answer["data_region"], "aws:eu-central-1")
		self.assertEqual(answer["data_zone"], "EU")
		self.assertEqual(len(site.inserted), 1)
		record = site.inserted[0]
		self.assertEqual(record.market, "DE")
		self.assertEqual(record.data_region, "aws:eu-central-1")
		self.assertEqual(record.data_provider, "aws")
		self.assertEqual(record.reseller_tenant, SITE)
		# Every region the tenant could land in serves its market.
		for region in FAKE_SETTING["regions"]:
			if region["code"] == record.data_region:
				self.assertIn("DE", region["markets"])

	def test_russian_tenant_registration_stops_with_a_data_location_warning(self):
		"""CC-P339-B."""
		with CCP339Sandbox(json.loads(json.dumps(FAKE_SETTING))) as site:
			with self.assertRaises(site.data_region.DataRegionUnavailableError) as raised:
				site.api.request_customer("Örnek Rus OOO", "kontakt.ru@example.test", market="RU")
			warning = site.frappe.local.response.get("data_region_error")

		self.assertEqual(site.inserted, [])
		self.assertIn("data region", str(raised.exception))
		self.assertIn("RU", str(raised.exception))
		self.assertEqual(warning["code"], "DataRegionUnavailableError")
		self.assertEqual(warning["market"], "RU")
		self.assertEqual(raised.exception.http_status_code, 422)

	def test_shipped_region_list_covers_both_providers_and_only_a_set_up_russian_region(self):
		setting = json.loads((PACKAGE / "config" / "data_regions.json").read_text(encoding="utf-8"))
		providers = {region["provider"] for region in setting["regions"]}
		# CC-P345 adds the Yandex Cloud region for Russia. Its ID comes from a setting.
		self.assertEqual(providers, {"hetzner", "aws", "yandex"})
		self.assertIn("hetzner:fsn1", {region.get("code") for region in setting["regions"]})
		self.assertIn("aws:eu-central-1", {region.get("code") for region in setting["regions"]})
		for region in setting["regions"]:
			if "RU" in region["markets"]:
				self.assertEqual(region["provider_setting"], "russia_data_region")
		with CCP339Sandbox(setting) as site:
			placement = site.data_region.TenantPlacement()
			self.assertEqual(placement.place("DE")["zone"], "EU")
			for market in ("GB", "US", "CA", "CH", "SE", "NO", "FI", "FR", "ES", "AU"):
				with self.subTest(market=market):
					self.assertTrue(placement.candidates(market))
			self.assertEqual(placement.candidates("RU"), [])

	def test_region_list_with_a_repeated_code_is_refused(self):
		setting = json.loads(json.dumps(FAKE_SETTING))
		setting["regions"].append(dict(setting["regions"][0]))
		with CCP339Sandbox(setting) as site:
			with self.assertRaises(site.data_region.DataRegionSettingError):
				site.api.request_customer("Örnek", "ornek@example.test", market="DE")
		self.assertEqual(site.inserted, [])


if __name__ == "__main__":
	unittest.main()
