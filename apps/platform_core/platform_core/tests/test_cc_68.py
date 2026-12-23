# SPDX-License-Identifier: MIT
"""CC-68: a domain opens only the site that registered it.

The hook runs where Frappe calls it: the `before_request` list of hooks.py. Each test
builds its own temporary sites folder (the temporary site provider). No live site is created.
Requests are real Werkzeug requests, so `request.host` behaves as in production.
The tests replace `frappe` with a small stand-in, so they run with plain `unittest` too.
"""

import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.exceptions import NotFound
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

APP = Path(__file__).resolve().parents[1]
HOOKS = APP / "hooks.py"
PIN_HOOK = "platform_core.net.site_routing.pin_request_site"
EARLIER_HOOKS = [
	"platform_core.development_access.guard_development_endpoints",
	"platform_core.observability.server_timing.start_request_timer",
]


class TemporarySites:
	"""A throwaway bench sites folder. Every test gets a new one, so the examples never mix."""

	def __init__(self):
		self._folder = tempfile.TemporaryDirectory(prefix="cc-68-")
		self.path = Path(self._folder.name)
		# The bench web server's fallback: with serve_default_site, an unknown host gets this site.
		self.write(
			self.path / "common_site_config.json", {"serve_default_site": True, "default_site": "site-a"}
		)
		(self.path / "assets").mkdir()

	def add(self, site: str, **config) -> None:
		(self.path / site).mkdir()
		self.write(self.path / site / "site_config.json", {"db_name": f"_{site}", **config})

	def close(self) -> None:
		self._folder.cleanup()

	@staticmethod
	def write(path: Path, settings: dict) -> None:
		path.write_text(json.dumps(settings), encoding="utf-8")


def before_request_hooks() -> list[str]:
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "before_request" for target in node.targets
		):
			return ast.literal_eval(node.value)
	raise AssertionError("hooks.py has no before_request list")


