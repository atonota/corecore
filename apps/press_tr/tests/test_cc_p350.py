# SPDX-License-Identifier: AGPL-3.0
"""CC-P350: subscription revenue is spread evenly over its service months.

The product owner decided on 26 December 2026 that subscription revenue is spread evenly over the
service period (IFRS 15). The rate is the ECB rate frozen on the invoice (CC-P337) and never
changes. The tests start where the product is called:

- the ``bench export-revenue-schedule`` command and the ``export_revenue_schedule`` HTTP endpoint
  build and export the table,
- Frappe calls the Invoice ``validate`` hooks of hooks.py when an invoice is issued, so the ECB rate
  on the invoice comes from the real CC-P337 code.

No test reaches the network. ``requests`` serves a sample ECB file. ``frappe`` and ``click`` are
in-memory stand-ins. No general ledger entry is written.
"""

import csv
import importlib
import io
import sys
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace

from rate_stubs import FakeFrappe, load
from test_exchange_rates import ECB, FakeRequests

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "exchange_rates"
WEDNESDAY = date(2026, 12, 23)
LINE_DOCTYPE = "PTR Revenue Line"
DRAFT = SimpleNamespace(get=lambda field: "Draft" if field == "status" else None)
# ECB file of 23 December 2026: SEK 11.2345 and TRY 44.1020 for one euro.
SEK_RATE, TRY_PER_EUR = Decimal("11.2345"), Decimal("44.1020")


class RevenueScheduleCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.today = WEDNESDAY
		self.requests = FakeRequests()
		self.requests.answers = {ECB: (FIXTURES / "ecb-full-2026-12-23.xml").read_bytes()}
		self.echoes, self.events = [], []
		click = ModuleType("click")
		click.command = lambda name, **_kw: lambda function: SimpleNamespace(name=name, callback=function)
		click.option = lambda *_args, **_kw: lambda function: function
		click.echo = self.echoes.append
		commands_module = ModuleType("frappe.commands")
		commands_module.get_site = lambda context: context.sites[0]
		commands_module.pass_context = lambda function: function
		self.ecb, self.revenue, self.commands, self.hooks = load(
			self,
			self.fake,
			"press_tr.ecb_rates",
			"press_tr.revenue_schedule",
			"press_tr.commands",
			"press_tr.hooks",
			extra_modules={"requests": self.requests, "click": click, "frappe.commands": commands_module},
		)
		frappe = sys.modules["frappe"]
		frappe.init = lambda site: self.events.append(("init", site))
		frappe.connect = lambda: self.events.append(("connect",))
		frappe.destroy = lambda: self.events.append(("destroy",))
		frappe.db.commit = lambda: self.events.append(("commit",))
		frappe.db.set_value = self.set_value
		frappe.log_error = lambda **_kw: None
		self.fake.records["PTR Exchange Rate"] = {
			"TCMB-2026-12-23": {"source": "TCMB", "rate_date": WEDNESDAY, "rate": "42.3000"},
		}
		self.ecb.refresh_rates()

	def set_value(self, doctype, name, values):
		self.fake.records[doctype][name].update(values)

	def issue(self, name, before=DRAFT, **values):
		"""Issue an invoice through the Invoice ``validate`` hooks and store it like Frappe does."""
		doc = self.fake.get_doc({"doctype": "Invoice", "name": name, "team": "team-a", **values})
		doc.get_doc_before_save = lambda: before
		paths = self.hooks.doc_events["Invoice"]["validate"]
		for path in paths if isinstance(paths, list) else [paths]:
			module, function = path.rsplit(".", 1)
			getattr(importlib.import_module(module), function)(doc, "validate")
		row = {key: field_value for key, field_value in vars(doc).items() if not key.startswith("_")}
		row.pop("get_doc_before_save", None)
		self.fake.records.setdefault("Invoice", {})[name] = row
		return doc

	def issue_annual_sek_invoice(self):
		return self.issue(
			"INV-1",
			status="Paid",
			currency="SEK",
			total="1200.00",
			period_start=date(2027, 1, 1),
			period_end=date(2027, 12, 31),
		)

	def run_command(self):
		command = next(entry for entry in self.commands.commands if entry.name == "export-revenue-schedule")
		command.callback(SimpleNamespace(sites=["cc-p350.localhost"]))
		return list(csv.DictReader(io.StringIO("\n".join(self.echoes))))


