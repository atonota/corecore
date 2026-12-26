# SPDX-License-Identifier: AGPL-3.0
"""CC-P207 (G-20): Press collects an iyzico team's invoice from the team's stored card.

The tests build the "Invoice" class from the ``extend_doctype_class`` hook list, the way Frappe 16
does (``frappe/model/document.py`` ``_get_extended_class``): the hook classes first, then Press.
``PressInvoice`` copies the Press v0.154.1 steps of ``Invoice.finalize_invoice`` that decide the
payment (``press/press/doctype/invoice/invoice.py`` lines 292-383 and ``before_submit``). Its
``create_stripe_invoice`` only records that Press's Stripe step ran. A fake iyzico server stands
in for iyzico. All teams, cards and amounts are made up.

Acceptance criteria:
- CC-P207-A: the invoice of a team with a stored card is finalized. The fake iyzico server gets
  one charge and the invoice becomes "Paid".
- CC-P207-B: the fake iyzico server declines the charge. The invoice stays "Unpaid" and the team
  gets a warning e-mail.
- CC-P207-C: the same invoice is finalized twice. The card is charged only once.

Run: PYTHONPATH=apps/press_tr/tests python3.14 -B -m unittest test_cc_p207 -v
"""

import ast
import importlib
import sys
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from iyzico_stubs import APP_ROOT, NOW, FakeFrappe, FakeIyzico, load
from test_iyzico_webhook import BASE_URL, CONF

HOOKS = APP_ROOT / "press_tr" / "hooks.py"
PAYMENT = "PTR Iyzico Payment Record"
TEAM = "team-a"
OWNER = "owner@example.test"
CARD_PAIR = ("card-user-p207", "card-token-p207")


def flt(number, precision=None):
	number = float(number or 0)
	return round(number, precision) if precision is not None else number


class PressInvoice:
	"""The Press v0.154.1 finalize steps of a "Card" invoice with no credit balance."""

	def __init__(self, store, **values):
		self._store = store
		self.items = []
		self.applied_credits = 0
		self.status = "Draft"
		self.docstatus = 0
		self.stripe_invoice_id = None
		self.stripe_calls = 0
		self.__dict__.update(values)

	def get(self, field, default=None):
		return getattr(self, field, default)

	def save(self, ignore_permissions=False):
		self.calculate_values()
		self._store.records.setdefault("Invoice", {})[self.name] = {
			field: field_value for field, field_value in vars(self).items() if not field.startswith("_")
		}

	def submit(self):
		if self.total > 0 and self.status != "Paid":
			raise AssertionError("An invoice with a balance due can only be submitted once it is Paid.")
		self.docstatus = 1
		self.save()

	def calculate_values(self):
		if self.status == "Paid" and self.docstatus == 1:
			return
		self.total = flt(sum(line["amount"] for line in self.items), 2)
		self.amount_due = flt(self.total - self.applied_credits, 2)
		self.apply_taxes_if_applicable()

	def apply_taxes_if_applicable(self):
		self.amount_due_with_tax = self.amount_due

	def finalize_invoice(self):
		if self.type == "Prepaid Credits":
			return
		self.calculate_values()
		self.status = "Unpaid"
		if self.amount_due == 0:
			self.status = "Paid"
		self.save()
		if self.amount_due > 0 and self.payment_mode == "Card":
			self.create_stripe_invoice()
		if self.status == "Paid":
			self.submit()

	def create_stripe_invoice(self):
		self.stripe_calls += 1


def hook_classes():
	tree = ast.parse(HOOKS.read_text())
	for node in tree.body:
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "extend_doctype_class":
			return ast.literal_eval(node.value).get("Invoice", [])
	return []


class StoredCardInvoiceCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.fake.records["Team"][TEAM].update(
			{
				"country": "Germany",
				"payment_mode": "Card",
				"custom_ptr_default_payment_provider": "iyzico",
				"billing_name": "Example Owner",
			}
		)
		self.fake.records["PTR Iyzico Stored Card"] = {
			"card-0001": {"team": TEAM, "card_user_key": CARD_PAIR[0], "card_token": CARD_PAIR[1]}
		}
		self.fake.commit()
		self.iyzico = FakeIyzico(BASE_URL)
		self.iyzico.stored_cards[CARD_PAIR] = True
		patcher = patch.dict(sys.modules, self.press_modules())
		patcher.start()
		self.addCleanup(patcher.stop)
		load(self, self.fake, self.iyzico, "press_tr.iyzico")
		frappe = sys.modules["frappe"]
		frappe.utils.flt = flt
		frappe.utils.today = lambda: NOW.date().isoformat()
		frappe.db.get_single_value = lambda doctype, field: 20
		self.invoice_class = self.extended_invoice()

	def press_modules(self):
		return {
			"babel": SimpleNamespace(),
			"babel.dates": SimpleNamespace(format_date=Mock()),
			"babel.numbers": SimpleNamespace(format_decimal=Mock()),
			"press": SimpleNamespace(),
			"press.press": SimpleNamespace(),
			"press.press.doctype": SimpleNamespace(),
			"press.press.doctype.communication_info": SimpleNamespace(),
			"press.press.doctype.communication_info.communication_info": SimpleNamespace(
				get_communication_info=Mock()
			),
		}

	def extended_invoice(self):
		paths = hook_classes()
		self.assertIn("press_tr.invoice_charge.InvoiceCardCharge", paths)
		classes = []
		for path in reversed(paths):
			module_name, class_name = path.rsplit(".", 1)
			sys.modules.pop(module_name, None)
			classes.append(getattr(importlib.import_module(module_name), class_name))
		return type("Invoice", (*classes, PressInvoice), {})

	def invoice(self, name="inv-p207-0001", amount="1500.00", team=TEAM):
		return self.invoice_class(
			self.fake,
			name=name,
			team=team,
			currency="TRY",
			type="Subscription",
			payment_mode="Card",
			items=[{"amount": float(amount)}],
		)

	def charges(self):
		return self.iyzico.count(FakeIyzico.CHARGE)

	def records(self):
		return list(self.fake.committed.get(PAYMENT, {}).values())


