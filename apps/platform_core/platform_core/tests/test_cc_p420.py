# SPDX-License-Identifier: MIT
"""CC-P420: modules send e-invoices through the `e_invoice` locale provider kind.

Expected behaviour comes from task CC-P420:

- CC-P420-A: a module sends an invoice. The provider answers a tracking number and the status is read.
- CC-P420-B: the same invoice is sent again. No second document is made.
- CC-P420-C: the provider does not support cancelling. The module learns this before the action.

The tests call the product entry point `platform_core.sdk.locale_providers.provider_for`. It reads
the site region and the `locale_providers` hook from Frappe. Frappe is a local stand-in for the
trial site "cc-p420", whose app registers the sample e-invoice provider. Nothing reaches a network.
"""

import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import fake_providers, locale_providers

FAKE = "platform_core.sdk.fake_providers"
HOOKS = [{"kind": "e_invoice", "name": "sample_e_invoice", "regions": ["TR"], "provider": f"{FAKE}.FakeEInvoice"}]
INVOICE = {"number": "SAMPLE-2026-0001", "currency": "TRY", "grand_total": "120.00", "buyer": "Sample Buyer Ltd"}


class TrialSite:
	"""The trial site cc-p420: its config and the hooks of its installed apps."""

	def __init__(self, hooks):
		self.conf = SimpleNamespace(get=lambda key, default=None: {"tenant_data_region": "TR"}.get(key, default))
		self._hooks = list(hooks)

	def get_hooks(self, name, default=None, app_name=None):
		return list(self._hooks) if name == "locale_providers" else (default or [])

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)


def no_network(*args, **kwargs):
	raise AssertionError("The sample e-invoice provider opened a network connection.")


class TestCCP420EInvoiceProvider(unittest.TestCase):
	def setUp(self):
		fake_providers.FakeEInvoice.documents.clear()
		for target, name in ((socket, "create_connection"), (socket.socket, "connect")):
			guard = patch.object(target, name, no_network)
			guard.start()
			self.addCleanup(guard.stop)

	def provider(self, hooks=HOOKS):
		with patch.dict("sys.modules", {"frappe": TrialSite(hooks)}):
			return locale_providers.provider_for("e_invoice")

	def test_cc_p420_a_module_sends_invoice_and_reads_status(self):
		provider = self.provider()
		self.assertIsInstance(provider, locale_providers.EInvoiceProvider)

		sent = provider.send_invoice(invoice_key="acme_sales/SAMPLE-2026-0001", document=INVOICE)

		self.assertTrue(sent["tracking_id"])
		self.assertFalse(sent["replayed"])
		status = self.provider().invoice_status(sent["tracking_id"])
		self.assertEqual(status, {"tracking_id": sent["tracking_id"], "status": "sent"})
		document = self.provider().download_invoice(sent["tracking_id"])
		self.assertEqual(document["content_type"], "application/xml")
		self.assertIn(b"SAMPLE-2026-0001", document["content"])

	def test_cc_p420_b_same_invoice_sent_again_makes_no_second_document(self):
		first = self.provider().send_invoice(invoice_key="acme_sales/SAMPLE-2026-0001", document=INVOICE)
		again = self.provider().send_invoice(invoice_key="acme_sales/SAMPLE-2026-0001", document=INVOICE)

		self.assertEqual(again["tracking_id"], first["tracking_id"])
		self.assertTrue(again["replayed"])
		self.assertEqual(len(fake_providers.FakeEInvoice.documents), 1)

	def test_cc_p420_c_module_learns_cancel_is_unsupported_before_acting(self):
		provider = self.provider()

		self.assertFalse(provider.supports("cancel"))
		self.assertFalse(provider.supports("return"))
		sent = provider.send_invoice(invoice_key="acme_sales/SAMPLE-2026-0002", document=INVOICE)
		with self.assertRaises(locale_providers.UnsupportedActionError) as caught:
			provider.cancel_invoice(sent["tracking_id"], reason="Sample reason")
		self.assertEqual(caught.exception.action, "cancel")
		self.assertEqual(self.provider().invoice_status(sent["tracking_id"])["status"], "sent")

	def test_provider_with_cancel_declares_and_runs_it(self):
		hooks = [{**HOOKS[0], "provider": f"{FAKE}.FakeCancellingEInvoice"}]
		provider = self.provider(hooks)
		sent = provider.send_invoice(invoice_key="acme_sales/SAMPLE-2026-0003", document=INVOICE)

		self.assertTrue(provider.supports("cancel"))
		self.assertEqual(provider.cancel_invoice(sent["tracking_id"], reason="Sample reason")["status"], "cancelled")

	def test_unknown_action_and_bad_key_are_refused(self):
		provider = self.provider()
		with self.assertRaises(ValueError):
			provider.supports("delete")
		with self.assertRaises(ValueError):
			provider.send_invoice(invoice_key=" ", document=INVOICE)

	def test_site_without_e_invoice_provider_gets_a_clear_error(self):
		with self.assertRaises(locale_providers.ProviderNotFoundError):
			self.provider(hooks=[])


if __name__ == "__main__":
	unittest.main()
