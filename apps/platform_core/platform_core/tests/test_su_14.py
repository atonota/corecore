# SPDX-License-Identifier: MIT
"""SU-14: Suite's mail dependencies are checked apart, and a site without mail keeps its other products.

The tests call the site endpoint `platform_core.setup.suite_mail.get_mail_dependencies`.
A stand-in Frappe module replaces the site. A stand-in `suite.mail` follows Suite commit 66a0209:
the JMAP URL is `server_url` in Mail Settings, the mail directory is Suite Cloud or a Mailroom
connection entered in Mail Settings, and Suite Cloud is three site config keys. No mail server,
Mailroom, Suite Cloud or email is reached:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/tests -p test_su_14.py -v
"""

import sys
import unittest
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

# Fake Suite Cloud site config: each of the three keys holds a placeholder value.
CLOUD = dict.fromkeys(("suite_cloud_url", "suite_cloud_tenant", "suite_cloud_secret"), "example-test-value")
JMAP_ONLY = {"server_url": "https://jmap.example.test"}
DIRECT_MAILROOM = {**JMAP_ONLY, "mail_tenant": "acme", "mail_connection_source": "Direct"}
OTHER_PRODUCTS = ("drive", "writer", "sheets", "slides", "draw")


class TrialSite:
	"""One isolated su_14 trial site: its installed apps, site config, Mail Settings and users."""

	def __init__(self, apps=("frappe", "platform_core", "suite"), conf=None, mail=None, broken=False):
		self.apps, self.conf, self.mail, self.broken = list(apps), dict(conf or {}), dict(mail or {}), broken
		self.roles = {"admin@acme.test": ["System Manager"], "clerk@acme.test": ["Employee"]}
		self.settings_readers = {"admin@acme.test"}
		self.user = "Guest"

	def frappe_module(self):
		frappe = ModuleType("frappe")
		frappe.PermissionError = PermissionError
		frappe.whitelist = lambda **_kwargs: lambda fn: fn
		frappe.get_installed_apps = lambda: list(self.apps)

		def only_for(role):
			if role not in self.roles.get(self.user, []):
				raise PermissionError(f"{self.user} lacks {role}")

		def throw(message, exc=Exception):
			raise exc(message)

		frappe.only_for = only_for
		frappe._ = str
		frappe.throw = throw
		frappe.has_permission = lambda doctype, ptype: doctype == "System Settings" and self.user in self.settings_readers
		return frappe

	def suite_mail_module(self):
		mail = ModuleType("suite.mail")

		def is_configured():
			return all(self.conf.get(key) for key in CLOUD)

		def is_server_configured():
			if self.broken:
				raise ConnectionError("Mail Settings unreadable: tenant value example-test-value")
			return bool(self.mail.get("server_url"))

		def is_directory_configured():
			return is_configured() or bool(self.mail.get("mail_tenant") and self.mail.get("mail_connection_source") == "Direct")

		mail.is_configured = is_configured
		mail.is_server_configured = is_server_configured
		mail.is_directory_configured = is_directory_configured
		return mail

	def call(self, user):
		"""Call the endpoint as `user` on this site only."""
		self.user = user
		modules = {"frappe": self.frappe_module(), "suite": ModuleType("suite"), "suite.mail": self.suite_mail_module()}
		if "suite" not in self.apps:
			modules.pop("suite.mail")
		with patch.dict(sys.modules, modules):
			sys.modules.pop("platform_core.setup.suite_mail", None)
			return import_module("platform_core.setup.suite_mail").get_mail_dependencies()


def available(report):
	return sorted(name for name, product in report["products"].items() if product["available"])


class SuiteMailDependencyTests(unittest.TestCase):
	def test_a_each_pinned_dependency_is_reported_apart(self):
		report = TrialSite(mail=JMAP_ONLY).call("admin@acme.test")
		self.assertEqual(report["suite_commit"], "66a0209221d1eaee26042cdaadda8d26ff3a6f1a")
		self.assertEqual(
			report["dependencies"],
			{"jmap": "ready", "stalwart": "ready", "mailroom": "missing", "suite_cloud": "missing"},
		)
		self.assertEqual(available(report), sorted((*OTHER_PRODUCTS, "calendar", "mail")))
		self.assertEqual(report["products"]["mail_admin"]["missing"], ["mailroom"])
		self.assertEqual(report["products"]["meet"]["missing"], ["suite_cloud"])

		direct = TrialSite(mail=DIRECT_MAILROOM).call("admin@acme.test")
		self.assertEqual(direct["dependencies"]["mailroom"], "ready")
		self.assertEqual(direct["dependencies"]["suite_cloud"], "missing")
		self.assertTrue(direct["products"]["mail_admin"]["available"])

		cloud = TrialSite(conf=CLOUD, mail=JMAP_ONLY).call("admin@acme.test")
		self.assertEqual(set(cloud["dependencies"].values()), {"ready"})
		self.assertEqual(len(available(cloud)), len(cloud["products"]))

	def test_b_site_without_mail_keeps_other_products(self):
		report = TrialSite().call("admin@acme.test")
		self.assertEqual(set(report["dependencies"].values()), {"missing"})
		self.assertEqual(available(report), sorted(OTHER_PRODUCTS))
		self.assertEqual(report["products"]["mail"]["missing"], ["jmap", "stalwart"])

		broken = TrialSite(conf=CLOUD, broken=True).call("admin@acme.test")
		self.assertEqual(broken["dependencies"]["jmap"], "error")
		self.assertEqual(broken["dependencies"]["stalwart"], "error")
		self.assertEqual(broken["dependencies"]["suite_cloud"], "ready")
		self.assertEqual(available(broken), sorted((*OTHER_PRODUCTS, "mail_admin", "meet")))
		self.assertNotIn("example-test-value", repr(broken))

	def test_site_without_suite_reports_not_installed(self):
		report = TrialSite(apps=("frappe", "platform_core")).call("admin@acme.test")
		self.assertFalse(report["suite_installed"])
		self.assertEqual(set(report["dependencies"].values()), {"not_installed"})
		self.assertEqual(available(report), [])

	def test_role_without_system_manager_is_refused(self):
		with self.assertRaises(PermissionError):
			TrialSite(conf=CLOUD, mail=JMAP_ONLY).call("clerk@acme.test")
		with self.assertRaises(PermissionError):
			TrialSite(conf=CLOUD, mail=JMAP_ONLY).call("Guest")
		no_settings_read = TrialSite(conf=CLOUD, mail=JMAP_ONLY)
		no_settings_read.settings_readers = set()
		with self.assertRaises(PermissionError):
			no_settings_read.call("admin@acme.test")

	def test_two_companies_read_only_their_own_site(self):
		acme = TrialSite(conf=CLOUD, mail=JMAP_ONLY)
		globex = TrialSite()
		self.assertEqual(acme.call("admin@acme.test")["dependencies"]["suite_cloud"], "ready")
		self.assertEqual(globex.call("admin@acme.test")["dependencies"]["suite_cloud"], "missing")
		self.assertEqual(acme.call("admin@acme.test")["dependencies"]["jmap"], "ready")


if __name__ == "__main__":
	unittest.main()