class TwelveMonthSubscriptionTest(RevenueScheduleCase):
	"""CC-P350-A: a paid 12-month subscription gives 12 equal monthly revenue lines."""

	def test_endpoint_exports_twelve_equal_monthly_lines_with_rate_and_lira_amount(self):
		self.issue_annual_sek_invoice()
		export = self.revenue.export_revenue_schedule()
		lines = export["lines"]
		self.assertEqual(len(lines), 12)
		self.assertEqual({line["amount"] for line in lines}, {"100.00"})
		self.assertEqual(
			[line["month_start"] for line in lines], [date(2027, m, 1).isoformat() for m in range(1, 13)]
		)
		self.assertEqual(lines[-1]["month_end"], "2027-12-31")
		lira = (Decimal("100.00") * TRY_PER_EUR / SEK_RATE).quantize(Decimal("0.01"))
		for line in lines:
			with self.subTest(line=line["line_no"]):
				self.assertEqual(line["currency"], "SEK")
				self.assertEqual((line["ecb_rate"], line["ecb_rate_date"]), ("11.2345", "2026-12-23"))
				self.assertEqual(
					line["try_rate"], str((TRY_PER_EUR / SEK_RATE).quantize(Decimal("0.000001")))
				)
				self.assertEqual(line["status"], "Active")
		total_lira = (Decimal("1200.00") * TRY_PER_EUR / SEK_RATE).quantize(Decimal("0.01"))
		self.assertEqual(sum(Decimal(line["try_amount"]) for line in lines), total_lira)
		self.assertEqual(lines[0]["try_amount"], str(lira))
		self.assertEqual(export["built"], 12)

	def test_bench_command_exports_the_same_table_as_csv(self):
		self.issue_annual_sek_invoice()
		rows = self.run_command()
		self.assertEqual(len(rows), 12)
		self.assertEqual({row["invoice"] for row in rows}, {"INV-1"})
		self.assertEqual({row["amount"] for row in rows}, {"100.00"})
		self.assertEqual(["init", "connect", "commit", "destroy"], [event[0] for event in self.events])

	def test_float_fields_read_back_from_the_database_keep_their_text(self):
		self.issue_annual_sek_invoice()
		first = self.revenue.export_revenue_schedule()["lines"]
		# Frappe reads Float fields back as floats.
		for row in self.fake.records[LINE_DOCTYPE].values():
			for field in ("amount", "ecb_rate", "try_rate", "try_amount"):
				row[field] = float(row[field])
		self.assertEqual(self.revenue.export_revenue_schedule()["lines"], first)

	def test_export_twice_writes_no_second_line(self):
		self.issue_annual_sek_invoice()
		self.revenue.export_revenue_schedule()
		again = self.revenue.export_revenue_schedule()
		self.assertEqual(again["built"], 0)
		self.assertEqual(len(self.fake.records[LINE_DOCTYPE]), 12)

	def test_rate_of_a_line_does_not_follow_a_later_ecb_rate(self):
		self.issue_annual_sek_invoice()
		first = self.revenue.export_revenue_schedule()["lines"]
		# A later SEK rate record does not change the frozen invoice rate or its lines.
		self.fake.records["PTR ECB Rate"]["ECB-SEK-2026-12-24"] = {
			"currency": "SEK",
			"rate_date": date(2026, 12, 24),
			"rate": "11.5000",
		}
		self.assertEqual(self.revenue.export_revenue_schedule()["lines"], first)

	def test_gift_credit_discount_of_a_turkish_invoice_is_not_revenue(self):
		self.issue(
			"INV-8",
			status="Paid",
			currency="TRY",
			total="1000.00",
			vat_base="900.00",
			vat_rate=20,
			period_start=date(2027, 1, 1),
			period_end=date(2027, 1, 31),
		)
		lines = self.revenue.export_revenue_schedule()["lines"]
		self.assertEqual([line["amount"] for line in lines], ["900.00"])

	def test_uneven_total_keeps_the_invoice_total(self):
		self.issue(
			"INV-7",
			status="Paid",
			currency="SEK",
			total="1000.00",
			period_start=date(2027, 1, 1),
			period_end=date(2027, 12, 31),
		)
		lines = self.revenue.export_revenue_schedule()["lines"]
		self.assertEqual([line["amount"] for line in lines], ["83.33"] * 11 + ["83.37"])
		self.assertEqual(sum(Decimal(line["amount"]) for line in lines), Decimal("1000.00"))

	def test_lira_invoice_has_rate_one_and_no_ecb_rate(self):
		self.issue(
			"INV-8",
			status="Paid",
			currency="TRY",
			total="600.00",
			period_start=date(2027, 1, 15),
			period_end=date(2027, 7, 14),
		)
		lines = self.revenue.export_revenue_schedule()["lines"]
		self.assertEqual(len(lines), 6)
		self.assertEqual(
			{(line["try_rate"], line["try_amount"], line["ecb_rate"]) for line in lines},
			{("1", "100.00", None)},
		)

	def test_unpaid_and_draft_invoices_give_no_line(self):
		period = {"period_start": date(2027, 1, 1), "period_end": date(2027, 12, 31)}
		self.issue("INV-2", status="Unpaid", currency="SEK", total="1200.00", **period)
		self.issue("INV-3", before=None, status="Draft", currency="SEK", total="1200.00", **period)
		self.assertEqual(self.revenue.export_revenue_schedule()["lines"], [])

	def test_prepaid_credit_invoice_gives_no_line(self):
		self.issue(
			"INV-4",
			status="Paid",
			type="Prepaid Credits",
			currency="SEK",
			total="500.00",
			period_start=date(2027, 1, 1),
			period_end=date(2027, 12, 31),
		)
		self.assertEqual(self.revenue.export_revenue_schedule()["lines"], [])

	def test_float_total_read_from_the_database_gives_money_text(self):
		self.issue_annual_sek_invoice()
		self.fake.records["Invoice"]["INV-1"]["total"] = 1200.0
		lines = self.revenue.export_revenue_schedule()["lines"]
		self.assertEqual({line["amount"] for line in lines}, {"100.00"})

	def test_invoice_without_ecb_rate_is_skipped_with_a_reason(self):
		self.fake.records.setdefault("Invoice", {})["INV-9"] = {
			"name": "INV-9",
			"team": "team-a",
			"status": "Paid",
			"currency": "SEK",
			"total": "120.00",
			"period_start": date(2027, 1, 1),
			"period_end": date(2027, 1, 31),
		}
		export = self.revenue.export_revenue_schedule()
		self.assertEqual(export["lines"], [])
		self.assertEqual(export["skipped"], [{"invoice": "INV-9", "reason": "Invoice has no ECB rate."}])

	def test_endpoint_is_for_system_managers_only(self):
		self.issue_annual_sek_invoice()
		self.fake.roles = ["Press User"]
		with self.assertRaises(PermissionError):
			self.revenue.export_revenue_schedule()
		self.assertNotIn(LINE_DOCTYPE, self.fake.records)


