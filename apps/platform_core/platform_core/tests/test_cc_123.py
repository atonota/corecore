# SPDX-License-Identifier: MIT
"""CC-123: bind a reference suggestion to one child table cell.

Expected behaviour comes from task CC-123:

- The row and the column are fixed by identity: the row `name` and the child field name.
  The row position (`idx`) is never used to find the target.
- The returned suggestion is matched with the current row on the server.
- CC-123-A ("two rows swap places"): the suggestion follows the right cell.
- CC-123-B ("deleted target row"): no value is written to another row.
- Out of scope guardrails: raw record text is never written to logs, and a model suggestion never
  changes a record directly.

Each case builds its own isolated cc-123 company site and calls the SDK product entry points
`platform_core.sdk.suggest_cell_reference` and `platform_core.sdk.preview`. Only the Frappe
boundary and the model gateway call are represented by test doubles.
"""

from __future__ import annotations

import json
import logging
import unittest
from unittest.mock import Mock

from platform_core.tests.test_cc_115 import CC115CompanySite, _make_field, _SandboxMeta


class _ChildSandboxMeta(_SandboxMeta):
	"""Child table meta that follows Frappe 16: no permitted fields without a parent DocType.

	Frappe 16 `Meta.get_permitted_fieldnames` returns an empty list for a child table when
	`parenttype` is empty (frappe/model/meta.py, `if self.istable and not parenttype`).
	"""

	def get_permitted_fieldnames(self, parenttype=None, permission_type: str = "read") -> list[str]:
		if not parenttype:
			return []
		return super().get_permitted_fieldnames(parenttype=parenttype, permission_type=permission_type)


class _SandboxRow:
	"""One in-memory child table row. The row `name` is its identity, `idx` is only its position."""

	def __init__(self, doctype: str, name: str, idx: int, parenttype: str, parentfield: str, **values):
		self.doctype = doctype
		self.name = name
		self.idx = idx
		self.parenttype = parenttype
		self.parentfield = parentfield
		for key, entry in values.items():
			setattr(self, key, entry)

	def get(self, key: str, default=None):
		return getattr(self, key, default)


class _CC123Arena:
	"""Build one isolated cc-123 site with a parent DocType, a child table and a target DocType."""

	def __init__(self, *, site_name: str, user: str, prefix: str, route: str):
		self.user = user
		self.parent_doctype = f"{prefix} Purchase Request"
		self.child_doctype = f"{prefix} Request Line"
		self.target_doctype = f"{prefix} Item"
		self.route = route
		self.site = CC115CompanySite(
			site_name=site_name,
			session_user=user,
			site_config={
				"sdk_ai_fields": {self.parent_doctype: ["lines.item"]},
				"ai_reference_suggestion_route": route,
			},
		)
		self.site.register_doctype(
			_SandboxMeta(self.target_doctype, [_make_field("title", "Data")]),
			readers=(user,),
		)
		self.site.register_doctype(
			_ChildSandboxMeta(
				self.child_doctype,
				[
					_make_field("description", "Data"),
					_make_field("item", "Link", options=self.target_doctype),
					_make_field("buyer_email", "Data", options="Email"),
					_make_field("source_kind", "Link", options="DocType"),
					_make_field("source_record", "Dynamic Link", options="source_kind"),
				],
				title_field=None,
				istable=True,
			)
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.parent_doctype,
				[
					_make_field("subject", "Data"),
					_make_field("lines", "Table", options=self.child_doctype),
				],
				title_field="subject",
			),
			readers=(user,),
			writers=(user,),
		)

	def add_item(self, record_id: str, title: str) -> None:
		self.site.add_record(self.target_doctype, record_id, readers=(self.user,), title=title)

	def add_request(self, record_id: str, rows: list[tuple[str, str]]):
		doc = self.site.add_record(
			self.parent_doctype,
			record_id,
			readers=(self.user,),
			writers=(self.user,),
			subject="Atolye malzeme talebi",
		)
		doc.lines = [
			_SandboxRow(
				self.child_doctype,
				row_name,
				position,
				self.parent_doctype,
				"lines",
				description=description,
				item="",
				buyer_email="alici@example.test",
				source_kind=self.target_doctype,
				source_record="",
			)
			for position, (row_name, description) in enumerate(rows, start=1)
		]
		return doc


