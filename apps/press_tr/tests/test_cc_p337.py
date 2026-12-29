# SPDX-License-Identifier: AGPL-3.0
"""CC-P337: an invoice in another currency keeps the ECB reference rate of its day.

The product owner decided on 26 December 2026 that invoices in other currencies use the ECB
reference rate. The tests start where the product is called:

- the ``bench update-ecb-rates`` command and the ``refresh_rates`` HTTP endpoint fetch the rates,
- Frappe calls every ``validate`` hook of "Invoice" in hooks.py when an invoice is saved.

No test reaches the network. ``requests`` serves the sample ECB files in
``fixtures/exchange_rates``. ``frappe`` and ``click`` are in-memory stand-ins.
"""

import importlib
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace

from rate_stubs import FakeFrappe, Rejected, load
from test_exchange_rates import ECB, TCMB, FakeRequests

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "exchange_rates"
WEDNESDAY, THURSDAY = date(2026, 12, 23), date(2026, 12, 24)
ECB_DOCTYPE = "PTR ECB Rate"
DRAFT = SimpleNamespace(get=lambda field: "Draft" if field == "status" else None)


def ecb_file(day):
	return (FIXTURES / f"ecb-full-{day.isoformat()}.xml").read_bytes()


class EcbInvoiceCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.today = WEDNESDAY
		self.requests = FakeRequests()
		self.echoes, self.errors, self.events = [], [], []
		click = ModuleType("click")
		click.command = lambda name, **_kw: lambda function: SimpleNamespace(name=name, callback=function)
		click.option = lambda *_args, **_kw: lambda function: function
		click.echo = self.echoes.append
		commands_module = ModuleType("frappe.commands")
		commands_module.get_site = lambda context: context.sites[0]
		commands_module.pass_context = lambda function: function
		self.rates, self.ecb, self.commands, self.hooks = load(
			self,
			self.fake,
			"press_tr.exchange_rates",
			"press_tr.ecb_rates",
			"press_tr.commands",
			"press_tr.hooks",
			extra_modules={"requests": self.requests, "click": click, "frappe.commands": commands_module},
		)
		frappe = sys.modules["frappe"]
		frappe.log_error = lambda title=None, message=None, **_kw: self.errors.append(title)
		frappe.sendmail = lambda **_kw: None
		frappe.init = lambda site: self.events.append(("init", site))
		frappe.connect = lambda: self.events.append(("connect",))
		frappe.destroy = lambda: self.events.append(("destroy",))
		frappe.db.commit = lambda: self.events.append(("commit",))
		# The TCMB rule of lira invoices still has its own record.
		self.fake.records["PTR Exchange Rate"] = {
			"TCMB-2026-12-23": {"source": "TCMB", "rate_date": WEDNESDAY, "rate": "42.3000"},
		}

	def serve_ecb(self, day):
		self.requests.answers = {ECB: ecb_file(day)}

	def run_command(self):
		self.commands.commands[0].callback(SimpleNamespace(sites=["cc-p337.localhost"]))

	def save(self, doc):
		"""Run the Invoice ``validate`` hooks of hooks.py in order, as Frappe does on save."""
		paths = self.hooks.doc_events["Invoice"]["validate"]
		for path in paths if isinstance(paths, list) else [paths]:
			module, function = path.rsplit(".", 1)
			getattr(importlib.import_module(module), function)(doc, "validate")
		return doc

	def invoice(self, before=DRAFT, **values):
		doc = self.fake.get_doc(
			{
				"doctype": "Invoice",
				"name": "INV-1",
				"team": "team-a",
				"status": "Unpaid",
				"total": "100.00",
				**values,
			}
		)
		doc.get_doc_before_save = lambda: before
		return doc

	def keep(self, doc):
		"""Store an issued invoice so that a later refund can read it."""
		fields = ("team", "currency", "ecb_rate", "ecb_rate_date", "ecb_rate_source", "status")
		self.fake.records.setdefault("Invoice", {})[doc.name] = {field: doc.get(field) for field in fields}
		return SimpleNamespace(get={field: doc.get(field) for field in (*fields, "ecb_first_invoice")}.get)


