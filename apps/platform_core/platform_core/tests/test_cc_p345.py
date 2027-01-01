# SPDX-License-Identifier: MIT
"""CC-P345: a Russian tenant's personal data is written first to the Russian region (152-FZ).

Expected behaviour comes from task CC-P345:

- CC-P345-A: the Russian region is set up and a Russian tenant is opened. The tenant is placed
  in the Russian region.
- CC-P345-B: the Russian region is not set up. The registration stops and says why.

Both samples go through the product entry point `platform_core.api.reseller.request_customer`
with the shipped region list. Each test builds its own sandbox site (`cc-p339.example.test`
stand-in, reused from CC-P339) and a fake `russia_data_region` setting. No Yandex Cloud account
or server is used. All data is synthetic.
"""

import json
import unittest

from platform_core.tests.test_cc_p339 import PACKAGE, CCP339Sandbox

SHIPPED = PACKAGE / "config" / "data_regions.json"
FAKE_RUSSIA = {"provider_name": "Fake Yandex Cloud", "provider_region": "ru-central1"}


def _sandbox(russia_setting):
	site = CCP339Sandbox(json.loads(SHIPPED.read_text(encoding="utf-8")))
	site.frappe.conf = {} if russia_setting is None else {"russia_data_region": russia_setting}
	return site


class CCP345Test(unittest.TestCase):
	def test_russian_tenant_is_placed_in_the_russian_region(self):
		"""CC-P345-A."""
		with _sandbox(dict(FAKE_RUSSIA)) as site:
			answer = site.api.request_customer("Örnek Rus OOO", "kontakt.ru@example.test", market="RU")
			region = site.data_region.TenantPlacement().place("RU")

		self.assertEqual(answer["status"], "Pending")
		self.assertEqual(answer["data_region"], "yandex:ru-central1")
		self.assertEqual(answer["data_zone"], "RU")
		self.assertEqual(len(site.inserted), 1)
		record = site.inserted[0]
		self.assertEqual(record.market, "RU")
		self.assertEqual(record.data_region, "yandex:ru-central1")
		self.assertEqual(record.data_provider, "yandex")
		# The provider name and the region ID come from the setting, not from the code.
		self.assertEqual(region["provider_name"], "Fake Yandex Cloud")
		self.assertEqual(region["provider_region"], "ru-central1")
		self.assertEqual(region["country"], "RU")

	def test_registration_stops_when_the_russian_region_is_not_set_up(self):
		"""CC-P345-B."""
		for setting in (None, {"provider_name": "Fake Yandex Cloud"}, {"provider_region": "RU central!"}):
			with self.subTest(setting=setting), _sandbox(setting) as site:
				with self.assertRaises(site.data_region.DataRegionUnavailableError) as raised:
					site.api.request_customer("Örnek Rus OOO", "kontakt.ru@example.test", market="RU")
				warning = site.frappe.local.response.get("data_region_error")
				# Other markets keep working while the Russian region is missing.
				self.assertEqual(site.data_region.TenantPlacement().place("DE")["zone"], "EU")

				self.assertEqual(site.inserted, [])
				self.assertEqual(raised.exception.http_status_code, 422)
				self.assertIn("russia_data_region", str(raised.exception))
				self.assertIn("RU", str(raised.exception))
				self.assertEqual(warning["code"], "DataRegionUnavailableError")
				self.assertEqual(warning["reason"], "region_not_set_up")
				self.assertEqual(warning["setting"], "russia_data_region")


if __name__ == "__main__":
	unittest.main()
