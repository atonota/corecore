# SPDX-License-Identifier: MIT
"""CC-P419: a module takes payments through the `payment` locale provider kind.

Expected behaviour comes from task CC-P419:

- CC-P419-A: a module starts a payment. The provider of the site's region runs and a payment
  address comes back.
- CC-P419-B: the same request comes twice. Only one payment is opened.
- CC-P419-C: no provider serves the region. A clear error comes back. No other provider is chosen
  silently.

Card data never reaches the module: the module gets a hosted payment address, and card fields
are refused in the request and dropped from the provider's answer.

The tests call the product entry points in `platform_core.sdk.payments`. They read the site region,
the `locale_providers` hook and the "PLT Module Payment" records from Frappe. Frappe is a local
stand-in that holds one site config, the hooks of the installed apps and a small record table.
Two trial sites, one in TR and one in DE, each use their own sample payment provider. Each case
builds its own sites, so the cases share no state. The sample providers never call the network.
"""

import copy
import socket
import unittest
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import fake_providers, locale_providers, payments

FAKE = "platform_core.sdk.fake_providers"
# Fixed sample idempotency keys in the lowercase UUID 4 form.
KEY_ONE = str(uuid.UUID(int=1, version=4))
KEY_TWO = str(uuid.UUID(int=2, version=4))
RETURN_URL = "https://trial-cc-p419.example.invalid/orders/SAMPLE-1"

PAYMENT_HOOKS = [
	{"kind": "payment", "name": "sample_tr_payment", "regions": ["TR"], "provider": f"{FAKE}.FakePayment"},
	{"kind": "payment", "name": "sample_de_payment", "regions": ["DE"], "provider": f"{FAKE}.FakePayment"},
]


class DuplicateEntryError(Exception):
	pass


class RecordTable:
	"""The "PLT Module Payment" table of one site database."""

	def __init__(self):
		self.rows: dict[str, dict] = {}
		self.commits = 0

	def get_value(self, doctype, name, fieldname=None, as_dict=False, for_update=False):
		self._check(doctype)
		row = self.rows.get(name)
		return SimpleNamespace(**copy.deepcopy(row)) if row else None

	def set_value(self, doctype, name, values, update_modified=True):
		self._check(doctype)
		self.rows[name].update(copy.deepcopy(values))

	def commit(self):
		self.commits += 1

	@staticmethod
	def _check(doctype):
		if doctype != payments.DOCTYPE:
			raise AssertionError(f"Unexpected DocType {doctype}.")


class SiteFrappe:
	"""One trial site: its config, the `locale_providers` hooks and its own database."""

	DuplicateEntryError = DuplicateEntryError

	def __init__(self, region, hooks):
		self.conf = SimpleNamespace(get=lambda key, default=None: {"tenant_data_region": region}.get(key, default))
		self._hooks = list(hooks)
		self.db = RecordTable()
		self.flags = SimpleNamespace()
		# The same sample provider instance class keeps its payments per site.
		self.provider_payments: dict = {}

	def get_hooks(self, name, default=None, app_name=None):
		return list(self._hooks) if name == "locale_providers" else (default or [])

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)

	def get_doc(self, values):
		table = self.db

		class Doc:
			def db_insert(self):
				name = values["name"]
				if name in table.rows:
					raise DuplicateEntryError(name)
				table.rows[name] = {key: field_value for key, field_value in values.items() if key != "doctype"}
				return self

		return Doc()


def no_network(*args, **kwargs):
	raise AssertionError("A sample provider opened a network connection.")


class PaymentCase(unittest.TestCase):
	def setUp(self):
		fake_providers.FakePayment.ledger.clear()
		self.addCleanup(fake_providers.FakePayment.ledger.clear)

	def site(self, region, hooks=PAYMENT_HOOKS):
		return SiteFrappe(region, hooks)

	def call(self, site, function, *args, **kwargs):
		with (
			patch.dict("sys.modules", {"frappe": site}),
			patch.object(socket, "create_connection", no_network),
			patch.object(socket.socket, "connect", no_network),
		):
			return function(*args, **kwargs)

	def start(self, site, key=KEY_ONE, amount="120.50", currency="TRY", module="sample_shop", **extra):
		return self.call(
			site,
			payments.start_payment,
			module=module,
			idempotency_key=key,
			amount=amount,
			currency=currency,
			reference="SAMPLE-ORDER-1",
			return_url=RETURN_URL,
			**extra,
		)


