# SPDX-License-Identifier: MIT
"""CC-74: a company proves that it owns a custom domain before the domain opens its site.

The tests call the two panel endpoints the way Frappe calls them: the whitelisted functions of
`platform_core.api.domains`. The endpoints run the real `domain_ownership` service:

1. `request_domain_verification` makes a temporary verification value.
2. The company writes that value into a DNS TXT record of the domain.
3. `confirm_domain_verification` reads the TXT record and binds the domain to the site.

A bound domain is a name in the `domains` setting of the site. The real CC-68 router
(`site_routing.site_for_host`) then decides which site the domain opens.

Each test builds its own temporary site provider: a throwaway bench sites folder with
"site-a" and "site-b". No live site is created. The DNS-over-HTTPS service is a stand-in
that answers from a table, so no test reaches the network.
The matching record example (CC-74-A) and the stale value example (CC-74-B) share no data.
"""

import importlib
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ENDPOINTS = PACKAGE / "api" / "domains.py"
ADMIN = "cc74-admin@example.test"
MEMBER = "cc74-member@example.test"
DOMAIN = "www.cc74-sirket.example.test"
RECORD = f"_corecore-challenge.{DOMAIN}"


class _ThrownError(Exception):
	pass


class _ValidationError(_ThrownError):
	pass


class _PermissionError(_ThrownError):
	pass


class TemporarySites:
	"""A throwaway bench sites folder. Every test gets a new one, so the examples never mix."""

	def __init__(self):
		self._folder = tempfile.TemporaryDirectory(prefix="cc-74-")
		self.path = Path(self._folder.name)

	def add(self, site: str, **config) -> None:
		(self.path / site).mkdir()
		(self.path / site / "site_config.json").write_text(
			json.dumps({"db_name": f"_{site}", **config}), encoding="utf-8"
		)

	def config(self, site: str) -> dict:
		return json.loads((self.path / site / "site_config.json").read_text(encoding="utf-8"))

	def close(self) -> None:
		self._folder.cleanup()


class TemporaryCache:
	"""frappe.cache with the three calls the service uses. Values expire on the test clock."""

	def __init__(self, clock):
		self._clock = clock
		self._values = {}

	def set_value(self, key, cached, expires_in_sec=None):
		expires = self._clock() + timedelta(seconds=expires_in_sec) if expires_in_sec else None
		self._values[key] = (cached, expires)

	def get_value(self, key):
		cached, expires = self._values.get(key, (None, None))
		if expires is not None and self._clock() >= expires:
			self._values.pop(key, None)
			return None
		return cached

	def delete_value(self, key):
		self._values.pop(key, None)


class DnsOverHttps:
	"""Stands in for the `requests` module. It answers DNS-over-HTTPS JSON queries from a table."""

	# The name of the real requests class. The product catches exactly this name.
	class RequestException(Exception):  # noqa: N818
		pass

	def __init__(self):
		self.txt = {}
		self.queries = []

	def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
		self.queries.append(
			{
				"url": url,
				"params": params,
				"accept": (headers or {}).get("Accept"),
				"redirects": allow_redirects,
			}
		)
		name = params["name"]
		answers = [
			{"name": name, "type": 16, "data": f'"{record_text}"'} for record_text in self.txt.get(name, [])
		]
		body = {"Status": 0 if answers else 3, "Answer": answers}
		return SimpleNamespace(status_code=200, content=json.dumps(body).encode(), json=lambda: body)


def update_site_config(key, setting, validate=True, site_config_path=None):
	"""The file write of frappe.installer.update_site_config (Frappe 16, installer.py:701)."""
	path = Path(site_config_path)
	config = json.loads(path.read_text(encoding="utf-8"))
	config[key] = setting
	path.write_text(json.dumps(config, indent=1, sort_keys=True), encoding="utf-8")


