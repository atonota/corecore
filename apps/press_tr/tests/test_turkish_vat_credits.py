# SPDX-License-Identifier: AGPL-3.0
"""VAT on the invoice of a team in Turkey: other currencies, purchased credit and gift credit.

The team buys credit first and uses it later. The top-up is an advance, so it has no VAT. The VAT
belongs to the service. The invoice therefore works out VAT before any credit is applied, and
the credit pays the total with VAT. The invoice currency never removes the VAT.

``LedgerInvoice`` copies the Press v0.154.1 steps that take part
(``press/press/doctype/invoice/invoice.py``: ``finalize_invoice``, ``calculate_amount_due``,
``apply_credit_balance`` and ``on_cancel``). Set ``PRESS_SOURCE`` to a Press checkout to run the same cases with the
methods of the real file. All teams, amounts and names are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_turkish_vat_credits.py' -v
"""

import ast
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from rate_stubs import FakeFrappe, Rejected, load
from test_cc_p208 import InvoiceVatCase, PressInvoice, flt

BALANCE = "Balance Transaction"
TEAM = "team-tr-cc-p208"
PRESS_METHODS = (
	"finalize_invoice",
	"calculate_values",
	"calculate_amount_due",
	"apply_credit_balance",
	"on_cancel",
)


class Ledger:
	"""The credit rows of one team, as Press's "Balance Transaction" keeps them."""

	def __init__(self):
		self.rows = {}
		self.after_add = {}

	def add(self, amount, source="Prepaid Credits", **values):
		name = f"bt-{len(self.rows) + 1}"
		self.rows[name] = {
			"name": name,
			"team": TEAM,
			"docstatus": 1,
			"type": "Adjustment",
			"source": source,
			"amount": amount,
			"unallocated_amount": amount,
			**values,
			**self.after_add,
		}
		return name

	def balance(self):
		return flt(sum(row["amount"] for row in self.rows.values()), 2)

	def open_rows(self):
		return [
			SimpleNamespace(**row)
			for row in self.rows.values()
			if row["type"] == "Adjustment" and row["unallocated_amount"] > 0
		]

	def allocate(self, name, amount):
		row = self.rows[name]
		row["unallocated_amount"] = flt(row["unallocated_amount"] - amount, 2)

	def apply(self, invoice, amount):
		name = f"bt-{len(self.rows) + 1}"
		self.rows[name] = {
			"name": name,
			"team": TEAM,
			"docstatus": 1,
			"type": "Applied To Invoice",
			"invoice": invoice,
			"amount": amount,
			"source": None,
		}

	def movements(self, invoice):
		return [row for row in self.rows.values() if row.get("invoice") == invoice]

	def reversals(self, invoice):
		text = f"Reversed on cancel of Invoice {invoice}"
		return [row for row in self.rows.values() if row.get("description") == text]

	def query(self, filters):
		return [
			row for row in self.rows.values() if all(row.get(field) == filters[field] for field in filters)
		]


class LedgerInvoice(PressInvoice):
	def __init__(self, store, **values):
		super().__init__(store, **values)
		self.credit_allocations = []
		self.write_off_amount = 0

	def append(self, _table, row):
		self.credit_allocations.append(SimpleNamespace(**row))

	def save(self):
		super().save()
		self._store.saved_status[self.name] = self.status

	def calculate_amount_due(self):
		self.amount_due = flt(self.total - self.applied_credits, 2)
		if -0.1 < self.amount_due < 0 or 0 < self.amount_due < 0.1:
			self.write_off_amount = self.amount_due
			self.amount_due = 0

	def finalize_invoice(self):
		if self.type == "Prepaid Credits":
			return
		self.calculate_values()
		self.status = "Unpaid"
		if self.amount_due > 0:
			self.apply_credit_balance()
		if self.amount_due == 0:
			self.status = "Paid"
		self.save()
		if self.status == "Paid":
			self.docstatus = 1
			self.submit()

	def apply_credit_balance(self):
		ledger = self._store.ledger
		if ledger.balance() <= 0:
			return
		due, allocated_total = self.amount_due, 0
		for row in ledger.open_rows():
			if due == 0:
				break
			allocated = min(due, row.unallocated_amount)
			due -= allocated
			self.append(
				"credit_allocations", {"transaction": row.name, "amount": allocated, "source": row.source}
			)
			ledger.allocate(row.name, allocated)
			allocated_total += allocated
		ledger.apply(self.name, -allocated_total)
		self.applied_credits = sum(row.amount for row in self.credit_allocations)
		self.calculate_values()

	def on_cancel(self):
		for row in self.credit_allocations:
			self._store.ledger.add(
				row.amount, row.source, description=f"Reversed on cancel of Invoice {self.name}"
			)