class DomainRoutingTest(unittest.TestCase):
	def setUp(self):
		self.sites = TemporarySites()
		self.addCleanup(self.sites.close)
		self.sites.add("site-a", domains=["a.example.test"])
		self.sites.add("site-b", domains=[{"domain": "b.example.test", "ssl": False}])
		self.frappe = SimpleNamespace(local=SimpleNamespace(sites_path=str(self.sites.path)))
		self.hook = self.load_hook()

	def load_hook(self):
		"""Import the hook exactly as Frappe does: the dotted path from hooks.py."""
		hooks = before_request_hooks()
		self.assertEqual(hooks.count(PIN_HOOK), 1)
		# Only the G-40 refusal and the Server-Timing clock may run before the site is fixed.
		self.assertEqual(hooks[: hooks.index(PIN_HOOK)], EARLIER_HOOKS)
		module_name, _separator, function_name = PIN_HOOK.rpartition(".")
		spec = importlib.util.find_spec(module_name)
		self.assertIsNotNone(spec, f"{module_name} does not exist")
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			spec.loader.exec_module(module)
		return getattr(module, function_name)

	def open_request(self, host: str, site: str, site_header: str | None = None, peer="127.0.0.1"):
		"""Frappe has picked `site` for this request. The hook now runs."""
		if hasattr(self.frappe.local, "request_site"):
			del self.frappe.local.request_site
		headers = {"Host": host}
		if site_header is not None:
			headers["X-Frappe-Site-Name"] = site_header
		self.frappe.local.site = site
		self.frappe.local.request = Request(
			EnvironBuilder(
				path="/api/method/ping", headers=headers, environ_base={"REMOTE_ADDR": peer}
			).get_environ()
		)
		self.hook()

	def assert_refused(self, host: str, site: str, site_header: str | None = None):
		with self.assertRaises(NotFound):
			self.open_request(host, site, site_header)
		self.assertFalse(hasattr(self.frappe.local, "request_site"))

	def test_cc_68_a_registered_domain_opens_only_site_a(self):
		self.open_request("a.example.test", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")

		# The same domain with a port and capitals still names site A.
		self.open_request("A.Example.Test:443", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")

		# A forged site header put site B behind A's domain. Site B's context must not open.
		self.assert_refused("a.example.test", "site-b", site_header="site-b")

	def test_cc_68_b_unregistered_domain_never_falls_back_to_first_site(self):
		# The web server fell back to the default (first) site because no site has this name.
		self.assert_refused("kayitsiz.example.test", "site-a")
		# A public address with no site header is not a site either.
		self.assert_refused("192.0.2.10", "site-a")

	def test_a_site_cannot_claim_another_sites_folder_name(self):
		self.sites.add("site-c", domains=["site-a", "a.example.test"])
		self.assert_refused("site-a", "site-c", site_header="site-c")
		# A folder has one owner. A duplicated alias cannot select either site.
		self.open_request("site-a", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")
		self.assert_refused("a.example.test", "site-a")
		self.assert_refused("a.example.test", "site-c", site_header="site-c")

	def test_site_name_and_host_name_are_registered_names(self):
		self.sites.add("site-d.example.test", host_name="https://panel.d.example.test")
		self.open_request("site-d.example.test", "site-d.example.test")
		self.assertEqual(self.frappe.local.request_site, "site-d.example.test")
		self.open_request("panel.d.example.test", "site-d.example.test")
		self.assertEqual(self.frappe.local.request_site, "site-d.example.test")

	def test_a_new_domain_counts_from_the_next_request(self):
		self.assert_refused("yeni.example.test", "site-b")
		self.sites.write(
			self.sites.path / "site-b" / "site_config.json",
			{"db_name": "_site-b", "domains": ["b.example.test", "yeni.example.test"]},
		)
		self.open_request("yeni.example.test", "site-b")
		self.assertEqual(self.frappe.local.request_site, "site-b")

	def test_header_cannot_register_an_address(self):
		for host in ("8.8.8.8", "10.0.0.5", "localhost", "127.0.0.1", "[::1]"):
			with self.subTest(host=host):
				self.assert_refused(host, "site-a", site_header="site-a")
		self.sites.add("site-c", site_header_hosts=["8.8.8.8", "localhost"])
		self.assert_refused("8.8.8.8", "site-c", site_header="site-c")
		self.assert_refused("127.0.0.1", "site-c", site_header="site-c")
		self.sites.add("site-d", site_header_hosts="localhost")
		self.assert_refused("localhost", "site-d", site_header="site-d")

	def test_internal_callers_name_the_site_by_header(self):
		self.sites.write(
			self.sites.path / "site-a" / "site_config.json",
			{
				"site_header_peers": ["127.0.0.1"],
				"site_header_hosts": ["127.0.0.1", "localhost", "::1", "10.0.0.5"],
			},
		)
		with self.assertRaises(NotFound):
			self.open_request("localhost", "site-a", site_header="site-a", peer="8.8.8.8")
		# Browser tests, socket.io and port-per-site benches call a loopback address.
		for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000", "10.0.0.5"):
			with self.subTest(host=host):
				self.open_request(host, "site-a", site_header="site-a")
				self.assertEqual(self.frappe.local.request_site, "site-a")
		# Without the header, the default site never answers an internal address.
		self.assert_refused("127.0.0.1:8000", "site-a")
		# The header must name the site that Frappe opened.
		self.assert_refused("127.0.0.1:8000", "site-a", site_header="site-b")

	def test_verified_alias_and_session_guard_share_the_same_site(self):
		from platform_core.site_guard import FrappeSiteRuntime, SiteGuard

		def deny(message, error):
			raise error(message)

		self.frappe.throw = deny
		self.frappe._ = lambda text, **kwargs: text
		self.frappe.PermissionError = PermissionError
		guard = SiteGuard(FrappeSiteRuntime(), None)
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			self.open_request("a.example.test", "site-a", site_header="site-a")
			guard.verify_request()
			del self.frappe.local.request_site
			with self.assertRaises(PermissionError):
				guard.verify_request()
			self.open_request("a.example.test", "site-a", site_header="site-b")
			with self.assertRaises(PermissionError):
				guard.verify_request()
			self.assert_refused("b.example.test", "site-a", site_header="site-a")

	def test_malformed_hosts_are_refused(self):
		for host in (
			"evil.example\\@a.example.test",
			"a.example.test#x",
			"a.example.test/x",
			"a..example.test",
		):
			with self.subTest(host=host):
				self.assert_refused(host, "site-a")

	def test_a_broken_config_blocks_ambiguous_aliases_only(self):
		(self.sites.path / "site-e").mkdir()
		(self.sites.path / "site-e" / "site_config.json").write_text("{not json", encoding="utf-8")
		self.assert_refused("a.example.test", "site-a")
		self.open_request("site-a", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")

	def test_requests_without_http_context_are_left_alone(self):
		self.frappe.local.site = "site-a"
		self.frappe.local.request = None
		self.hook()
		self.assertFalse(hasattr(self.frappe.local, "request_site"))


if __name__ == "__main__":
	unittest.main()