class SwedishKronaInvoiceTest(EcbInvoiceCase):
	"""CC-P337-A: a Swedish krona invoice shows that day's ECB rate and its source."""

	def test_krona_invoice_gets_the_ecb_rate_and_source_of_its_day(self):
		self.serve_ecb(WEDNESDAY)
		self.run_command()
		doc = self.save(self.invoice(currency="SEK"))
		self.assertEqual(
			(doc.ecb_rate, doc.ecb_rate_date, doc.ecb_rate_source), ("11.2345", WEDNESDAY, "ECB")
		)
		# A krona total is not dollars, so no lira rate is written on it.
		self.assertIsNone(doc.get("try_exchange_rate"))
		self.assertEqual(["init", "connect", "commit", "destroy"], [event[0] for event in self.events])
		self.assertEqual(self.echoes, ["ECB 2026-12-23: AUD, CAD, CHF, GBP, JPY, NOK, SEK, TRY, USD"])

	def test_every_currency_of_the_ecb_file_is_recorded(self):
		self.serve_ecb(WEDNESDAY)
		update_summary = self.ecb.refresh_rates()
		stored = self.fake.records[ECB_DOCTYPE]
		for currency, rate in {
			"GBP": "0.83125",
			"CHF": "0.9387",
			"SEK": "11.2345",
			"NOK": "11.7840",
			"CAD": "1.4875",
			"AUD": "1.6612",
			"USD": "1.0412",
		}.items():
			with self.subTest(currency=currency):
				row = stored[f"ECB-{currency}-2026-12-23"]
				self.assertEqual(
					(row["currency"], row["rate_date"], row["rate"]), (currency, WEDNESDAY, rate)
				)
		self.assertEqual(update_summary["rate_date"], "2026-12-23")
		# Only the fixed ECB address is called. TCMB is not asked for these rates.
		self.assertEqual([url for url, _kwargs in self.requests.calls], [ECB])

	def test_endpoint_is_for_system_managers_only(self):
		self.fake.roles = ["Press User"]
		self.serve_ecb(WEDNESDAY)
		with self.assertRaises(PermissionError):
			self.ecb.refresh_rates()
		self.assertNotIn(ECB_DOCTYPE, self.fake.records)
		self.assertEqual(self.requests.calls, [])

	def test_failed_download_keeps_the_old_rates_and_says_so(self):
		self.serve_ecb(WEDNESDAY)
		self.ecb.refresh_rates()
		self.fake.today = THURSDAY
		self.requests.answers = {}
		with self.assertRaises(Rejected) as raised:
			self.ecb.refresh_rates()
		self.assertIn("old rates stay in use", str(raised.exception))
		self.assertEqual(self.errors, ["ECB rates could not be updated"])
		self.assertEqual(len(self.fake.records[ECB_DOCTYPE]), 9)

	def test_euro_invoice_has_rate_one(self):
		doc = self.save(self.invoice(currency="EUR"))
		self.assertEqual((doc.ecb_rate, doc.ecb_rate_source), ("1", "ECB"))
		# Press submits the same object. The database returned the rate as the float 1.0.
		stored = {**{field: doc.get(field) for field in vars(doc)}, "ecb_rate": 1.0}
		doc.get_doc_before_save = lambda: SimpleNamespace(get=stored.get)
		self.save(doc)
		self.assertEqual(doc.ecb_rate, "1")

	def test_draft_invoice_has_no_ecb_rate_and_a_typed_rate_is_dropped(self):
		self.serve_ecb(WEDNESDAY)
		self.ecb.refresh_rates()
		doc = self.save(self.invoice(before=None, status="Draft", currency="SEK", ecb_rate="9.0"))
		self.assertIsNone(doc.get("ecb_rate"))

	def test_lira_invoice_needs_no_rate(self):
		self.serve_ecb(WEDNESDAY)
		self.ecb.refresh_rates()
		doc = self.save(self.invoice(currency="TRY"))
		self.assertIsNone(doc.get("ecb_rate"))
		# The total is already in lira. The dollar rate must not multiply it.
		self.assertEqual((doc.get("try_exchange_rate"), doc.get("try_total")), (None, None))

	def test_dollar_invoice_keeps_the_lira_rate_and_also_gets_the_ecb_rate(self):
		self.serve_ecb(WEDNESDAY)
		self.ecb.refresh_rates()
		doc = self.save(self.invoice(currency="USD"))
		self.assertEqual((doc.try_exchange_rate, doc.try_total), ("42.3000", "4230.00"))
		self.assertEqual((doc.ecb_rate, doc.ecb_rate_source), ("1.0412", "ECB"))