class CreditVatCase(InvoiceVatCase):
	def setUp(self):
		super().setUp()
		self.fake.ledger = Ledger()
		self.fake.saved_status = {}
		self.fake.records["Team"]["team-tr-usd"] = {"country": "Türkiye", "currency": "USD"}
		database = sys.modules["frappe"].db
		plain_get_value = database.get_value

		def get_value(doctype, name, *args, **kwargs):
			if doctype == BALANCE:
				names = [
					key
					for key, row in self.fake.ledger.rows.items()
					if all(row.get(field) == expected for field, expected in name.items())
				]
				return names[-1] if names else None
			return plain_get_value(doctype, name, *args, **kwargs)

		plain_get_all = sys.modules["frappe"].get_all

		def get_all(doctype, filters=None, fields=None, **kwargs):
			if doctype == BALANCE:
				rows = self.fake.ledger.query(filters)
				# Frappe lists the newest record first when the caller asks for no order.
				if not str(kwargs.get("order_by")).startswith("creation asc"):
					rows.reverse()
				return [SimpleNamespace(**{field: row.get(field) for field in fields}) for row in rows]
			return plain_get_all(doctype, filters=filters, fields=fields, **kwargs)

		sys.modules["frappe"].get_all = get_all
		database.get_value = get_value

		def set_value(doctype, name, field, amount=None):
			values = field if isinstance(field, dict) else {field: amount}
			self.fake.ledger.rows[name].update(values)

		database.set_value = set_value
		self.invoice_class = type("Invoice", (*self.invoice_class.__bases__[:-1], self.press_class()), {})

	def press_class(self):
		return LedgerInvoice

	def credit_invoice(self, amount="1000.00", team=TEAM, currency="TRY", **values):
		return self.invoice(team, currency, amount, **{"payment_mode": "Prepaid Credits", **values})

	def assert_amounts(self, invoice, *, base, vat, due, status):
		self.assertEqual(
			(invoice.vat_base, invoice.vat_amount, invoice.amount_due_with_tax, invoice.status),
			(base, vat, due, status),
		)


