# SPDX-License-Identifier: MIT
"""G-156: route selection and failure policy of the model gateway, without a site."""

import importlib.util
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
ROUTING = ROOT / "apps" / "platform_core" / "platform_core" / "model_gateway" / "routing.py"
NOW = 1000.0


def load_routing():
    spec = importlib.util.spec_from_file_location("gateway_routing_under_test", ROUTING)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {spec.name: module}):
        spec.loader.exec_module(module)
    return module


routing = load_routing()


def account(name, **fields):
    return routing.Candidate(api=name, model="model-a", **fields)


def names(entries, **options):
    return [entry.api for entry in routing.candidates(entries, now=NOW, **options)]


class RouteSelectionTests(unittest.TestCase):
    def test_priority_mode_orders_by_priority_and_skips_disabled_accounts(self):
        entries = [account("third", priority=3), account("off", enabled=False), account("first", priority=1)]
        self.assertEqual(names(entries), ["first", "third"])

    def test_account_in_cooldown_is_skipped_until_the_cooldown_ends(self):
        entries = [account("waiting", cooldown_until=NOW + 1), account("ready", cooldown_until=NOW)]
        self.assertEqual(names(entries), ["ready"])

    def test_account_needs_every_required_capability(self):
        entries = [
            account("vision", capabilities=frozenset({"vision", "tools"})),
            account("plain", capabilities=frozenset({"tools"})),
        ]
        self.assertEqual(names(entries, required=frozenset({"vision"})), ["vision"])

    def test_budget_rule_keeps_accounts_that_can_cover_the_request_cost(self):
        entries = [
            account("unlimited"),
            account("empty", cost=Decimal("1"), remaining_budget=Decimal("0")),
            account("unknown-cost", remaining_budget=Decimal("5")),
            account("too-expensive", cost=Decimal("6"), remaining_budget=Decimal("5")),
            account("exact", cost=Decimal("5"), remaining_budget=Decimal("5")),
        ]
        self.assertEqual(names(entries), ["unlimited", "exact"])

    def test_cost_mode_orders_by_cost_then_priority_and_puts_unknown_cost_last(self):
        entries = [
            account("unknown"),
            account("dear", cost=Decimal("3")),
            account("cheap-second", cost=Decimal("1"), priority=2),
            account("cheap-first", cost=Decimal("1"), priority=1),
        ]
        self.assertEqual(names(entries, mode="cost"), ["cheap-first", "cheap-second", "dear", "unknown"])

    def test_weighted_mode_skips_zero_weight_and_repeats_for_the_same_seed(self):
        entries = [account("a", weight=5), account("b", weight=1), account("zero", weight=0)]
        first_order = names(entries, mode="weighted", seed=7)
        self.assertEqual(sorted(first_order), ["a", "b"])
        self.assertEqual(names(entries, mode="weighted", seed=7), first_order)

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            routing.candidates([account("a")], now=NOW, mode="fastest")


class FailurePolicyTests(unittest.TestCase):
    def decide(self, code):
        return routing.on_failure(account("a"), code, now=NOW, cooldown_seconds=60)

    def test_authentication_failure_disables_the_account_and_tries_the_next(self):
        decision = self.decide("authentication")
        self.assertFalse(decision.candidate.enabled)
        self.assertTrue(decision.try_next)

    def test_temporary_failures_start_a_cooldown_and_try_the_next(self):
        for code in ("rate_limit", "upstream", "timeout", "connect_failed"):
            with self.subTest(code=code):
                decision = self.decide(code)
                self.assertEqual(decision.candidate.cooldown_until, NOW + 60)
                self.assertTrue(decision.candidate.enabled)
                self.assertTrue(decision.try_next)

    def test_forbidden_keeps_the_account_and_tries_the_next(self):
        decision = self.decide("forbidden")
        self.assertEqual(decision.candidate, account("a"))
        self.assertTrue(decision.try_next)

    def test_other_failures_keep_the_account_and_stop(self):
        decision = self.decide("invalid_request")
        self.assertEqual(decision.candidate, account("a"))
        self.assertFalse(decision.try_next)

    def test_account_in_cooldown_after_a_rate_limit_is_not_selected(self):
        limited = self.decide("rate_limit").candidate
        self.assertEqual(names([limited, account("other", priority=9)]), ["other"])


if __name__ == "__main__":
    unittest.main()