class TestCCP419Payment(PaymentCase):
	def test_cc_p419_a_module_starts_a_payment_with_the_region_provider(self):
		tr_site = self.site("TR")
		de_site = self.site("de")

		tr_payment = self.start(tr_site)
		de_payment = self.start(de_site, currency="EUR")

		self.assertEqual(tr_payment["provider"], "sample_tr_payment")
		self.assertEqual(tr_payment["region"], "TR")
		self.assertEqual(de_payment["provider"], "sample_de_payment")
		self.assertEqual(de_payment["region"], "DE")
		for payment in (tr_payment, de_payment):
			self.assertTrue(payment["payment_url"].startswith("https://"))
			self.assertEqual(payment["status"], "pending")
			self.assertFalse(payment["replayed"])
			self.assertEqual(set(payment), set(payments.MODULE_FIELDS))
		self.assertEqual(Decimal(tr_payment["amount"]), Decimal("120.50"))
		self.assertEqual(tr_payment["currency"], "TRY")
		# Each site opened its payment with its own provider and keeps its own record.
		self.assertEqual(
			[(call[0], call[1]) for call in fake_providers.FakePayment.ledger_calls()],
			[("start_payment", "sample_tr_payment"), ("start_payment", "sample_de_payment")],
		)
		self.assertEqual(len(tr_site.db.rows), 1)
		self.assertEqual(len(de_site.db.rows), 1)
		[stored] = tr_site.db.rows.values()
		self.assertEqual(stored["provider"], "sample_tr_payment")
		self.assertEqual(stored["module"], "sample_shop")

		status = self.call(tr_site, payments.payment_status, module="sample_shop", payment=tr_payment["payment"])
		self.assertEqual(status["payment"], tr_payment["payment"])
		self.assertEqual(status["status"], "pending")

	def test_cc_p419_b_the_same_request_twice_opens_one_payment(self):
		site = self.site("TR")

		first = self.start(site)
		second = self.start(site)

		self.assertEqual(second["payment"], first["payment"])
		self.assertEqual(second["payment_url"], first["payment_url"])
		self.assertTrue(second["replayed"])
		self.assertEqual(len(site.db.rows), 1)
		self.assertEqual(len(fake_providers.FakePayment.ledger), 1)
		self.assertEqual(len(fake_providers.FakePayment.ledger_calls()), 1)

		# The first answer was lost: the record has no provider payment yet. The retry sends the
		# same key, and the provider opens no second payment.
		[name] = site.db.rows
		site.db.rows[name].update({"provider_payment_id": None, "payment_url": None})
		third = self.start(site)
		self.assertEqual(third["payment"], first["payment"])
		self.assertEqual(len(fake_providers.FakePayment.ledger), 1)

		# The same key with other content is refused. Another key opens another payment.
		with self.assertRaises(payments.IdempotencyKeyReusedError):
			self.start(site, amount="99.00")
		self.assertEqual(len(fake_providers.FakePayment.ledger), 1)
		self.start(site, key=KEY_TWO)
		self.assertEqual(len(site.db.rows), 2)
		self.assertEqual(len(fake_providers.FakePayment.ledger), 2)

	def test_cc_p419_c_region_without_provider_raises_a_clear_error(self):
		for region in ("CN", None):
			site = self.site(region)
			with self.subTest(region=region), self.assertRaises(locale_providers.ProviderNotFoundError) as caught:
				self.start(site)
			self.assertEqual(caught.exception.kind, "payment")
			self.assertIn("payment", str(caught.exception))
			self.assertEqual(site.db.rows, {})
		# A provider of another kind never stands in for the missing payment provider.
		hooks = [{"kind": "maps", "name": "sample_maps", "regions": [], "provider": f"{FAKE}.FakeMaps", "fallback": True}]
		with self.assertRaises(locale_providers.ProviderNotFoundError):
			self.start(self.site("CN", hooks))
		self.assertEqual(fake_providers.FakePayment.ledger, {})