class CcP207Test(StoredCardInvoiceCase):
	def test_cc_p207_a_finalized_invoice_is_charged_from_stored_card_and_paid(self):
		invoice = self.invoice()
		invoice.finalize_invoice()

		self.assertEqual(self.charges(), 1)
		charge = self.iyzico.charges[0]
		self.assertEqual(charge["paymentCard"], {"cardUserKey": CARD_PAIR[0], "cardToken": CARD_PAIR[1]})
		self.assertEqual((charge["paidPrice"], charge["currency"]), ("1500.00", "TRY"))
		self.assertEqual((invoice.status, invoice.docstatus), ("Paid", 1))
		self.assertEqual(invoice.amount_paid, Decimal("1500.00"))
		self.assertEqual(invoice.transaction_fee, Decimal("2.75"))
		self.assertEqual(invoice.transaction_net, Decimal("1497.25"))
		self.assertEqual(invoice.payment_date, NOW.date().isoformat())
		self.assertEqual(invoice.stripe_calls, 0, "Press's Stripe step must not run for an iyzico team")
		[record] = self.records()
		self.assertEqual((record["invoice"], record["status"]), ("inv-p207-0001", "SUCCESS"))

	def test_cc_p207_b_declined_charge_leaves_invoice_unpaid_and_warns_team(self):
		self.iyzico.decline_charge = True
		invoice = self.invoice()
		invoice.finalize_invoice()

		self.assertEqual((invoice.status, invoice.docstatus), ("Unpaid", 0))
		self.assertEqual(invoice.payment_attempt_count, 1)
		self.assertEqual(self.fake.committed["Invoice"]["inv-p207-0001"]["status"], "Unpaid")
		[mail] = self.fake.mails
		self.assertEqual(mail["recipients"], [OWNER])
		self.assertEqual(mail["subject"], "Your card payment did not go through")
		[record] = self.records()
		self.assertEqual(record["status"], "Failed")

	def test_cc_p207_c_invoice_finalized_twice_charges_card_once(self):
		invoice = self.invoice()
		invoice.finalize_invoice()
		invoice.finalize_invoice()
		again = self.invoice()
		again.finalize_invoice()

		self.assertEqual(self.charges(), 1)
		self.assertEqual((invoice.status, again.status), ("Paid", "Paid"))
		self.assertEqual(len(self.records()), 1)

	def test_press_retry_after_decline_charges_a_new_attempt(self):
		self.iyzico.decline_charge = True
		self.invoice().finalize_invoice()
		self.iyzico.decline_charge = False
		# Press's daily finalize_unpaid_card_invoices loads the "Unpaid" invoice and finalizes it again.
		retry = self.invoice()
		retry.finalize_invoice()

		self.assertEqual(len(self.iyzico.charges), 1)
		self.assertEqual(retry.status, "Paid")
		statuses = sorted(record["status"] for record in self.records())
		self.assertEqual(statuses, ["Failed", "SUCCESS"])

	def test_failed_warning_email_does_not_block_press_retry(self):
		self.iyzico.decline_charge = True

		def mail_down(**_kwargs):
			raise RuntimeError("no outgoing email account")

		sys.modules["frappe"].sendmail = mail_down
		with self.assertRaises(RuntimeError):
			self.invoice().finalize_invoice()
		self.fake.rollback()
		[record] = self.records()
		self.assertEqual(record["status"], "Failed")

		self.iyzico.decline_charge = False
		retry = self.invoice()
		retry.finalize_invoice()
		self.assertEqual((retry.status, len(self.iyzico.charges)), ("Paid", 1))

	def test_open_attempt_without_answer_is_not_charged_again(self):
		def lost_answer(body):
			raise self.iyzico.RequestException("read timed out")

		self.iyzico.charge = lost_answer
		invoice = self.invoice()
		with self.assertRaises(Exception):
			invoice.finalize_invoice()
		self.fake.rollback()
		del self.iyzico.charge
		self.invoice().finalize_invoice()

		self.assertEqual(self.iyzico.charges, [])
		[record] = self.records()
		self.assertEqual(record["status"], "Pending")
		self.assertIn("iyzico invoice charge has no answer", self.fake.errors)

	def test_team_without_iyzico_keeps_press_stripe_step(self):
		self.fake.records["Team"][TEAM]["custom_ptr_default_payment_provider"] = "stripe"
		invoice = self.invoice()
		invoice.finalize_invoice()

		self.assertEqual(invoice.stripe_calls, 1)
		self.assertEqual(self.charges(), 0)
		self.assertEqual(invoice.status, "Unpaid")


if __name__ == "__main__":
	unittest.main()