class PurchasedCreditTest(CreditVatCase):
	def test_full_credit_pays_the_service_and_its_vat(self):
		self.fake.ledger.add(1200.0)
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=0, status="Paid")
		self.assertEqual((invoice.applied_credits, invoice.gift_discount), (1200.0, 0))
		self.assertEqual(self.fake.ledger.balance(), 0)

	def test_partial_credit_leaves_the_rest_due_with_the_whole_vat(self):
		self.fake.ledger.add(600.0)
		invoice = self.credit_invoice(payment_mode="Card")
		invoice.create_stripe_invoice = lambda: None
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=600.0, status="Unpaid")
		# Press payment screens read ``amount_due``, so it is the whole debt.
		self.assertEqual(invoice.amount_due, 600.0)

	def test_credit_equal_to_the_net_price_does_not_close_the_invoice(self):
		self.fake.ledger.add(1000.0)
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=200.0, status="Unpaid")

	def test_insufficient_credit_does_not_postpone_vat_and_a_later_top_up_closes_it(self):
		self.fake.ledger.add(500.0)
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=700.0, status="Unpaid")
		self.fake.ledger.add(1000.0)
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=0, status="Paid")
		self.assertEqual(self.fake.ledger.balance(), 300.0)

	def test_no_credit_at_all_still_records_vat(self):
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=1200.0, status="Unpaid")
		self.assertEqual(invoice.amount_due, 1200.0)

	def test_top_up_invoice_has_no_vat(self):
		invoice = self.credit_invoice("1200.00", type="Prepaid Credits")
		invoice.validate()
		self.assertEqual((invoice.vat_amount, invoice.vat_base, invoice.amount_due_with_tax), (0, 0, 1200.0))

	def test_a_draft_shows_the_vat_in_credit_mode(self):
		invoice = self.credit_invoice()
		invoice.validate()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=1200.0, status="Draft")

	def test_each_credit_movement_keeps_its_vat_part(self):
		self.fake.ledger.add(500.0)
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.fake.ledger.add(1000.0)
		invoice.finalize_invoice()
		parts = [(row["amount"], row["ptr_vat_amount"]) for row in self.fake.ledger.movements(invoice.name)]
		self.assertEqual(parts, [(-500.0, 83.33), (-700.0, 116.67)])
		self.assertEqual(flt(sum(part for _amount, part in parts), 2), invoice.vat_amount)

	def test_issued_invoice_keeps_its_rate(self):
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.fake.singles[("Press Settings", "vat_percentage")] = 25
		invoice.finalize_invoice()
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (20, 200.0))

	def test_kurus_amounts_add_up(self):
		for amount in ("0.33", "19.99", "33.35", "1234.57", "99999.99"):
			with self.subTest(amount=amount):
				invoice = self.credit_invoice(amount)
				invoice.finalize_invoice()
				vat = float((Decimal(amount) * Decimal("0.20")).quantize(Decimal("0.01")))
				self.assertEqual((invoice.vat_base, invoice.vat_amount), (float(amount), vat))
				self.assertEqual(invoice.amount_due_with_tax, flt(float(amount) + vat, 2))
				self.assertEqual(invoice.amount_due, invoice.amount_due_with_tax)


class GiftCreditTest(CreditVatCase):
	def test_gift_credit_is_a_discount_before_vat(self):
		# 120 TRY with VAT is 100 TRY net: 900 base, 180 VAT and 1,080 to pay.
		self.fake.ledger.add(120.0, "Free Credits")
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=900.0, vat=180.0, due=1080.0, status="Unpaid")
		self.assertEqual(invoice.gift_discount, 120.0)

	def test_gift_and_purchased_credit_on_one_invoice(self):
		self.fake.ledger.add(120.0, "Free Credits")
		self.fake.ledger.add(1080.0)
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=900.0, vat=180.0, due=0, status="Paid")
		self.assertEqual(self.fake.ledger.movements(invoice.name)[0]["ptr_vat_amount"], 180.0)

	def test_transferred_and_bonus_credit_do_not_lower_vat(self):
		for source in ("Transferred Credits", "Referral Bonus", "Marketplace Consumption", None):
			with self.subTest(source=source):
				self.fake.ledger = Ledger()
				self.fake.ledger.add(120.0, source)
				invoice = self.credit_invoice()
				invoice.finalize_invoice()
				self.assert_amounts(invoice, base=1000.0, vat=200.0, due=1080.0, status="Unpaid")

	def test_gift_credit_given_after_issue_does_not_change_the_issued_vat(self):
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.fake.ledger.add(120.0, "Free Credits")
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=1080.0, status="Unpaid")

	def test_a_service_paid_only_with_gift_credit_keeps_its_vat(self):
		# A free service may be taxed on its market price. The code never applies a 100% discount.
		self.fake.ledger.add(5000.0, "Free Credits")
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=0, status="Paid")
		self.assertEqual((invoice.gift_discount, self.fake.ledger.balance()), (0, 3800.0))

	def test_a_rest_that_is_written_off_does_not_turn_the_gift_into_a_full_discount(self):
		self.fake.ledger.add(1199.95, "Free Credits")
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=0, status="Paid")


