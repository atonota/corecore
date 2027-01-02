# SPDX-License-Identifier: MIT
"""Exchange rate revaluation keeps ERPNext's period and rounding (CC-P681).

The fake document repeats ERPNext's `ExchangeRateRevaluation.set_total_gain_loss` (erpnext commit
3eb2a94) and then runs the `validate` handlers listed in `erpnext_bridge.hooks.doc_events`, as
Frappe does. Each test builds its own company, rows and rates.
"""

import importlib
import sys
import types
import unittest
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from unittest.mock import patch

from platform_core.sdk.foreign_amount import MissingExchangeRateError

DOCTYPE = "Exchange Rate Revaluation"


class FakeValidationError(Exception):
	pass


def bankers_flt(amount, precision=None):
	"""Frappe's default `flt` rounding: half to even on the decimal text of the float."""
	amount = float(amount or 0)
	if precision is None:
		return amount
	return float(Decimal(repr(amount)).quantize(Decimal(1).scaleb(-precision), ROUND_HALF_EVEN))


def fake_frappe(companies):
	runtime = types.ModuleType("frappe")
	runtime.ValidationError = FakeValidationError
	runtime._ = lambda text: text

	def throw(message, exc=FakeValidationError):
		raise exc(message)

	runtime.throw = throw
	runtime.get_cached_value = lambda doctype, name, field: companies[name]
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.flt = bankers_flt
	frappe_utils.getdate = lambda raw: date.fromisoformat(raw) if isinstance(raw, str) else raw
	runtime.utils = frappe_utils
	return {"frappe": runtime, "frappe.utils": frappe_utils}


class RevaluationRow(types.SimpleNamespace):
	def precision(self, field):
		return 2


class RevaluationDoc:
	doctype = DOCTYPE

	def __init__(self, company, posting_date, rows):
		self.company = company
		self.posting_date = posting_date
		self.accounts = [RevaluationRow(zero_balance=0, **row) for row in rows]

	def validate(self):
		"""ERPNext's own gain or loss, then the app hooks (Document.run_method)."""
		for d in self.accounts:
			if not d.zero_balance:
				d.gain_loss = bankers_flt(d.new_balance_in_base_currency, d.precision("x")) - bankers_flt(
					d.balance_in_base_currency, d.precision("x")
				)
		hooks = importlib.import_module("erpnext_bridge.hooks")
		for path in hooks.doc_events[DOCTYPE]["validate"]:
			module, name = path.rsplit(".", 1)
			getattr(importlib.import_module(module), name)(self, "validate")


def erpnext_row(account, currency, balance, base_balance, rate):
	"""One row as ERPNext's `calculate_new_account_balance` returns it (0 when no rate exists)."""
	return {
		"account": account,
		"account_currency": currency,
		"balance_in_account_currency": balance,
		"balance_in_base_currency": base_balance,
		"new_exchange_rate": rate,
		"new_balance_in_base_currency": balance * rate,
	}


class ExchangeRateRevaluationTest(unittest.TestCase):
	def run_site(self, companies):
		patcher = patch.dict(sys.modules, fake_frappe(companies))
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("erpnext_bridge.revaluation", None)
		return importlib.import_module("erpnext_bridge.revaluation")

	def test_cc_p681_a_half_cent_matches_erpnext_in_two_currencies(self):
		revaluation = self.run_site({"Alpha Demo Ltd": "TRY"})
		doc = RevaluationDoc(
			"Alpha Demo Ltd",
			"2026-12-31",
			[
				erpnext_row("Euro Bank - ADL", "EUR", 0.5, 19.50, 40.25),
				erpnext_row("Dollar Bank - ADL", "USD", 0.25, 8.00, 34.5),
			],
		)

		doc.validate()
		revalued = revaluation.revaluation_result(doc)

		self.assertEqual(revalued["posting_date"], "2026-12-31")
		self.assertEqual(revalued["base_currency"], "TRY")
		# 20.125 and 8.625 sit on the half cent. ERPNext rounds them to 20.12 and 8.62.
		self.assertEqual(
			[
				(r["account_currency"], r["new_balance_in_base_currency"], r["gain_loss"])
				for r in revalued["rows"]
			],
			[("EUR", "20.12", "0.62"), ("USD", "8.62", "0.62")],
		)
		for row, stored in zip(revalued["rows"], doc.accounts, strict=True):
			self.assertEqual(Decimal(row["gain_loss"]), Decimal(repr(bankers_flt(stored.gain_loss, 2))))
		self.assertEqual(revalued["total_gain_loss"], "1.24")

	def test_cc_p681_b_missing_rate_is_refused_not_booked(self):
		revaluation = self.run_site({"Beta Demo AS": "TRY"})
		doc = RevaluationDoc(
			"Beta Demo AS",
			"2026-11-30",
			[
				erpnext_row("Dollar Bank - BDA", "USD", 100.0, 3400.00, 34.0),
				erpnext_row("Euro Bank - BDA", "EUR", 50.0, 1800.00, 0),
			],
		)

		with self.assertRaises(FakeValidationError) as refusal:
			doc.validate()
		self.assertIn("EUR/TRY", str(refusal.exception))
		self.assertIn("2026-11-30", str(refusal.exception))

		with self.assertRaises(MissingExchangeRateError) as missing:
			revaluation.revaluation_result(doc)
		self.assertEqual(
			(missing.exception.currency, missing.exception.base_currency, missing.exception.on_date),
			("EUR", "TRY", date(2026, 11, 30)),
		)


if __name__ == "__main__":
	unittest.main()
