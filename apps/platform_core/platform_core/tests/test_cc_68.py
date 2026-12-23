# SPDX-License-Identifier: MIT
"""CC-68: a domain opens only the site that registered it.

The hook runs where Frappe calls it: the `before_request` list of hooks.py. Each test
builds its own temporary sites folder (the temporary site provider). No live site is created.
The tests replace `frappe` with a small stand-in, so they run with plain `unittest` too.
"""

import ast
import importlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.exceptions import NotFound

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
		# Frappe's own fallback: with serve_default_site, an unknown host gets the default site.
		self._write(
			self.path / "common_site_config.json", {"serve_default_site": True, "default_site": "site-a"}
		)
		(self.path / "assets").mkdir()

	def add(self, site: str, **config) -> None:
		(self.path / site).mkdir()
		self._write(self.path / site / "site_config.json", {"db_name": f"_{site}", **config})

	def close(self) -> None:
		self._folder.cleanup()

	@staticmethod
	def _write(path: Path, data: dict) -> None:
		path.write_text(json.dumps(data), encoding="utf-8")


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
		self.hook = self.load_first_hook()

	def load_first_hook(self):
		"""Import the hook exactly as Frappe does: the dotted path from hooks.py."""
		hooks = before_request_hooks()
		self.assertEqual(hooks.count(PIN_HOOK), 1)
		# Only the G-40 refusal and the Server-Timing clock may run before the site is fixed.
		self.assertEqual(hooks[: hooks.index(PIN_HOOK)], EARLIER_HOOKS)
		module_name, _, function_name = PIN_HOOK.rpartition(".")
		spec = importlib.util.find_spec(module_name)
		self.assertIsNotNone(spec, f"{module_name} does not exist")
		module = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			spec.loader.exec_module(module)
		return getattr(module, function_name)

	def open_request(self, host: str, site: str):
		"""Frappe has picked `site` for this Host header. The hook now runs."""
		self.frappe.local.site = site
		self.frappe.local.request = SimpleNamespace(host=host, headers={"Host": host})
		self.hook()

	def test_cc_68_a_registered_domain_opens_only_site_a(self):
		self.open_request("a.example.test", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")

		# The same domain with a port and capitals still names site A.
		self.open_request("A.Example.Test:443", "site-a")
		self.assertEqual(self.frappe.local.request_site, "site-a")

		# A forged site header put site B behind A's domain. Site B's context must not open.
		del self.frappe.local.request_site
		with self.assertRaises(NotFound):
			self.open_request("a.example.test", "site-b")
		self.assertFalse(hasattr(self.frappe.local, "request_site"))

	def test_cc_68_b_unregistered_domain_never_falls_back_to_first_site(self):
		# Frappe fell back to the default (first) site because no site has this name.
		with self.assertRaises(NotFound):
			self.open_request("kayitsiz.example.test", "site-a")
		self.assertFalse(hasattr(self.frappe.local, "request_site"))

		with self.assertRaises(NotFound):
			self.open_request("192.0.2.10", "site-a")
		self.assertFalse(hasattr(self.frappe.local, "request_site"))

	def test_a_domain_claimed_by_two_sites_opens_neither(self):
		self.sites.add("site-c", domains=["a.example.test"])
		with self.assertRaises(NotFound):
			self.open_request("a.example.test", "site-a")

	def test_site_name_and_host_name_are_registered_names(self):
		self.sites.add("site-d.example.test", host_name="https://panel.d.example.test")
		self.open_request("site-d.example.test", "site-d.example.test")
		self.assertEqual(self.frappe.local.request_site, "site-d.example.test")
		self.open_request("panel.d.example.test", "site-d.example.test")
		self.assertEqual(self.frappe.local.request_site, "site-d.example.test")

	def test_a_new_domain_counts_from_the_next_request(self):
		with self.assertRaises(NotFound):
			self.open_request("yeni.example.test", "site-b")
		self.sites._write(
			self.sites.path / "site-b" / "site_config.json",
			{"db_name": "_site-b", "domains": ["b.example.test", "yeni.example.test"]},
		)
		self.open_request("yeni.example.test", "site-b")
		self.assertEqual(self.frappe.local.request_site, "site-b")

	def test_requests_without_http_context_are_left_alone(self):
		self.frappe.local.site = "site-a"
		self.frappe.local.request = None
		self.hook()
		self.assertFalse(hasattr(self.frappe.local, "request_site"))


if __name__ == "__main__":
	unittest.main()