class CreditMovementPartsTest(CreditVatCase):
	"""The accounting export reads the VAT part and the discount part of each credit movement."""

	def paid_invoice(self, *credits, amount="1000.00"):
		for credit in credits:
			self.fake.ledger.add(*credit)
		invoice = self.credit_invoice(amount)
		invoice.finalize_invoice()
		return invoice

	def parts(self, rows):
		return [(row["amount"], row.get("ptr_vat_amount"), row.get("ptr_discount_amount")) for row in rows]

	def assert_cancel_clears_the_parts(self, invoice):
		rows = self.fake.ledger.movements(invoice.name) + self.fake.ledger.reversals(invoice.name)
		for field in ("amount", "ptr_vat_amount", "ptr_discount_amount"):
			with self.subTest(field=field):
				self.assertEqual(flt(sum(row[field] for row in rows), 2), 0)

	def test_a_movement_shows_the_gift_discount_apart_from_the_vat(self):
		invoice = self.paid_invoice((120.0, "Free Credits"), (500.0,))
		self.fake.ledger.add(580.0)
		invoice.finalize_invoice()
		movements = self.fake.ledger.movements(invoice.name)
		self.assertEqual(self.parts(movements), [(-620.0, 83.33, 120.0), (-580.0, 96.67, 0)])

	def test_gift_credit_that_only_pays_is_not_a_discount(self):
		invoice = self.paid_invoice((5000.0, "Discount"))
		self.assertEqual(self.parts(self.fake.ledger.movements(invoice.name)), [(-1200.0, 200.0, 0)])

	def test_cancel_takes_back_the_vat_of_purchased_credit(self):
		invoice = self.paid_invoice((1200.0,))
		invoice.on_cancel()
		self.assertEqual(self.parts(self.fake.ledger.reversals(invoice.name)), [(1200.0, -200.0, 0)])
		self.assert_cancel_clears_the_parts(invoice)

	def test_cancel_takes_back_the_discount_from_the_gift_row_only(self):
		invoice = self.paid_invoice((120.0, "Free Credits"), (1080.0,))
		invoice.on_cancel()
		self.assertEqual(
			self.parts(self.fake.ledger.reversals(invoice.name)), [(120.0, 0, -120.0), (1080.0, -180.0, 0)]
		)
		self.assert_cancel_clears_the_parts(invoice)

	def test_cancel_shares_the_vat_without_a_rounding_rest(self):
		invoice = self.paid_invoice((0.07,), (33.34,), (0.05, "Referral Bonus"), (333.33,))
		self.fake.ledger.add(2000.0)
		invoice.finalize_invoice()
		invoice.on_cancel()
		self.assertEqual(len(self.fake.ledger.reversals(invoice.name)), 5)
		self.assert_cancel_clears_the_parts(invoice)

	def test_cancel_treats_gift_credit_given_after_issue_as_a_payment(self):
		invoice = self.paid_invoice((120.0, "Free Credits"))
		self.fake.ledger.add(60.0, "Free Credits")
		self.fake.ledger.add(1020.0)
		invoice.finalize_invoice()
		invoice.on_cancel()
		self.assertEqual(
			self.parts(self.fake.ledger.reversals(invoice.name)),
			[(120.0, 0, -120.0), (60.0, -10.0, 0), (1020.0, -170.0, 0)],
		)
		self.assert_cancel_clears_the_parts(invoice)

	def test_cancel_of_a_service_paid_only_with_gift_credit(self):
		invoice = self.paid_invoice((1200.0, "Free Credits"))
		invoice.on_cancel()
		self.assertEqual(self.parts(self.fake.ledger.reversals(invoice.name)), [(1200.0, -200.0, 0)])

	def test_cancel_of_an_invoice_without_recorded_parts_writes_nothing(self):
		self.fake.ledger.add(1200.0)
		invoice = self.credit_invoice(status="Unpaid", vat_base=0, vat_rate=0, vat_amount=0)
		invoice.finalize_invoice()
		invoice.on_cancel()
		self.assertEqual(self.parts(self.fake.ledger.reversals(invoice.name)), [(1000.0, None, None)])

	def test_cancel_does_not_take_back_a_discount_that_was_never_recorded(self):
		# The movement was written before the discount field existed.
		invoice = self.paid_invoice((120.0, "Free Credits"), (1080.0,))
		del self.fake.ledger.movements(invoice.name)[0]["ptr_discount_amount"]
		invoice.on_cancel()
		self.assertEqual(
			self.parts(self.fake.ledger.reversals(invoice.name)), [(120.0, 0, 0), (1080.0, -180.0, 0)]
		)

	def test_cancel_finds_gift_rows_between_purchased_rows(self):
		invoice = self.paid_invoice((108.0,), (60.0, "Discount"), (432.0,), (60.0, "Free Credits"), (540.0,))
		invoice.on_cancel()
		self.assertEqual(
			self.parts(self.fake.ledger.reversals(invoice.name)),
			[(108.0, -18.0, 0), (60.0, 0, -60.0), (432.0, -72.0, 0), (60.0, 0, -60.0), (540.0, -90.0, 0)],
		)
		self.assert_cancel_clears_the_parts(invoice)

	def test_cancel_stops_when_a_returned_row_is_not_the_expected_one(self):
		for field, changed in (("amount", 119.0), ("source", "Prepaid Credits")):
			with self.subTest(field=field):
				self.fake.ledger = Ledger()
				invoice = self.paid_invoice((120.0, "Free Credits"), (1080.0,))
				self.fake.ledger.after_add = {field: changed}
				with self.assertRaisesRegex(Rejected, "credit rows"):
					invoice.on_cancel()

	def test_cancel_stops_when_the_returned_credit_is_not_found(self):
		invoice = self.paid_invoice((1200.0,))
		plain_add = self.fake.ledger.add
		self.fake.ledger.add = lambda amount, source=None, **_values: plain_add(amount, source)
		with self.assertRaisesRegex(Rejected, "credit rows"):
			invoice.on_cancel()


