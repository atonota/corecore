# SPDX-License-Identifier: MIT
"""CC-P274: a country-specific service is chosen by the data region of the company's site.

Expected behaviour comes from task CC-P274:

- CC-P274-A: a site in the CN region asks for a messaging provider. The sample provider
  registered for CN is chosen.
- CC-P274-B: a site in the TR region asks for the same kind. The sample provider registered for
  TR is chosen.
- CC-P274-C: no provider matches and no fallback is defined. A clear error is raised. The
  registry never moves to another provider silently.

The tests call the product entry point `platform_core.sdk.locale_providers.provider_for`. It reads
the site region and the `locale_providers` hook from Frappe. Frappe is a local stand-in that holds
one site config and the hooks of the installed apps. Each case builds its own stand-in, so the
cases share no state. The sample providers never call the network.
"""

import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import fake_providers, locale_providers

FAKE = "platform_core.sdk.fake_providers"


def entry(kind, name, regions, provider, fallback=False):
	row = {"kind": kind, "name": name, "regions": regions, "provider": f"{FAKE}.{provider}"}
	if fallback:
		row["fallback"] = True
	return row


class SiteFrappe:
	"""One site: its own config and the `locale_providers` hooks of its installed apps."""

	def __init__(self, region, hooks):
		self.conf = SimpleNamespace(get=lambda key, default=None: {"tenant_data_region": region}.get(key, default))
		self._hooks = list(hooks)

	def get_hooks(self, name, default=None, app_name=None):
		return list(self._hooks) if name == "locale_providers" else (default or [])

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)


def no_network(*args, **kwargs):
	raise AssertionError("A sample provider opened a network connection.")


MESSAGING_HOOKS = [
	entry("messaging", "sample_cn_messaging", ["CN"], "FakeMessaging"),
	entry("messaging", "sample_tr_messaging", ["TR"], "FakeMessaging"),
]


class TestCCP274ProviderByRegion(unittest.TestCase):
	def provider(self, region, hooks, kind="messaging"):
		with (
			patch.dict("sys.modules", {"frappe": SiteFrappe(region, hooks)}),
			patch.object(socket, "create_connection", no_network),
			patch.object(socket.socket, "connect", no_network),
		):
			return locale_providers.provider_for(kind)

	def test_cc_p274_a_cn_site_gets_the_cn_messaging_provider(self):
		provider = self.provider("CN", MESSAGING_HOOKS)

		self.assertIsInstance(provider, fake_providers.FakeMessaging)
		self.assertEqual(provider.name, "sample_cn_messaging")
		self.assertEqual(provider.region, "CN")
		with patch.object(socket, "create_connection", no_network):
			receipt = provider.send("+86 000 0000 0000", "Sample message")
		self.assertEqual(receipt["provider"], "sample_cn_messaging")
		self.assertEqual(provider.sent, [("+86 000 0000 0000", "Sample message")])

	def test_cc_p274_b_tr_site_gets_the_tr_messaging_provider(self):
		provider = self.provider("tr", MESSAGING_HOOKS)

		self.assertIsInstance(provider, fake_providers.FakeMessaging)
		self.assertEqual(provider.name, "sample_tr_messaging")
		self.assertEqual(provider.region, "TR")

	def test_cc_p274_c_no_match_and_no_fallback_raises_a_clear_error(self):
		hooks = [entry("messaging", "sample_tr_messaging", ["TR"], "FakeMessaging")]
		for region in ("CN", None):
			with self.subTest(region=region), self.assertRaises(locale_providers.ProviderNotFoundError) as caught:
				self.provider(region, hooks)
			self.assertEqual(caught.exception.kind, "messaging")
			self.assertIn("messaging", str(caught.exception))
		# A provider of another kind never stands in for the missing one.
		hooks.append(entry("maps", "sample_maps", ["CN"], "FakeMaps", fallback=True))
		with self.assertRaises(locale_providers.ProviderNotFoundError):
			self.provider("CN", hooks)

	def test_fallback_is_chosen_only_when_no_region_matches(self):
		hooks = [*MESSAGING_HOOKS, entry("messaging", "sample_any_messaging", [], "FakeMessaging", fallback=True)]

		self.assertEqual(self.provider("DE", hooks).name, "sample_any_messaging")
		self.assertIsNone(self.provider("DE", hooks).region)
		self.assertEqual(self.provider("CN", hooks).name, "sample_cn_messaging")
		self.assertEqual(self.provider(None, hooks).name, "sample_any_messaging")

	def test_every_kind_has_a_sample_provider_that_stays_offline(self):
		calls = {
			"e_signature": ("FakeESignature", lambda p: p.sign(b"sample", "Sample Signer")),
			"shipping": ("FakeShipping", lambda p: p.create_shipment("SAMPLE-1", "Sample Street 1")),
			"accounting": ("FakeAccounting", lambda p: p.post_entry({"amount": "10.00", "currency": "TRY"})),
			"messaging": ("FakeMessaging", lambda p: p.send("+90 000 000 00 00", "Sample")),
			"national_identity": ("FakeNationalIdentity", lambda p: p.verify("00000000000", "Sample Person")),
			"maps": ("FakeMaps", lambda p: p.geocode("Sample Street 1")),
		}
		# The payment kind keeps a payment ledger and answers no receipt. test_cc_p419 covers it.
		# The tax kind answers a tax result. test_cc_p421 covers it.
		# The e-invoice kind answers a tracking number. test_cc_p420 covers it.
		self.assertEqual(set(calls) | {"payment", "tax", "e_invoice"}, locale_providers.KINDS)
		for kind, (provider_class, call) in calls.items():
			with self.subTest(kind=kind):
				provider = self.provider("TR", [entry(kind, f"sample_{kind}", ["TR"], provider_class)], kind)
				self.assertIsInstance(provider, locale_providers.BASES[kind])
				with patch.object(socket, "create_connection", no_network), patch.object(socket.socket, "connect", no_network):
					receipt = call(provider)
				self.assertEqual(receipt["provider"], f"sample_{kind}")
				self.assertEqual(receipt["status"], "accepted")
				self.assertEqual(len(provider.calls), 1)