class NextDayRateChangeTest(EcbInvoiceCase):
	"""CC-P337-B: the next day the rate changes. The old invoice and its refund keep the first rate."""

	def issue_on_wednesday(self):
		self.serve_ecb(WEDNESDAY)
		self.run_command()
		first = self.save(self.invoice(currency="SEK"))
		before = self.keep(first)
		self.fake.today = THURSDAY
		self.serve_ecb(THURSDAY)
		self.run_command()
		return first, before

	def test_old_invoice_keeps_the_first_rate_after_the_rate_changes(self):
		_first, before = self.issue_on_wednesday()
		self.assertEqual(self.fake.records[ECB_DOCTYPE]["ECB-SEK-2026-12-24"]["rate"], "11.5000")
		saved = self.save(
			self.invoice(before=before, **{**self.fake.records["Invoice"]["INV-1"], "status": "Paid"})
		)
		self.assertEqual(
			(saved.ecb_rate, saved.ecb_rate_date, saved.ecb_rate_source), ("11.2345", WEDNESDAY, "ECB")
		)

	def test_refund_and_subscription_change_use_the_rate_of_the_first_invoice(self):
		self.issue_on_wednesday()
		refund = self.save(
			self.invoice(name="INV-2", currency="SEK", total="-40.00", ecb_first_invoice="INV-1")
		)
		self.assertEqual(
			(refund.ecb_rate, refund.ecb_rate_date, refund.ecb_rate_source), ("11.2345", WEDNESDAY, "ECB")
		)
		change = self.save(self.invoice(name="INV-3", currency="SEK", ecb_first_invoice="INV-1"))
		self.assertEqual(change.ecb_rate, "11.2345")
		# A new invoice without a first invoice gets Thursday's rate.
		new = self.save(self.invoice(name="INV-4", currency="SEK"))
		self.assertEqual((new.ecb_rate, new.ecb_rate_date), ("11.5000", THURSDAY))

	def test_issued_rate_cannot_be_changed(self):
		_first, before = self.issue_on_wednesday()
		values = {**self.fake.records["Invoice"]["INV-1"], "ecb_rate": "11.5000"}
		with self.assertRaises(Rejected) as raised:
			self.save(self.invoice(before=before, **values))
		self.assertIn("cannot change the reference rate", str(raised.exception))
		values = {**self.fake.records["Invoice"]["INV-1"], "ecb_first_invoice": "INV-9"}
		with self.assertRaises(Rejected):
			self.save(self.invoice(before=before, **values))

	def test_refund_in_another_currency_is_refused(self):
		self.issue_on_wednesday()
		with self.assertRaises(Rejected) as raised:
			self.save(self.invoice(name="INV-2", currency="NOK", ecb_first_invoice="INV-1"))
		self.assertIn("another currency", str(raised.exception))

	def test_refund_cannot_use_the_invoice_of_another_team(self):
		self.issue_on_wednesday()
		with self.assertRaises(Rejected) as raised:
			self.save(self.invoice(name="INV-2", team="team-b", currency="SEK", ecb_first_invoice="INV-1"))
		self.assertIn("has no reference rate", str(raised.exception))

	def test_rate_older_than_a_week_is_refused(self):
		self.serve_ecb(WEDNESDAY)
		self.ecb.refresh_rates()
		self.fake.today = date(2026, 12, 31)
		with self.assertRaises(Rejected) as raised:
			self.save(self.invoice(currency="SEK"))
		self.assertIn("older than 7 days", str(raised.exception))


class RubleInvoiceTest(EcbInvoiceCase):
	"""CC-P337-C: a ruble invoice is not issued and the reason is written clearly."""

	def test_ruble_invoice_is_refused_with_a_clear_reason(self):
		self.serve_ecb(WEDNESDAY)
		self.run_command()
		doc = self.invoice(currency="RUB")
		with self.assertRaises(Rejected) as raised:
			self.save(doc)
		message = str(raised.exception)
		self.assertIn("Bank of Russia (CBR)", message)
		self.assertIn("The invoice was not issued", message)
		self.assertIsNone(doc.get("ecb_rate"))

	def test_currency_without_a_recorded_rate_is_refused(self):
		with self.assertRaises(Rejected) as raised:
			self.save(self.invoice(currency="SEK"))
		self.assertIn("No ECB rate for SEK is recorded on or before 2026-12-23", str(raised.exception))


class WiringTest(EcbInvoiceCase):
	def test_hooks_add_no_scheduled_job(self):
		self.assertEqual(self.hooks.scheduler_events, {"daily": ["press_tr.exchange_rates.update_rate"]})

	def test_ecb_records_are_closed_to_ai_writes(self):
		self.assertIn(ECB_DOCTYPE, self.hooks.ai_write_closed_doctypes)

	def test_ecb_rate_parser_reads_every_currency(self):
		day, rates = self.ecb.parse_rates(ecb_file(THURSDAY))
		self.assertEqual(day, THURSDAY)
		self.assertEqual(rates["SEK"], Decimal("11.5000"))
		self.assertNotIn("RUB", rates)
		self.assertNotIn(TCMB, [url for url, _kwargs in self.requests.calls])


if __name__ == "__main__":
	unittest.main()