class CurrencyTest(CreditVatCase):
	def test_currency_does_not_remove_vat(self):
		for mode in ("Card", "Prepaid Credits"):
			with self.subTest(mode=mode):
				invoice = self.credit_invoice("100.00", "team-tr-usd", "USD", payment_mode=mode)
				invoice.validate()
				self.assert_amounts(invoice, base=100.0, vat=20.0, due=120.0, status="Draft")
				self.assertEqual(invoice.vat_country, "Türkiye")


class IssuedTurkishInvoiceTest(CreditVatCase):
	def test_issued_vat_stays_when_the_team_moves_to_another_country(self):
		invoice = self.credit_invoice()
		invoice.finalize_invoice()
		self.fake.records["Team"][TEAM]["country"] = "Germany"
		invoice.validate()
		self.assert_amounts(invoice, base=1000.0, vat=200.0, due=1200.0, status="Unpaid")
		self.assertEqual(invoice.vat_country, "Türkiye")


class IssuedBeforeTest(CreditVatCase):
	"""An invoice that left Draft before this rule keeps the amounts it was issued with."""

	def issued(self, **values):
		return self.credit_invoice(status="Unpaid", vat_base=0, vat_rate=0, vat_amount=0, **values)

	def test_old_credit_invoice_is_closed_with_its_old_total(self):
		self.fake.ledger.add(1200.0)
		invoice = self.issued()
		invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.vat_amount, invoice.vat_base), ("Paid", 0, 0))
		self.assertEqual(self.fake.ledger.balance(), 200.0)

	def test_old_dollar_invoice_gets_no_vat(self):
		invoice = self.issued(team="team-tr-usd", currency="USD", payment_mode="Card")
		invoice.validate()
		self.assertEqual((invoice.vat_amount, invoice.amount_due_with_tax), (0, 1000.0))

	def test_old_lira_card_invoice_keeps_its_vat(self):
		invoice = self.issued(payment_mode="Card")
		invoice.validate()
		self.assertEqual((invoice.vat_amount, invoice.amount_due_with_tax), (200.0, 1200.0))