class DomainSiteCase(unittest.TestCase):
	"""Two temporary sites, a test clock and the real endpoints. It holds no test of its own."""

	def setUp(self):
		self.now = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
		self.sites = TemporarySites()
		self.addCleanup(self.sites.close)
		self.sites.add("site-a")
		self.sites.add("site-b", domains=["b.example.test"])
		self.dns = DnsOverHttps()
		self.frappe = self.stand_in_frappe()
		self.endpoints, self.service, self.router = self.load()

	def stand_in_frappe(self):
		frappe = types.ModuleType("frappe")
		frappe.ValidationError = _ValidationError
		frappe.PermissionError = _PermissionError
		frappe._ = lambda text, context=None: text

		def throw(message, exception=_ValidationError, title=None):
			raise exception(message)

		frappe.throw = throw
		frappe.whitelist = lambda **options: lambda function: function
		frappe.session = SimpleNamespace(user=ADMIN)
		frappe.roles = {ADMIN: ["Tenant Admin"], MEMBER: ["Website User"]}
		frappe.get_roles = lambda user=None: frappe.roles.get(frappe.session.user, [])
		frappe.local = SimpleNamespace(site="site-a", sites_path=str(self.sites.path))
		frappe.conf = {}
		frappe.cache = TemporaryCache(lambda: self.now)

		rate_limiter = types.ModuleType("frappe.rate_limiter")
		rate_limiter.rate_limit = lambda **options: lambda function: function
		installer = types.ModuleType("frappe.installer")
		installer.update_site_config = update_site_config
		frappe.rate_limiter = rate_limiter
		frappe.installer = installer
		werkzeug_exceptions = types.ModuleType("werkzeug.exceptions")
		werkzeug_exceptions.NotFound = type("NotFound", (Exception,), {})
		werkzeug = types.ModuleType("werkzeug")
		werkzeug.exceptions = werkzeug_exceptions
		self.stand_ins = {
			"frappe": frappe,
			"frappe.rate_limiter": rate_limiter,
			"frappe.installer": installer,
			"requests": self.dns,
			"werkzeug": werkzeug,
			"werkzeug.exceptions": werkzeug_exceptions,
		}
		return frappe

	def load(self):
		"""Import the endpoint file as Frappe does, with the real service and router behind it."""
		names = ("platform_core.net.site_routing", "platform_core.net.domain_ownership")
		with patch.dict(sys.modules, self.stand_ins):
			# A previous hook import can leave stale service attributes on the package.
			sys.modules.pop("platform_core.net", None)
			for name in names:
				sys.modules.pop(name, None)
			spec = importlib.util.spec_from_file_location("cc74_domains", ENDPOINTS)
			endpoints = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(endpoints)
			service = sys.modules["platform_core.net.domain_ownership"]
			router = sys.modules["platform_core.net.site_routing"]
		# The test clock replaces the wall clock of the product.
		service.now = lambda: self.now
		return endpoints, service, router

	def opens(self, host: str, site: str) -> bool:
		return self.router.site_for_host(self.sites.path, site, host) == site


