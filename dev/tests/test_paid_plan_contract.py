"""The paid plan contract does not repeat plan prices (G-166, AJA-2866).

`identity/atonota_login/atonota_login/policy/plans.json` is the only place with prices.
The server reads that file. A second copy of a price in the API contract would go stale
when only the plan file changes. So the contract names the file and gives no amount.
"""

import json
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
CONTRACT = BACKEND / "contracts" / "platform_core-identity.openapi.yaml"
PLAN_FILE = BACKEND / "identity" / "atonota_login" / "atonota_login" / "policy" / "plans.json"
PAID_PLAN_PATH = "  /platform_core.api.atonota_login.open_paid_plan:\n"


def paid_plan_section() -> str:
    """The contract text of the `open_paid_plan` endpoint, up to the next path or top-level key."""
    contract = CONTRACT.read_text(encoding="utf-8")
    start = contract.index(PAID_PLAN_PATH)
    following = re.search(r"^(?:  /|\S)", contract[start + len(PAID_PLAN_PATH):], flags=re.MULTILINE)
    end = start + len(PAID_PLAN_PATH) + following.start() if following else len(contract)
    return contract[start:end]


class PaidPlanContractPriceTests(unittest.TestCase):
    def test_contract_names_the_plan_file_as_the_price_source(self):
        self.assertIn("atonota_login/policy/plans.json", paid_plan_section())

    def test_contract_lists_every_plan_of_the_plan_file(self):
        section = paid_plan_section()
        for plan in json.loads(PLAN_FILE.read_text(encoding="utf-8"))["plans"]:
            with self.subTest(plan=plan["id"]):
                self.assertIn(f"`{plan['id']}`", section)

    def test_contract_does_not_repeat_a_price_amount(self):
        section = paid_plan_section()
        plan_file = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
        priced = [plan for plan in plan_file["plans"] if plan["monthlyUsd"] is not None]
        self.assertTrue(priced, "plans.json has no priced plan, so this test would check nothing")
        # A bare number is not checked: 400 is also an HTTP status in this section.
        # An amount is a number next to the currency code or the dollar sign.
        currency = re.escape(plan_file["currency"])
        amount = re.compile(rf"\d[\d.,]*\s*{currency}\b|\b{currency}\s*\d|\$\s*\d")
        for line in section.splitlines():
            with self.subTest(line=line.strip()):
                self.assertIsNone(amount.search(line), "the contract repeats a plan price")


class PaidPlanContractConflictTests(unittest.TestCase):
    def test_contract_names_both_409_reasons(self):
        # The endpoint answers 409 for two reasons. A client must tell them apart (ProPR review of PR 63).
        section = paid_plan_section()
        conflict = section[section.index('        "409":'):]
        for exc_type in ("BillingNotConnected", "PendingWrites"):
            with self.subTest(exc_type=exc_type):
                self.assertIn(f"`{exc_type}`", conflict)


if __name__ == "__main__":
    unittest.main()