class AbroadTest(CreditVatCase):
	def test_other_countries_keep_their_credit_rule(self):
		self.fake.records["Team"]["team-in"] = {"country": "India", "currency": "INR"}
		self.fake.records["Country"] = {"India": {"code": "in"}}
		self.fake.ledger.add(1000.0)
		invoice = self.credit_invoice(team="team-in", currency="INR")
		invoice.finalize_invoice()
		self.assertEqual((invoice.status, invoice.vat_amount, invoice.vat_base), ("Paid", 0, 0))
		self.assertEqual((invoice.applied_credits, self.fake.ledger.balance()), (1000.0, 0))

	def test_country_without_a_rule_is_still_stopped(self):
		self.fake.ledger.add(1200.0)
		with self.assertRaisesRegex(Rejected, "no tax rate"):
			self.credit_invoice(team="team-us-cc-p208", currency="USD").finalize_invoice()
		self.assertEqual(self.fake.ledger.balance(), 1200.0)


@unittest.skipUnless(os.getenv("PRESS_SOURCE"), "PRESS_SOURCE does not name a Press checkout")
class RealPressStepsTest(PurchasedCreditTest, GiftCreditTest, CreditMovementPartsTest, IssuedBeforeTest):
	"""Run the same cases with the methods of the real Press file."""

	def press_class(self):
		path = Path(os.environ["PRESS_SOURCE"]) / "press/press/doctype/invoice/invoice.py"
		tree = ast.parse(path.read_text(encoding="utf-8"))
		source = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Invoice")
		methods = [
			node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in PRESS_METHODS
		]
		for method in methods:
			method.decorator_list = []
		module = ast.Module(body=methods, type_ignores=[])
		ledger = lambda: self.fake.ledger  # noqa: E731

		def get_doc(doctype=None, name=None, **values):
			if doctype == "Team":
				return SimpleNamespace(enabled=1, get_balance=ledger().balance)
			if name:
				document = SimpleNamespace(save=lambda: None)
				document.append = lambda _table, row: ledger().allocate(name, row["amount"])
				return document
			document = SimpleNamespace(submit=lambda: None)

			def insert():
				if values["type"] == "Adjustment":
					ledger().add(values["amount"], values["source"], description=values["description"])
				else:
					ledger().apply(values["invoice"], values["amount"])
				return document

			document.insert = insert
			return document

		frappe = SimpleNamespace(
			get_doc=get_doc,
			get_cached_doc=get_doc,
			db=SimpleNamespace(get_all=lambda *_args, **_kwargs: ledger().open_rows()[::-1]),
		)
		with tempfile.TemporaryDirectory() as folder:
			copy = Path(folder) / "press_invoice_methods.py"
			copy.write_text(ast.unparse(module), encoding="utf-8")
			spec = importlib.util.spec_from_file_location("press_invoice_methods", copy)
			press = importlib.util.module_from_spec(spec)
			press.frappe, press.flt = frappe, flt
			spec.loader.exec_module(press)
		nothing = {
			name: lambda self, *args, **kwargs: None
			for name in (
				"truncate_period_end_if_finalized_early",
				"update_item_descriptions",
				"unsuspend_sites_if_applicable",
				"ensure_next_invoice_exists",
				"calculate_discounts",
				"add_comment",
				"publish_partner_onboarding_mrr_update",
			)
		}
		fields = {"stripe_invoice_id": None, "razorpay_payment_id": None, "amount_paid": 0}
		real = {name: getattr(press, name) for name in PRESS_METHODS}
		return type("RealPressInvoice", (LedgerInvoice,), {**nothing, **fields, **real})