def _swap_first_two_rows(doc) -> None:
	doc.lines = [doc.lines[1], doc.lines[0], *doc.lines[2:]]
	for position, row in enumerate(doc.lines, start=1):
		row.idx = position


class TestCC123ATwoRowsSwapPlaces(unittest.TestCase):
	"""CC-123-A: isolated cc-123 arena where two rows swap places during the model call."""

	USER = "cc123a.buyer@example.test"
	FIRST_ROW = "cc123a-row-bolt"
	SECOND_ROW = "cc123a-row-nut"
	BOLT_ITEM = "CC123A-ITM-BOLT"
	NUT_ITEM = "CC123A-ITM-NUT"

	def setUp(self):
		self.arena = _CC123Arena(
			site_name="cc123-a.localhost", user=self.USER, prefix="CC123A", route="cc123-a-route"
		)
		self.arena.add_item(self.BOLT_ITEM, "Celik civata M8")
		self.arena.add_item(self.NUT_ITEM, "Celik somun M8")
		self.request_doc = self.arena.add_request(
			"CC123A-REQ-001",
			[(self.FIRST_ROW, "Civata M8 kutu"), (self.SECOND_ROW, "Somun M8 kutu")],
		)
		self.site = self.arena.site
		self.sdk, _fields = self.site.activate(self)

	def test_cc_123_a_two_rows_swap_places_suggestion_follows_the_right_cell(self):
		def swap_during_model_call(_route, _messages, _schema):
			_swap_first_two_rows(self.request_doc)
			return json.dumps({"record": self.NUT_ITEM})

		self.site.gateway_choice = swap_during_model_call

		with self.assertNoLogs(level=logging.DEBUG):
			suggestion = self.sdk.suggest_cell_reference(
				self.request_doc, "lines", self.SECOND_ROW, "item"
			)

		# The suggestion stays on the nut row by identity and reports its current position.
		self.assertEqual(suggestion["type"], "cell-reference-suggestion")
		self.assertEqual(suggestion["table"], "lines")
		self.assertEqual(suggestion["row"], self.SECOND_ROW)
		self.assertEqual(suggestion["idx"], 1)
		self.assertEqual(suggestion["field"], "item")
		self.assertEqual(suggestion["target"], self.arena.target_doctype)
		self.assertEqual(suggestion["record"], self.NUT_ITEM)
		self.assertEqual(suggestion["candidates"], [self.BOLT_ITEM, self.NUT_ITEM])
		self.assertTrue(suggestion["approval_required"])
		self.assertEqual(suggestion["version"], self.request_doc.modified)

		# Only the target row's context left for the model; personal data stayed on the server.
		self.assertEqual(len(self.site.gateway_calls), 1)
		outbound = json.dumps(self.site.gateway_calls[0], ensure_ascii=False)
		self.assertIn("Somun M8 kutu", outbound)
		self.assertNotIn("Civata M8 kutu", outbound)
		self.assertNotIn("alici@example.test", outbound)

		# The suggestion never writes a cell. Both rows keep their values.
		self.assertEqual([row.item for row in self.request_doc.lines], ["", ""])
		self.request_doc.save.assert_not_called()

		# The preview finds the cell by row identity, not by the old position 2.
		preview_node = self.sdk.preview(
			self.request_doc,
			{"table": "lines", "row": self.SECOND_ROW, "field": "item", "record": self.NUT_ITEM},
			self.request_doc.modified,
		)
		self.assertEqual(
			preview_node,
			{
				"type": "cell-reference-preview",
				"table": "lines",
				"row": self.SECOND_ROW,
				"idx": 1,
				"field": "item",
				"target": self.arena.target_doctype,
				"record": self.NUT_ITEM,
				"version": self.request_doc.modified,
			},
		)
		self.assertEqual([row.item for row in self.request_doc.lines], ["", ""])
		self.request_doc.save.assert_not_called()
		self.assertEqual(self.site.error_logs, [])

	def test_cc_123_a_dynamic_link_cell_resolves_its_target_from_the_same_row(self):
		self.site.site_config["sdk_ai_fields"] = {self.arena.parent_doctype: ["lines.source_record"]}

		def swap_during_model_call(_route, _messages, _schema):
			_swap_first_two_rows(self.request_doc)
			return json.dumps({"record": self.NUT_ITEM})

		self.site.gateway_choice = swap_during_model_call
		suggestion = self.sdk.suggest_cell_reference(
			self.request_doc, "lines", self.SECOND_ROW, "source_record"
		)

		self.assertEqual(suggestion["target"], self.arena.target_doctype)
		self.assertEqual((suggestion["row"], suggestion["idx"]), (self.SECOND_ROW, 1))
		self.assertEqual(suggestion["record"], self.NUT_ITEM)
		self.assertEqual([row.source_record for row in self.request_doc.lines], ["", ""])

	def test_cc_123_a_row_type_change_during_model_call_drops_the_suggestion(self):
		self.site.site_config["sdk_ai_fields"] = {self.arena.parent_doctype: ["lines.source_record"]}

		def retype_during_model_call(_route, _messages, _schema):
			self.request_doc.lines[1].source_kind = ""
			return json.dumps({"record": self.NUT_ITEM})

		self.site.gateway_choice = retype_during_model_call
		suggestion = self.sdk.suggest_cell_reference(
			self.request_doc, "lines", self.SECOND_ROW, "source_record"
		)
		self.assertIsNone(suggestion["record"])

	def test_cc_123_a_cell_outside_the_allow_list_sends_nothing_to_the_model(self):
		self.site.site_config["sdk_ai_fields"] = {self.arena.parent_doctype: ["item"]}
		with self.assertRaises(PermissionError):
			self.sdk.suggest_cell_reference(self.request_doc, "lines", self.SECOND_ROW, "item")
		with self.assertRaises(PermissionError):
			self.sdk.preview(
				self.request_doc,
				{"table": "lines", "row": self.SECOND_ROW, "field": "item", "record": self.NUT_ITEM},
				self.request_doc.modified,
			)
		self.assertEqual(self.site.gateway_calls, [])

	def test_cc_123_a_preview_refuses_a_foreign_record_and_a_changed_version(self):
		cell_reply = {"table": "lines", "row": self.SECOND_ROW, "field": "item", "record": "CC123A-ITM-FOREIGN"}
		with self.assertRaises(PermissionError) as denied:
			self.sdk.preview(self.request_doc, cell_reply, self.request_doc.modified)
		self.assertNotIn("CC123A-ITM-FOREIGN", str(denied.exception))
		with self.assertRaises(ValueError):
			self.sdk.preview(self.request_doc, {**cell_reply, "record": self.NUT_ITEM}, "2026-01-01 00:00:00")
		self.assertEqual([row.item for row in self.request_doc.lines], ["", ""])

	def test_cc_123_a_personal_child_field_is_closed(self):
		self.site.site_config["sdk_ai_fields"] = {self.arena.parent_doctype: ["lines.buyer_email"]}
		with self.assertRaises(PermissionError):
			self.sdk.suggest_cell_reference(
				self.request_doc, "lines", self.SECOND_ROW, "buyer_email"
			)
		self.assertEqual(self.site.gateway_calls, [])

	def test_cc_123_a_lost_write_permission_sends_nothing_to_the_model(self):
		self.site.record_writers[(self.arena.parent_doctype, self.request_doc.name)].clear()
		with self.assertRaises(PermissionError):
			self.sdk.suggest_cell_reference(self.request_doc, "lines", self.SECOND_ROW, "item")
		self.assertEqual(self.site.gateway_calls, [])


