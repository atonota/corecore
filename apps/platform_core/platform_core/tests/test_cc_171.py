# SPDX-License-Identifier: MIT
"""CC-171: a refunded subscription amount is bound to its original payment number.

The tests call `platform_core.subscription.SubscriptionRefunds`, the product entry point.
Each example builds its own refund book and its own invented payment, so the two examples
share no data. When Frappe is not installed, small stand-in modules supply the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch


def _installed(name: str) -> bool:
	try:
		return importlib.util.find_spec(name) is not None
	except ValueError:
		# Another test left a stand-in module without a spec in sys.modules.
		return False


def _load_subscription():
	stand_ins = {}
	if not _installed("frappe"):
		frappe = types.ModuleType("frappe")
		frappe.whitelist = lambda *_args, **_kwargs: lambda function: function
		# CC-170: the payment notice error and its rate limit are read at load time.
		frappe.PermissionError = type("PermissionError", (Exception,), {"http_status_code": 403})
		stand_ins["frappe"] = frappe
		rate_limiter = types.ModuleType("frappe.rate_limiter")
		rate_limiter.rate_limit = lambda *_args, **_kwargs: lambda function: function
		stand_ins["frappe.rate_limiter"] = rate_limiter
	if not _installed("requests"):
		stand_ins["requests"] = types.ModuleType("requests")
	with patch.dict(sys.modules, stand_ins):
		sys.modules.pop("platform_core.subscription", None)
		module = importlib.import_module("platform_core.subscription")
		sys.modules.pop("platform_core.subscription", None)
	return module


subscription = _load_subscription()


class SubscriptionRefundTest(unittest.TestCase):
	@staticmethod
	def _memory_refunds(payments):
		return subscription.SubscriptionRefunds(
			payments,
			store=subscription.InMemorySubscriptionRefundStore(),
		)

	def test_cc_171_a_twenty_lira_refund_of_hundred_lira_payment_leaves_eighty(self):
		refunds = self._memory_refunds({"PAY-CC171-A": "100.00"})

		receipt = refunds.refund("PAY-CC171-A", "20.00")

		self.assertEqual(receipt["payment_number"], "PAY-CC171-A")
		self.assertEqual(receipt["refunded"], "20.00")
		self.assertEqual(receipt["remaining"], "80.00")
		self.assertEqual(refunds.remaining("PAY-CC171-A"), Decimal("80.00"))

	def test_cc_171_b_refund_above_remaining_keeps_balance_non_negative(self):
		refunds = self._memory_refunds({"PAY-CC171-B": "100.00"})
		refunds.refund("PAY-CC171-B", "70.00")

		with self.assertRaises(subscription.RefundExceedsRemainingError):
			refunds.refund("PAY-CC171-B", "30.01")

		self.assertEqual(refunds.remaining("PAY-CC171-B"), Decimal("30.00"))
		self.assertEqual(refunds.refund("PAY-CC171-B", "30.00")["remaining"], "0.00")
		with self.assertRaises(subscription.RefundExceedsRemainingError):
			refunds.refund("PAY-CC171-B", "0.01")
		self.assertEqual(refunds.remaining("PAY-CC171-B"), Decimal("0.00"))

	def test_refund_needs_a_known_original_payment(self):
		refunds = self._memory_refunds({"PAY-CC171-C": "50.00"})
		with self.assertRaises(subscription.UnknownPaymentError):
			refunds.refund("PAY-OTHER", "10.00")
		self.assertEqual(refunds.remaining("PAY-CC171-C"), Decimal("50.00"))

	def test_refunds_stay_on_their_own_payment(self):
		refunds = self._memory_refunds({"PAY-1": "100.00", "PAY-2": "100.00"})
		refunds.refund("PAY-1", "40.00")
		self.assertEqual(refunds.remaining("PAY-1"), Decimal("60.00"))
		self.assertEqual(refunds.remaining("PAY-2"), Decimal("100.00"))

	def test_amounts_are_exact_decimal_text(self):
		refunds = self._memory_refunds({"PAY-D": "0.30"})
		refunds.refund("PAY-D", "0.10")
		refunds.refund("PAY-D", "0.10")
		self.assertEqual(refunds.refund("PAY-D", "0.10")["remaining"], "0.00")
		for bad in (0.1, True, "0", "-1.00", "1.001", "NaN", "Infinity", "abc", None):
			with self.subTest(amount=bad), self.assertRaises(ValueError):
				self._memory_refunds({"PAY-E": "10.00"}).refund("PAY-E", bad)
		with self.assertRaises(ValueError):
			self._memory_refunds({"PAY-F": 10.0})


if __name__ == "__main__":
	unittest.main()
