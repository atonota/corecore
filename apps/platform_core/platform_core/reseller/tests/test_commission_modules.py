# SPDX-License-Identifier: MIT
"""Module layout tests of the reseller commission code (CC-P500).

`commissions.py` was one 1172-line file. Each part must stay within 999 lines, and every public
name must still be importable from `platform_core.reseller.commissions`.
The tests read the source files with `ast`, so they run without Frappe.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

RESELLER_DIR = Path(__file__).resolve().parents[1]
MAX_LINES = 999
FACADE = RESELLER_DIR / "commissions.py"
PARTS = (
	RESELLER_DIR / "commission_model.py",
	RESELLER_DIR / "commission_stores.py",
)
# Names that callers, hooks and tests use from `platform_core.reseller.commissions`.
PUBLIC_NAMES = (
	"CENT",
	"ENTRY_DOCTYPE",
	"LINK_DOCTYPE",
	"MAX_NOTE_LENGTH",
	"MAX_PAGE_LENGTH",
	"MAX_START_OFFSET",
	"MAX_TEXT_LENGTH",
	"PLATFORM_OPERATOR_ROLE",
	"RATE_DOCTYPE",
	"RESELLER_ADMIN_ROLE",
	"SEED_FILE",
	"TRANSLATION_CONTEXT",
	"CommissionEntry",
	"CommissionEntryNotFoundError",
	"CommissionEntryStore",
	"CommissionRateNotConfiguredError",
	"CommissionRateSetting",
	"CommissionRateStore",
	"CommissionValidationError",
	"CustomerLinkStore",
	"DatabaseCommissionEntryStore",
	"DatabaseCommissionRateStore",
	"DatabaseCustomerLinkStore",
	"FrappeResellerCallContext",
	"InMemoryCommissionEntryStore",
	"InMemoryCommissionRateStore",
	"InMemoryCustomerLinkStore",
	"InvalidPaginationError",
	"ResellerAccessDeniedError",
	"ResellerCallContext",
	"ResellerCommissionError",
	"ResellerCommissionService",
	"StaticResellerCallContext",
	"default_commission_service",
	"ensure_commission_rates",
	"list_commissions_endpoint",
	"load_seed_commission_rates",
	"record_invoice_refund_endpoint",
	"record_paid_invoice_endpoint",
	"set_commission_rate_endpoint",
)


def bound_names(path: Path) -> set[str]:
	names: set[str] = set()
	for node in ast.parse(path.read_text(encoding="utf-8")).body:
		if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
			names.add(node.name)
		elif isinstance(node, ast.Assign):
			names.update(target.id for target in node.targets if isinstance(target, ast.Name))
		elif isinstance(node, ast.ImportFrom):
			names.update(alias.asname or alias.name for alias in node.names)
	return names


class TestCommissionModuleLayout(unittest.TestCase):
	def test_facade_and_parts_stay_within_the_line_limit(self) -> None:
		for path in (FACADE, *PARTS):
			with self.subTest(path=path.name):
				self.assertTrue(path.is_file(), f"{path.name} is missing")
				line_count = len(path.read_text(encoding="utf-8").splitlines())
				self.assertLessEqual(line_count, MAX_LINES)

	def test_facade_still_exposes_every_public_name(self) -> None:
		missing = sorted(set(PUBLIC_NAMES) - bound_names(FACADE))
		self.assertEqual(missing, [])


if __name__ == "__main__":
	unittest.main()