class TestProviderRegistry(unittest.TestCase):
	def registry(self, *rows):
		registry = locale_providers.ProviderRegistry(SiteFrappe("TR", []).get_attr)
		for row in rows:
			registry.register(locale_providers.ProviderEntry.from_hook(row))
		return registry

	def test_registry_keeps_kind_name_and_regions(self):
		registry = self.registry(entry("maps", "sample_maps", ["tr", "AZ"], "FakeMaps"))

		[only] = registry.catalog()
		self.assertEqual((only.kind, only.name, only.regions, only.fallback), ("maps", "sample_maps", frozenset({"TR", "AZ"}), False))

	def test_invalid_entries_are_refused(self):
		bad = [
			entry("payments", "sample", ["TR"], "FakeMaps"),
			entry("maps", "Sample Maps", ["TR"], "FakeMaps"),
			entry("maps", "sample", ["TÜ"], "FakeMaps"),
			entry("maps", "sample", "TR", "FakeMaps"),
			entry("maps", "sample", [], "FakeMaps"),
			{"kind": "maps", "name": "sample", "regions": ["TR"], "provider": "not a path"},
			"maps",
		]
		for row in bad:
			with self.subTest(row=row), self.assertRaises(ValueError):
				locale_providers.ProviderEntry.from_hook(row)

	def test_conflicting_entries_are_refused(self):
		duplicate_region = [entry("maps", "one", ["TR"], "FakeMaps"), entry("maps", "two", ["TR"], "FakeMaps")]
		duplicate_name = [entry("maps", "one", ["TR"], "FakeMaps"), entry("maps", "one", ["CN"], "FakeMaps")]
		two_fallbacks = [entry("maps", "one", [], "FakeMaps", True), entry("maps", "two", [], "FakeMaps", True)]
		for rows in (duplicate_region, duplicate_name, two_fallbacks):
			with self.subTest(rows=rows), self.assertRaises(ValueError):
				self.registry(*rows)

	def test_provider_class_must_implement_the_kind(self):
		registry = self.registry(entry("maps", "wrong_kind", ["TR"], "FakeMessaging"))

		with self.assertRaises(TypeError):
			registry.provider("maps", "TR")


if __name__ == "__main__":
	unittest.main()