class RefundInSixthMonthTest(RevenueScheduleCase):
	"""CC-P350-B: the subscription is refunded in month 6. The lines of the last 6 months are cancelled."""

	def refund_from_july(self):
		self.issue_annual_sek_invoice()
		self.revenue.export_revenue_schedule()
		# The refund is issued in June and refunds July to December (CC-P337 first invoice rate).
		self.fake.today = date(2026, 12, 24)
		return self.issue(
			"INV-R",
			status="Paid",
			currency="SEK",
			total="-600.00",
			ecb_first_invoice="INV-1",
			period_start=date(2027, 7, 1),
			period_end=date(2027, 12, 31),
		)

	def test_refund_cancels_the_remaining_six_lines(self):
		refund = self.refund_from_july()
		self.assertEqual(refund.ecb_rate, "11.2345")
		export = self.revenue.export_revenue_schedule()
		lines = export["lines"]
		self.assertEqual(len(lines), 12)
		self.assertEqual([line["status"] for line in lines], ["Active"] * 6 + ["Cancelled"] * 6)
		self.assertEqual({line["cancelled_by"] for line in lines[6:]}, {"INV-R"})
		self.assertEqual({line["cancelled_by"] for line in lines[:6]}, {None})
		self.assertEqual(export["cancelled"], 6)
		# The refund invoice itself gives no revenue line.
		self.assertEqual({line["invoice"] for line in lines}, {"INV-1"})

	def test_iyzico_refund_in_month_six_cancels_the_last_six_lines(self):
		self.issue_annual_sek_invoice()
		self.revenue.export_revenue_schedule()
		self.fake.records["PTR Iyzico Refund"] = {
			"REF-1": {
				"name": "REF-1",
				"invoice": "INV-1",
				"team": "team-a",
				"status": "SUCCESS",
				"creation": datetime(2027, 6, 15, 10, 30),
			},
			# A declined refund cancels nothing.
			"REF-0": {
				"name": "REF-0",
				"invoice": "INV-1",
				"team": "team-a",
				"status": "Failed",
				"creation": datetime(2027, 3, 2, 9, 0),
			},
		}
		export = self.revenue.export_revenue_schedule()
		lines = export["lines"]
		self.assertEqual([line["status"] for line in lines], ["Active"] * 6 + ["Cancelled"] * 6)
		self.assertEqual(lines[5]["month_start"], "2027-06-01")
		self.assertEqual({line["cancelled_by"] for line in lines[6:]}, {"REF-1"})
		self.assertEqual(export["cancelled"], 6)

	def test_refund_seen_on_the_first_export_still_cancels_six_lines(self):
		self.issue_annual_sek_invoice()
		self.issue(
			"INV-R",
			status="Paid",
			currency="SEK",
			total="-600.00",
			ecb_first_invoice="INV-1",
			period_start=date(2027, 7, 1),
			period_end=date(2027, 12, 31),
		)
		rows = self.run_command()
		self.assertEqual([row["status"] for row in rows], ["Active"] * 6 + ["Cancelled"] * 6)

	def test_second_export_cancels_nothing_more(self):
		self.refund_from_july()
		self.revenue.export_revenue_schedule()
		self.assertEqual(self.revenue.export_revenue_schedule()["cancelled"], 0)

	def test_refund_of_another_team_cancels_nothing(self):
		self.issue_annual_sek_invoice()
		self.revenue.export_revenue_schedule()
		self.fake.records["Invoice"]["INV-R"] = {
			"name": "INV-R",
			"team": "team-b",
			"status": "Paid",
			"currency": "SEK",
			"total": "-600.00",
			"ecb_first_invoice": "INV-1",
			"period_start": date(2027, 7, 1),
			"period_end": date(2027, 12, 31),
		}
		export = self.revenue.export_revenue_schedule()
		self.assertEqual({line["status"] for line in export["lines"]}, {"Active"})
		self.assertEqual(
			export["skipped"], [{"invoice": "INV-R", "reason": "Refund names an invoice of another team."}]
		)


class WiringTest(RevenueScheduleCase):
	def test_no_scheduled_job_and_no_ledger_entry(self):
		self.assertEqual(self.hooks.scheduler_events, {"daily": ["press_tr.exchange_rates.update_rate"]})
		source = Path(self.revenue.__file__).read_text()
		self.assertNotIn("GL Entry", source)
		self.assertNotIn("Journal Entry", source)

	def test_revenue_lines_are_closed_to_ai_writes(self):
		self.assertIn(LINE_DOCTYPE, self.hooks.ai_write_closed_doctypes)


if __name__ == "__main__":
	unittest.main()