class DomainOwnershipTest(DomainSiteCase):
	def test_cc_74_a_matching_record_binds_the_domain_to_the_company(self):
		challenge = self.endpoints.request_domain_verification(domain="WWW.cc74-sirket.example.test.")
		self.assertEqual(challenge["domain"], DOMAIN)
		self.assertEqual(challenge["record_type"], "TXT")
		self.assertEqual(challenge["record_name"], RECORD)
		self.assertTrue(challenge["record_value"].startswith("corecore-domain-verification="))
		self.assertGreaterEqual(len(challenge["record_value"]), len("corecore-domain-verification=") + 32)
		self.assertFalse(challenge["bound"])
		# The value is temporary: it ends 24 hours after it was made.
		self.assertEqual(datetime.fromisoformat(challenge["expires_at"]), self.now + timedelta(hours=24))
		# Before the record exists, the domain opens no site.
		self.assertFalse(self.opens(DOMAIN, "site-a"))

		# The company writes the value into its DNS. Another TXT value may sit beside it.
		self.dns.txt[RECORD] = ["v=spf1 -all", challenge["record_value"]]
		self.now += timedelta(hours=1)
		binding = self.endpoints.confirm_domain_verification(domain=DOMAIN)

		self.assertEqual(binding, {"domain": DOMAIN, "display_domain": DOMAIN, "bound": True})
		self.assertEqual(self.sites.config("site-a")["domains"], [DOMAIN])
		self.assertTrue(self.opens(DOMAIN, "site-a"))
		# The domain belongs to site A only. Site B keeps its own domain.
		self.assertFalse(self.opens(DOMAIN, "site-b"))
		self.assertEqual(self.sites.config("site-b")["domains"], ["b.example.test"])
		# The query went to the pinned DNS-over-HTTPS service, without redirects.
		self.assertEqual(
			self.dns.queries[-1],
			{
				"url": "https://cloudflare-dns.com/dns-query",
				"params": {"name": RECORD, "type": "TXT"},
				"accept": "application/dns-json",
				"redirects": False,
			},
		)
		# The value is used once. A second confirm reports the binding and writes nothing new.
		self.assertEqual(self.endpoints.confirm_domain_verification(domain=DOMAIN), binding)
		self.assertEqual(self.sites.config("site-a")["domains"], [DOMAIN])

	def test_cc_74_b_stale_verification_value_opens_no_new_binding(self):
		old = self.endpoints.request_domain_verification(domain=DOMAIN)
		# A new request replaces the value. The DNS record still holds the old one.
		new = self.endpoints.request_domain_verification(domain=DOMAIN)
		self.assertNotEqual(old["record_value"], new["record_value"])
		self.dns.txt[RECORD] = [old["record_value"]]

		with self.assertRaises(self.service.OwnershipNotProven):
			self.endpoints.confirm_domain_verification(domain=DOMAIN)
		self.assertNotIn("domains", self.sites.config("site-a"))
		self.assertFalse(self.opens(DOMAIN, "site-a"))

		# The current value is stale too once its 24 hours have passed.
		self.dns.txt[RECORD] = [new["record_value"]]
		self.now += timedelta(hours=24)
		with self.assertRaises(self.service.ChallengeMissing):
			self.endpoints.confirm_domain_verification(domain=DOMAIN)
		self.assertNotIn("domains", self.sites.config("site-a"))
		self.assertFalse(self.opens(DOMAIN, "site-a"))

	def test_only_the_company_administrator_verifies_a_domain(self):
		self.frappe.session.user = MEMBER
		with self.assertRaises(_PermissionError):
			self.endpoints.request_domain_verification(domain=DOMAIN)
		with self.assertRaises(_PermissionError):
			self.endpoints.confirm_domain_verification(domain=DOMAIN)
		self.assertEqual(self.dns.queries, [])

	def test_a_domain_of_another_company_or_a_bad_name_is_refused(self):
		with self.assertRaises(self.service.DomainTaken):
			self.endpoints.request_domain_verification(domain="b.example.test")
		self.sites.add("site-c.example.test")
		with self.assertRaises(self.service.DomainTaken):
			self.endpoints.request_domain_verification(domain="site-c.example.test")
		for bad in (None, "", "localhost", "192.0.2.10", "*.example.test", "a.example.test:443", "tek", 42):
			with self.subTest(bad=bad), self.assertRaises(self.service.DomainNotAllowed):
				self.endpoints.request_domain_verification(domain=bad)

	def test_another_company_cannot_use_a_value_made_for_this_site(self):
		challenge = self.endpoints.request_domain_verification(domain=DOMAIN)
		self.dns.txt[RECORD] = [challenge["record_value"]]
		# Site B asks to confirm without its own request. Each site keeps its own values.
		self.frappe.local.site = "site-b"
		self.frappe.cache = TemporaryCache(lambda: self.now)
		with self.assertRaises(self.service.ChallengeMissing):
			self.endpoints.confirm_domain_verification(domain=DOMAIN)
		self.assertEqual(self.sites.config("site-b")["domains"], ["b.example.test"])

	def test_dns_service_failure_binds_nothing(self):
		self.endpoints.request_domain_verification(domain=DOMAIN)

		def fail(*args, **kwargs):
			raise self.dns.RequestException("timeout")

		self.dns.get = fail
		with self.assertRaises(self.service.ResolverUnavailable):
			self.endpoints.confirm_domain_verification(domain=DOMAIN)
		self.assertNotIn("domains", self.sites.config("site-a"))


if __name__ == "__main__":
	unittest.main()
