# SPDX-License-Identifier: MIT
"""G-89: request, token and budget limits of the model gateway, without a site."""

import importlib.util
import sys
import types
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "apps" / "platform_core" / "platform_core" / "model_gateway" / "ledger.py"
NOW = datetime(2026, 5, 17, 12, 30)
MINUTE_AGO = datetime(2026, 5, 17, 12, 29)


def stand_in(name, **members):
    module = types.ModuleType(name)
    vars(module).update(members)
    return module


def load_ledger():
    stand_ins = {
        "frappe": stand_in("frappe", conf={}, db=SimpleNamespace(count=None)),
        "frappe.utils": stand_in("frappe.utils", now_datetime=lambda: NOW),
        "pypika": stand_in("pypika"),
        "pypika.functions": stand_in("pypika.functions", Cast=None),
        "platform_core": stand_in("platform_core"),
        "platform_core.model_gateway": stand_in("platform_core.model_gateway"),
        "platform_core.model_gateway.trace_storage": stand_in(
            "platform_core.model_gateway.trace_storage", register_event=None, store_reference=None
        ),
    }
    spec = importlib.util.spec_from_file_location("gateway_ledger_under_test", LEDGER)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stand_ins):
        spec.loader.exec_module(module)
    return module


ledger = load_ledger()


def usage_row(outcome="success", **fields):
    row = {
        "result": outcome,
        "currency": "USD",
        "cost": "0",
        "cost_known": True,
        "reserved_cost": "0",
        "reservation_known": False,
        "input_tokens": 0,
        "output_tokens": 0,
        "usage_known": True,
        "reserved_tokens": 0,
    }
    return SimpleNamespace(**{**row, **fields})


