# SPDX-License-Identifier: MIT
"""CC-112: a number proposal is checked against the field's precision.

Expected behaviour comes from task CC-112:

- CC-112-A: a field keeps two decimal places and the proposal is "12,50". The preview returns
  the exact draft "12.50".
- CC-112-B: the same field gets "12,555". The proposal is refused. The value is not rounded.

Each case builds its own cc-112 sandbox with its own site, DocType, record and action log.
The call goes through the real MCP entry point `platform_core.api.ai.mcp`, like CC-107.
Without a Frappe bench the CC-107 stand-ins supply only the framework boundary.
"""

import json
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

# The CC-107 module installs the framework stand-ins before it loads the product modules.
from platform_core.tests.test_cc_107 import REAL_FRAPPE, CC107Sandbox, FakeField, FakeMeta, field_rules

RECORD = "CC112-001"
STORED_PRICE = 9.75
STORED_NOTE = "CC112 private stored note"


def _price_field(precision="2"):
	field = FakeField("unit_price", "Currency", label="Unit Price", description="Editable price.")
	field.precision = precision
	return field


def _sandbox(case: str) -> CC107Sandbox:
	"""One isolated cc-112 arena. Nothing is shared between the cases."""
	meta = FakeMeta(
		f"CC112 Price Sample {case}",
		[
			FakeField("summary", "Data", label="Summary", description="Editable text."),
			_price_field(),
			FakeField("quantity", "Int", label="Quantity", description="Editable count."),
		],
		module=f"CC112 Sandbox {case}",
	)
	return CC107Sandbox(
		site=f"cc112-{case.lower()}.localhost",
		user=f"cc112-{case.lower()}@example.test",
		meta=meta,
		records=[{"name": RECORD, "summary": STORED_NOTE, "unit_price": STORED_PRICE, "quantity": 2}],
	)


def _propose(sandbox: CC107Sandbox, proposed_values: dict) -> dict:
	return sandbox.call_mcp_tool(
		"plt_update_document", {"doctype": sandbox.meta.name, "name": RECORD, "data": proposed_values}
	)


class ShellNumberReaderCase(unittest.TestCase):
	"""Gives every case the shell number reader of CC-155."""

	def setUp(self):
		if REAL_FRAPPE:
			return
		# Without a bench the shell API cannot load the desk bootstrap. The real number reader
		# of CC-155 stands in its place, behind the same public name.
		from platform_core.shell.session_locale import parse_locale_number

		shell_api = types.ModuleType("platform_core.shell.api")
		shell_api.parse_locale_number = parse_locale_number
		self.enterContext(patch.dict(sys.modules, {"platform_core.shell.api": shell_api}))


class TestCC112NumberPrecision(ShellNumberReaderCase):
	def assert_record_untouched(self, sandbox: CC107Sandbox) -> None:
		stored = sandbox.documents[RECORD]
		self.assertFalse(stored.saved)
		self.assertEqual(stored.get("unit_price"), STORED_PRICE)

	def test_cc_112_a_two_place_value_returns_exact_draft(self):
		"""CC-112-A: "12,50" on a two-place field returns the draft "12.50"."""
		sandbox = _sandbox("A")

		reply = _propose(sandbox, {"unit_price": "12,50", "quantity": 4})

		self.assertFalse(reply["isError"], reply)
		body = reply["structuredContent"]
		self.assertEqual(body["status"], "approval_required")
		changes = {change["fieldname"]: change for change in body["preview"]["changes"]}
		self.assertEqual(changes["unit_price"]["new"], "12.50")
		self.assertEqual(Decimal(changes["unit_price"]["new"]), Decimal("12.50"))
		self.assertEqual(changes["unit_price"]["old"], STORED_PRICE)
		self.assertEqual(changes["quantity"]["new"], 4)
		# The model proposal only opens a proposal. The stored record stays as it was.
		self.assert_record_untouched(sandbox)
		self.assertEqual(len(sandbox.proposals), 1)
		self.assertNotIn(STORED_NOTE, json.dumps(sandbox.action_logs))

	def test_cc_112_b_three_place_value_is_not_rounded(self):
		"""CC-112-B: "12,555" on a two-place field is refused. It does not become 12.56."""
		sandbox = _sandbox("B")

		reply = _propose(sandbox, {"unit_price": "12,555"})

		self.assertTrue(reply["isError"], reply)
		self.assertEqual(reply["structuredContent"]["error"]["code"], "invalid_arguments")
		serialized = json.dumps(reply, ensure_ascii=False)
		self.assertNotIn("12.56", serialized)
		self.assertNotIn("12,56", serialized)
		self.assertEqual(sandbox.proposals, {})
		self.assert_record_untouched(sandbox)
		# The raw value never reaches the action log.
		serialized_logs = json.dumps(sandbox.action_logs, ensure_ascii=False)
		self.assertNotIn("12,555", serialized_logs)
		self.assertNotIn("12.555", serialized_logs)
		self.assertNotIn(STORED_NOTE, serialized_logs)

	def test_json_float_with_too_many_places_is_refused(self):
		sandbox = _sandbox("Float")

		reply = _propose(sandbox, {"unit_price": 12.555})

		self.assertTrue(reply["isError"], reply)
		self.assertEqual(sandbox.proposals, {})
		self.assert_record_untouched(sandbox)

	def test_whole_number_field_refuses_a_fraction(self):
		sandbox = _sandbox("Int")

		reply = _propose(sandbox, {"quantity": 2.5})

		self.assertTrue(reply["isError"], reply)
		self.assertEqual(sandbox.proposals, {})


class TestCC112NumberDraftBuilder(ShellNumberReaderCase):
	def test_builder_takes_its_precision_from_the_constructor(self):
		field = _price_field(precision=None)
		builder = field_rules.NumberDraftBuilder(precision_reader=lambda _field: 3)
		self.assertEqual(builder.build(field, "12,555"), "12.555")
		self.assertEqual(builder.build(field, 12.5), "12.500")
		self.assertEqual(builder.build(field, "12,5000"), "12.500")

	def test_builder_refuses_values_it_cannot_read_exactly(self):
		builder = field_rules.NumberDraftBuilder(precision_reader=lambda _field: 2)
		field = _price_field(precision=None)
		for proposed in ("12.50", "1,2,3", "abc", True, float("nan"), float("inf"), [], "12,505"):
			with self.subTest(proposed=proposed), self.assertRaises(field_rules.ToolDenied):
				builder.build(field, proposed)

	def test_builder_refuses_a_missing_or_invalid_precision(self):
		for precision in (-1, 10, "x", True):
			builder = field_rules.NumberDraftBuilder(precision_reader=lambda _field, p=precision: p)
			with self.subTest(precision=precision), self.assertRaises(field_rules.ToolDenied):
				builder.build(_price_field(precision=None), "12,50")


if __name__ == "__main__":
	unittest.main()