class TestCC123BDeletedTargetRow(unittest.TestCase):
	"""CC-123-B: isolated cc-123 arena where the target row is deleted."""

	USER = "cc123b.buyer@example.test"
	KEPT_ROW = "cc123b-row-cable"
	DELETED_ROW = "cc123b-row-plug"
	CABLE_ITEM = "CC123B-ITM-CABLE"
	PLUG_ITEM = "CC123B-ITM-PLUG"

	def setUp(self):
		self.arena = _CC123Arena(
			site_name="cc123-b.localhost", user=self.USER, prefix="CC123B", route="cc123-b-route"
		)
		self.arena.add_item(self.CABLE_ITEM, "Bakir kablo 2.5 mm")
		self.arena.add_item(self.PLUG_ITEM, "Topraklı fis")
		self.request_doc = self.arena.add_request(
			"CC123B-REQ-001",
			[(self.KEPT_ROW, "Kablo 50 metre"), (self.DELETED_ROW, "Fis 10 adet")],
		)
		self.site = self.arena.site
		self.sdk, _fields = self.site.activate(self)

	def _delete_target_row(self) -> None:
		self.request_doc.lines = [row for row in self.request_doc.lines if row.name != self.DELETED_ROW]
		for position, row in enumerate(self.request_doc.lines, start=1):
			row.idx = position

	def test_cc_123_b_row_deleted_during_model_call_writes_no_other_row(self):
		def delete_during_model_call(_route, _messages, _schema):
			self._delete_target_row()
			return json.dumps({"record": self.PLUG_ITEM})

		self.site.gateway_choice = delete_during_model_call

		with self.assertNoLogs(level=logging.DEBUG):
			with self.assertRaises(LookupError) as missing:
				self.sdk.suggest_cell_reference(self.request_doc, "lines", self.DELETED_ROW, "item")

		self.assertNotIn(self.PLUG_ITEM, str(missing.exception))
		self.assertEqual(len(self.site.gateway_calls), 1)
		# The remaining row now has position 2's old neighbour, yet it keeps its own empty value.
		self.assertEqual([(row.name, row.item) for row in self.request_doc.lines], [(self.KEPT_ROW, "")])
		self.request_doc.save.assert_not_called()

		# A preview of the old suggestion is refused and is never moved to the remaining row.
		with self.assertRaises(LookupError):
			self.sdk.preview(
				self.request_doc,
				{"table": "lines", "row": self.DELETED_ROW, "field": "item", "record": self.PLUG_ITEM},
				self.request_doc.modified,
			)
		self.assertEqual([(row.name, row.item) for row in self.request_doc.lines], [(self.KEPT_ROW, "")])
		self.request_doc.save.assert_not_called()
		self.assertEqual(self.site.error_logs, [])

	def test_cc_123_b_row_deleted_before_the_request_calls_no_model(self):
		self._delete_target_row()
		self.site.gateway_choice = Mock(side_effect=AssertionError("The model must not run"))

		with self.assertRaises(LookupError):
			self.sdk.suggest_cell_reference(self.request_doc, "lines", self.DELETED_ROW, "item")

		self.assertEqual(self.site.gateway_calls, [])
		self.assertEqual([(row.name, row.item) for row in self.request_doc.lines], [(self.KEPT_ROW, "")])
		self.request_doc.save.assert_not_called()

	def test_cc_123_b_position_is_not_an_identity(self):
		# Asking by the row position instead of the row name finds no row.
		with self.assertRaises(LookupError):
			self.sdk.suggest_cell_reference(self.request_doc, "lines", "2", "item")
		self.assertEqual(self.site.gateway_calls, [])


if __name__ == "__main__":
	unittest.main()