class UsageLog:
    """Stands in for the usage table and keeps the filters of each read."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.filters = []

    def __call__(self, filters, **options):
        self.filters.append(filters)
        return iter(self.rows)


class LedgerRuleTests(unittest.TestCase):
    def read_usage(self, rows=()):
        log = UsageLog(rows)
        patcher = patch.object(ledger, "_usage", log)
        patcher.start()
        self.addCleanup(patcher.stop)
        return log

    def count_requests(self, count, limit=None):
        conf = {} if limit is None else {"model_gateway_user_requests_per_minute": limit}
        counted = []

        def count_usage(doctype, filters):
            counted.append((doctype, filters))
            return count

        for patcher in (
            patch.object(ledger.frappe, "conf", conf),
            patch.object(ledger.frappe.db, "count", count_usage),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        return counted


class PriceTests(LedgerRuleTests):
    def test_price_is_counted_per_million_tokens(self):
        model = SimpleNamespace(prices_known=True, input_price="3", output_price="15")
        self.assertEqual(ledger.price(model, 1000, 2000), Decimal("0.033"))

    def test_price_is_unknown_without_prices_or_token_counts(self):
        known = SimpleNamespace(prices_known=True, input_price="3", output_price="15")
        unknown = SimpleNamespace(prices_known=False, input_price="3", output_price="15")
        self.assertIsNone(ledger.price(unknown, 1000, 2000))
        self.assertIsNone(ledger.price(known, None, 2000))
        self.assertIsNone(ledger.price(known, 1000, None))


class MonthlyBudgetTests(LedgerRuleTests):
    def account(self, **fields):
        return SimpleNamespace(
            **{"name": "acc-1", "has_monthly_budget": True, "monthly_budget": "10", "currency": "USD", **fields}
        )

    def test_account_without_a_monthly_budget_has_no_limit(self):
        log = self.read_usage()
        self.assertIsNone(ledger.remaining(self.account(has_monthly_budget=False)))
        self.assertEqual(log.filters, [])

    def test_settled_cost_and_open_reservation_reduce_the_budget_of_this_month(self):
        log = self.read_usage(
            [
                usage_row(cost="2.5"),
                usage_row("pending", cost_known=False, reserved_cost="1.5", reservation_known=True),
            ]
        )
        self.assertEqual(ledger.remaining(self.account()), Decimal("6.0"))
        self.assertEqual(log.filters[0]["account"], "acc-1")
        self.assertEqual(log.filters[0]["attempted_at"], [">=", datetime(2026, 5, 1)])

    def test_usage_in_another_currency_closes_the_budget(self):
        self.read_usage([usage_row(cost="1", currency="EUR")])
        self.assertEqual(ledger.remaining(self.account()), Decimal(0))

    def test_usage_with_unknown_cost_and_no_reservation_closes_the_budget(self):
        self.read_usage([usage_row(cost_known=False)])
        self.assertEqual(ledger.remaining(self.account()), Decimal(0))


class UserRequestLimitTests(LedgerRuleTests):
    def test_default_limit_is_thirty_requests_a_minute(self):
        counted = self.count_requests(29)
        self.assertTrue(ledger.site_quota("user@example.com"))
        own_last_minute = {"user": "user@example.com", "attempted_at": [">=", MINUTE_AGO]}
        self.assertEqual(counted, [("PLT AI Usage Log", own_last_minute)])
        self.count_requests(30)
        self.assertFalse(ledger.site_quota("user@example.com"))

    def test_configured_limit_replaces_the_default(self):
        self.count_requests(1, limit=2)
        self.assertTrue(ledger.site_quota("user@example.com"))
        self.count_requests(2, limit=2)
        self.assertFalse(ledger.site_quota("user@example.com"))

    def test_limit_that_is_not_a_whole_number_closes_the_gateway(self):
        for limit in ("30", 30.0, True):
            with self.subTest(limit=limit):
                self.count_requests(0, limit=limit)
                self.assertFalse(ledger.site_quota("user@example.com"))


class ApiLimitTests(LedgerRuleTests):
    def api(self, requests_per_minute=0, tokens_per_minute=0):
        return SimpleNamespace(
            name="api-1", requests_per_minute=requests_per_minute, tokens_per_minute=tokens_per_minute
        )

    def test_api_without_limits_is_open_and_reads_no_usage(self):
        log = self.read_usage([usage_row()])
        self.assertTrue(ledger.api_quota(self.api(), 10**9))
        self.assertEqual(log.filters, [])

    def test_request_limit_counts_the_requests_of_the_last_minute(self):
        log = self.read_usage([usage_row()])
        self.assertTrue(ledger.api_quota(self.api(requests_per_minute=2), 0))
        self.assertEqual(log.filters, [{"api": "api-1", "attempted_at": [">=", MINUTE_AGO]}])
        self.read_usage([usage_row(), usage_row()])
        self.assertFalse(ledger.api_quota(self.api(requests_per_minute=2), 0))

    def test_request_larger_than_the_token_limit_is_refused_before_reading_usage(self):
        log = self.read_usage()
        self.assertFalse(ledger.api_quota(self.api(tokens_per_minute=1000), 1001))
        self.assertEqual(log.filters, [])

    def test_token_limit_adds_known_usage_and_open_reservations(self):
        known = usage_row(input_tokens=300, output_tokens=200)
        reserved = usage_row("pending", usage_known=False, reserved_tokens=200)
        self.read_usage([known])
        self.assertTrue(ledger.api_quota(self.api(tokens_per_minute=1000), 400))
        self.read_usage([known, reserved])
        self.assertFalse(ledger.api_quota(self.api(tokens_per_minute=1000), 400))

    def test_usage_with_unknown_tokens_and_no_reservation_closes_the_api(self):
        self.read_usage([usage_row("pending", usage_known=False)])
        self.assertFalse(ledger.api_quota(self.api(tokens_per_minute=1000), 1))

    def test_failed_attempts_that_cannot_be_billed_use_no_tokens(self):
        self.read_usage([usage_row("authentication", input_tokens=5000, output_tokens=5000)])
        self.assertTrue(ledger.api_quota(self.api(tokens_per_minute=1000), 400))


if __name__ == "__main__":
    unittest.main()