class TestPaymentRules(PaymentCase):
	def test_card_data_never_reaches_the_module(self):
		site = self.site("TR")
		card_requests = [
			{"metadata": {"card_number": "4111111111111111"}},
			{"metadata": {"cvc": "123"}},
			{"metadata": {"note": "card 4111 1111 1111 1111"}},
		]
		for extra in card_requests:
			with self.subTest(extra=extra), self.assertRaises(payments.CardDataError):
				self.start(site, **extra)
		self.assertEqual(site.db.rows, {})

		with patch.object(fake_providers.FakePayment, "extra_answer", {"card_number": "4111111111111111", "cvc": "123"}):
			payment = self.start(site)
		self.assertNotIn("card_number", payment)
		self.assertNotIn("cvc", payment)
		[stored] = site.db.rows.values()
		self.assertNotIn("4111111111111111", repr(stored))

	def test_refund_is_bounded_and_once_per_key(self):
		site = self.site("TR")
		payment = self.start(site)
		fake_providers.FakePayment.ledger[payment["provider_reference"]]["status"] = "paid"

		refund = self.call(site, payments.refund_payment, module="sample_shop", payment=payment["payment"], amount="20.50", idempotency_key=KEY_TWO)
		again = self.call(site, payments.refund_payment, module="sample_shop", payment=payment["payment"], amount="20.50", idempotency_key=KEY_TWO)

		self.assertEqual(Decimal(refund["refunded_amount"]), Decimal("20.50"))
		self.assertEqual(again["refunded_amount"], refund["refunded_amount"])
		self.assertEqual(refund["status"], "partially_refunded")
		self.assertEqual([call[0] for call in fake_providers.FakePayment.ledger_calls()].count("refund"), 1)
		with self.assertRaises(payments.PaymentError):
			self.call(site, payments.refund_payment, module="sample_shop", payment=payment["payment"], amount="100.01", idempotency_key=KEY_ONE)
		full = self.call(site, payments.refund_payment, module="sample_shop", payment=payment["payment"], amount="100.00", idempotency_key=KEY_ONE)
		self.assertEqual(full["status"], "refunded")

	def test_a_module_reads_only_its_own_payments(self):
		site = self.site("TR")
		payment = self.start(site)

		with self.assertRaises(payments.PaymentNotFoundError):
			self.call(site, payments.payment_status, module="other_module", payment=payment["payment"])
		with self.assertRaises(payments.PaymentNotFoundError):
			self.call(site, payments.refund_payment, module="other_module", payment=payment["payment"], amount="1.00", idempotency_key=KEY_TWO)

	def test_a_changed_region_provider_is_not_used_for_an_open_payment(self):
		site = self.site("TR")
		payment = self.start(site)
		site.conf = SimpleNamespace(get=lambda key, default=None: {"tenant_data_region": "DE"}.get(key, default))

		with self.assertRaises(payments.PaymentProviderChangedError):
			self.call(site, payments.payment_status, module="sample_shop", payment=payment["payment"])

	def test_a_parallel_request_that_loses_the_insert_reuses_the_first_record(self):
		site = self.site("TR")
		first = self.start(site)
		store = payments.DatabasePaymentStore(site)
		original_get = store.get
		answers = iter([None])
		# The parallel request read before the first one wrote, so its own insert meets the row.
		store.get = lambda name, for_update=False: next(answers, None) or original_get(name, for_update=for_update)

		row, created = store.reserve(first["payment"], {"module": "sample_shop"})

		self.assertFalse(created)
		self.assertEqual(row["provider_payment_id"], first["provider_reference"])
		self.assertEqual(len(site.db.rows), 1)

	def test_invalid_requests_are_refused(self):
		site = self.site("TR")
		bad = [
			{"key": "not-a-uuid"},
			{"amount": "0"},
			{"amount": "-5"},
			{"amount": "1.234"},
			{"amount": "NaN"},
			{"currency": "try"},
			{"module": "Sample Shop"},
		]
		for extra in bad:
			with self.subTest(extra=extra), self.assertRaises((payments.PaymentError, payments.IdempotencyKeyMissingError)):
				self.start(site, **extra)
		with self.assertRaises(payments.PaymentError):
			self.call(
				site,
				payments.start_payment,
				module="sample_shop",
				idempotency_key=KEY_ONE,
				amount="1.00",
				currency="TRY",
				reference="SAMPLE",
				return_url="http://plain.example.invalid/back",
			)
		self.assertEqual(site.db.rows, {})


if __name__ == "__main__":
	unittest.main()