class LiraPricingTest(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.records["Team"] = {
			"lira": {"country": "Türkiye", "currency": "TRY"},
			"dollar": {"country": "Türkiye", "currency": "USD"},
			"abroad": {"country": "Germany", "currency": "EUR"},
		}
		(self.pricing,) = load(
			self, self.fake, "press_tr.pricing", extra_modules=InvoiceVatCase.press_modules(self)
		)
		sys.modules["frappe"].db.exists = lambda doctype, filters: any(
			row["team"] == filters["team"] and ("total" not in filters or row["total"] > 0)
			for row in self.fake.records.get(doctype, {}).values()
		)

	def subscription(self, team, before=None):
		return SimpleNamespace(team=team, enabled=1, get_doc_before_save=lambda: before)

	def test_new_subscription_of_a_turkish_team_must_be_in_lira(self):
		self.pricing.require_lira_subscription(self.subscription("lira"))
		self.pricing.require_lira_subscription(self.subscription("abroad"))
		with self.assertRaisesRegex(Rejected, "Turkish lira"):
			self.pricing.require_lira_subscription(self.subscription("dollar"))

	def test_running_subscription_can_still_be_saved(self):
		self.pricing.require_lira_subscription(self.subscription("dollar", before=object()))

	def test_team_that_chooses_turkey_later_moves_to_lira(self):
		team = SimpleNamespace(name="dollar", country="Türkiye", currency="USD")
		team.get = lambda field: getattr(team, field)
		self.pricing.move_team_to_lira(team)
		self.assertEqual(team.currency, "TRY")

	def test_team_with_money_in_another_currency_is_not_changed(self):
		for doctype in ("Balance Transaction", "Invoice"):
			with self.subTest(doctype=doctype):
				self.fake.records.pop("Balance Transaction", None)
				self.fake.records.pop("Invoice", None)
				self.fake.records[doctype] = {"x": {"team": "dollar", "total": 10}}
				team = SimpleNamespace(name="dollar", country="Türkiye", currency="USD")
				team.get = lambda field, team=team: getattr(team, field)
				self.pricing.move_team_to_lira(team)
				self.assertEqual(team.currency, "USD")


BULLETIN = """<?xml version="1.0" encoding="UTF-8"?>
<Tarih_Date Tarih="{day:%d.%m.%Y}" Date="{day:%m/%d/%Y}" Bulten_No="2026/1">
<Currency CurrencyCode="USD"><Unit>1</Unit><ForexBuying>{usd}</ForexBuying><ForexSelling>99</ForexSelling></Currency>
<Currency CurrencyCode="JPY"><Unit>100</Unit><ForexBuying>27.5012</ForexBuying><ForexSelling>99</ForexSelling></Currency>
<Currency CurrencyCode="XDR"><Unit>1</Unit><ForexBuying></ForexBuying><ForexSelling></ForexSelling></Currency>
</Tarih_Date>"""


class LiraTaxAmountTest(unittest.TestCase):
	"""The TCMB buying rate that the Official Gazette published on the tax day."""

	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.today = date(2027, 1, 1)
		(self.rates,) = load(self, self.fake, "press_tr.exchange_rates")
		self.published = {date(2026, 12, 30): "40.0000", date(2026, 12, 31): "41.0000"}
		self.failure = None
		self.asked = []

		def download(url):
			self.asked.append(url)
			if self.failure:
				raise self.failure
			for day, usd in self.published.items():
				if url.endswith(f"/{day:%Y%m}/{day:%d%m%Y}.xml"):
					return BULLETIN.format(day=day, usd=usd).encode()
			raise self.rates.RateNotPublishedError("404")

		self.rates.download = download

	def invoice(self, before_status="Draft", **values):
		document = SimpleNamespace(
			**{
				"status": "Unpaid",
				"currency": "USD",
				"total": 100.0,
				"vat_base": 100.0,
				"vat_rate": 20,
				"period_end": date(2026, 12, 31),
				**values,
			}
		)
		document.get = lambda field, default=None: getattr(document, field, default)
		before = SimpleNamespace(get=lambda field: before_status if field == "status" else None)
		document.get_doc_before_save = lambda: before
		return document

	def test_issued_dollar_invoice_shows_lira_amounts_and_the_buying_rate(self):
		invoice = self.invoice()
		self.rates.set_invoice_rate(invoice)
		self.assertEqual(
			(invoice.try_exchange_rate, invoice.try_exchange_rate_date, invoice.try_exchange_rate_source),
			("40.000000", date(2026, 12, 30), "TCMB"),
		)
		self.assertEqual(
			(invoice.try_total, invoice.vat_base_try, invoice.vat_amount_try),
			("4000.00", "4000.00", "800.00"),
		)

	def test_weekend_uses_the_last_bulletin(self):
		self.published = {date(2026, 12, 25): "39.5000"}
		quote = self.rates.tcmb_buying_rate("USD", date(2026, 12, 28))
		self.assertEqual((quote["rate_date"], quote["rate"]), (date(2026, 12, 25), Decimal("39.500000")))

	def test_unit_is_applied(self):
		self.assertEqual(self.rates.tcmb_buying_rate("JPY", date(2026, 12, 31))["rate"], Decimal("0.275012"))

	def test_invoice_is_not_issued_without_the_rate(self):
		broken = self.rates.RateSourceError("Exchange rate source answered 503.")
		for name, failure, published, currency in (
			("source down", broken, self.published, "USD"),
			("no bulletin", None, {}, "USD"),
			("no buying rate", None, self.published, "XDR"),
			("unknown currency", None, self.published, "ABC"),
		):
			with self.subTest(name=name):
				self.failure, self.published = failure, published
				with self.assertRaisesRegex(Rejected, "TCMB"):
					self.rates.set_invoice_rate(self.invoice(currency=currency))

	def test_a_failed_download_never_falls_back_to_an_older_bulletin(self):
		self.failure = self.rates.RateSourceError("Exchange rate source answered 503.")
		with self.assertRaises(ValueError):
			self.rates.tcmb_buying_rate("USD", date(2026, 12, 31))
		self.assertEqual(len(self.asked), 1)

	def test_second_save_accepts_the_same_rate_read_back_from_the_database(self):
		# Press saves and then submits one object. The database returns the rate as a float.
		invoice = self.invoice()
		self.rates.set_invoice_rate(invoice)
		stored = {
			"status": "Paid",
			"try_exchange_rate": float(invoice.try_exchange_rate),
			"try_exchange_rate_date": invoice.try_exchange_rate_date,
			"try_exchange_rate_source": invoice.try_exchange_rate_source,
		}
		invoice.get_doc_before_save = lambda: SimpleNamespace(get=stored.get)
		self.rates.set_invoice_rate(invoice)
		self.assertEqual((invoice.try_total, len(self.asked)), ("4000.00", 1))
		invoice.try_exchange_rate = "40.000001"
		with self.assertRaises(Rejected):
			self.rates.set_invoice_rate(invoice)

	def test_draft_and_already_issued_invoices_ask_for_no_rate(self):
		draft = self.invoice(status="Draft", vat_base_try="1")
		self.rates.set_invoice_rate(draft)
		self.assertIsNone(draft.vat_base_try)
		self.rates.set_invoice_rate(self.invoice(before_status="Unpaid"))
		self.assertEqual(self.asked, [])


class ArchiveAddressTest(unittest.TestCase):
	def setUp(self):
		(self.rates,) = load(
			self,
			FakeFrappe(self),
			"press_tr.exchange_rates",
			extra_modules={"requests": SimpleNamespace(RequestException=OSError)},
		)
		self.rates._read = lambda _requests, url: url

	def test_only_the_fixed_archive_address_is_allowed(self):
		address = self.rates.tcmb_archive_url(date(2026, 12, 30))
		self.assertEqual(address, "https://www.tcmb.gov.tr/kurlar/202612/30122026.xml")
		self.assertEqual(self.rates.download(address), address)
		for other in (
			"https://www.tcmb.gov.tr/kurlar/202612/30122026.xml?x=1",
			"https://www.tcmb.gov.tr/kurlar/../30122026.xml",
			"https://www.tcmb.gov.tr.example.test/kurlar/202612/30122026.xml",
		):
			with self.subTest(url=other), self.assertRaises(ValueError):
				self.rates.download(other)


if __name__ == "__main__":
	unittest.main()
