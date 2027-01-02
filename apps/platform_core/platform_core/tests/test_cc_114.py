# SPDX-License-Identifier: MIT
"""CC-114: constrain Select field AI suggestions and write proposals to the defined option list.

Each case runs in its own isolated cc-114 sandbox (distinct site, user, DocType, option codes,
records, configuration and logs). The permitted "open" code case (CC-114-A) and the invented
option code case (CC-114-B) share no state and are exercised through the product entry points
`platform_core.sdk` and `platform_core.api.ai.mcp`.
"""

from __future__ import annotations

import json
import typing
import unittest

from platform_core.tests.cc_114_sandbox import (
	LABEL_CLOSED,
	LABEL_DRAFT,
	LABEL_OPEN,
	LABEL_PUBLISHED,
	CC114Sandbox,
	FakeDocument,
	FakeField,
	FakeMeta,
	FixedOptionSuggester,
)
from platform_core.tests.cc_114_stand_ins import (
	FIXED_INSTANT,
	PACKAGE,
	REAL_FRAPPE,
	ai_api,
	ai_proposals,
	ai_store,
	field_rules,
	frappe_mod,
	genui_mod,
	sdk_mod,
)

__all__ = [
	"CC114Sandbox",
	"FIXED_INSTANT",
	"FakeDocument",
	"FakeField",
	"FakeMeta",
	"FixedOptionSuggester",
	"LABEL_CLOSED",
	"LABEL_DRAFT",
	"LABEL_OPEN",
	"LABEL_PUBLISHED",
	"PACKAGE",
	"REAL_FRAPPE",
	"TestCC114InventedOptionCode",
	"TestCC114PermittedOpenCode",
	"TestCC114ServiceRules",
	"ai_api",
	"ai_proposals",
	"ai_store",
	"field_rules",
	"frappe_mod",
	"genui_mod",
	"sdk_mod",
]


class TestCC114PermittedOpenCode(unittest.TestCase):
	"""CC-114-A: a permitted 'open' option code is accepted and shown with its own localized label."""

	DOCTYPE = "CC114 Permitted Select Sample"
	RECORD = "CC114-A-001"
	VERSION = "2026-12-25 07:30:00"
	RAW_NOTE_MARKER = "CC114-A-PRIVATE-NOTE-4410"

	def _build_sandbox(self) -> CC114Sandbox:
		meta = FakeMeta(
			self.DOCTYPE,
			[
				FakeField("summary", "Data", label="Summary", description="Short summary."),
				FakeField(
					"ticket_state",
					"Select",
					label="Ticket State",
					description="Current workflow option.",
					options="open\nclosed",
				),
			],
		)
		return CC114Sandbox(
			site="cc114-a.localhost",
			user="cc114-a@example.test",
			meta=meta,
			translations={
				("open", self.DOCTYPE): LABEL_OPEN,
				("closed", self.DOCTYPE): LABEL_CLOSED,
			},
			records=[
				{
					"name": self.RECORD,
					"modified": self.VERSION,
					"summary": self.RAW_NOTE_MARKER,
					"ticket_state": "closed",
				}
			],
			site_config={"sdk_ai_fields": {self.DOCTYPE: ["ticket_state"]}},
		)

	def test_cc_114_a_permitted_open_code_is_shown_with_its_own_label(self):
		sandbox = self._build_sandbox()
		record = sandbox.documents[self.RECORD]
		suggester = FixedOptionSuggester("open")
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)

		expected_choices = [
			{"value": "open", "label": LABEL_OPEN},
			{"value": "closed", "label": LABEL_CLOSED},
		]

		nodes = sandbox.run_in_site(lambda: sdk_mod.schema(record))
		by_field = {node["field"]: node for node in nodes}
		self.assertEqual(by_field["ticket_state"]["mode"], "suggest")
		self.assertEqual(by_field["ticket_state"]["choices"], expected_choices)

		genui_controls = sandbox.run_in_site(
			lambda: genui_mod.components(record, [{"field": "ticket_state", "type": "select"}])
		)
		self.assertEqual(
			genui_controls,
			[
				{
					"field": "ticket_state",
					"type": "select",
					"editable": True,
					"mode": "suggest",
					"choices": expected_choices,
				}
			],
		)

		suggested_preview = sandbox.run_in_site(
			lambda: sdk_mod.suggest_option(record, "ticket_state", self.VERSION, service=service)
		)
		self.assertEqual(
			suggested_preview,
			{
				"type": "option-preview",
				"field": "ticket_state",
				"option": "open",
				"label": LABEL_OPEN,
				"choices": expected_choices,
				"version": self.VERSION,
			},
		)
		self.assertEqual(len(suggester.calls), 1)
		self.assertEqual(suggester.calls[0]["option_codes"], ("open", "closed"))

		direct_preview = sandbox.run_in_site(
			lambda: sdk_mod.preview(record, {"field": "ticket_state", "option": "open"}, self.VERSION)
		)
		self.assertEqual(direct_preview, suggested_preview)

		proposal_reply = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": self.DOCTYPE, "name": self.RECORD, "data": {"ticket_state": "open"}},
		)
		self.assertFalse(proposal_reply["isError"], proposal_reply)
		proposal_body = proposal_reply["structuredContent"]
		self.assertEqual(proposal_body["status"], "approval_required")
		self.assertEqual(
			proposal_body["preview"]["changes"],
			[{"fieldname": "ticket_state", "label": "Ticket State", "old": "closed", "new": "open"}],
		)
		self.assertEqual(
			proposal_body["preview"]["details"]["options"]["ticket_state"],
			{"code": "open", "label": LABEL_OPEN},
		)

		# Out-of-scope guardrails: the suggestion never mutates the record and logs carry no raw text.
		self.assertFalse(record.saved)
		self.assertEqual(record.get("ticket_state"), "closed")
		serialized_logs = json.dumps([sandbox.action_logs, sandbox.error_logs, sandbox.warning_logs])
		self.assertNotIn(self.RAW_NOTE_MARKER, serialized_logs)


class TestCC114InventedOptionCode(unittest.TestCase):
	"""CC-114-B: an invented option code is refused and adds no new option to the defined list."""

	DOCTYPE = "CC114 Invented Select Sample"
	CHILD_DOCTYPE = "CC114 Invented Child Row"
	RECORD = "CC114-B-001"
	VERSION = "2026-12-25 07:40:00"
	INVENTED_CODE = "invented_stage_9941"

	def _build_sandbox(self) -> CC114Sandbox:
		child_meta = FakeMeta(
			self.CHILD_DOCTYPE,
			[
				FakeField(
					"row_stage",
					"Select",
					label="Row Stage",
					description="Child row workflow stage.",
					options="draft\npublished",
				)
			],
			istable=True,
		)
		meta = FakeMeta(
			self.DOCTYPE,
			[
				FakeField("headline", "Data", label="Headline", description="Short headline."),
				FakeField(
					"stage",
					"Select",
					label="Stage",
					description="Defined workflow stage.",
					options="draft\npublished",
				),
				FakeField(
					"steps",
					"Table",
					label="Steps",
					description="Child workflow rows.",
					options=self.CHILD_DOCTYPE,
				),
			],
		)
		return CC114Sandbox(
			site="cc114-b.localhost",
			user="cc114-b@example.test",
			meta=meta,
			extra_metas=(child_meta,),
			translations={
				("draft", self.DOCTYPE): LABEL_DRAFT,
				("published", self.DOCTYPE): LABEL_PUBLISHED,
			},
			records=[
				{
					"name": self.RECORD,
					"modified": self.VERSION,
					"headline": "CC114-B-RECORD-HEADLINE-8820",
					"stage": "draft",
					"steps": [],
				}
			],
			site_config={"sdk_ai_fields": {self.DOCTYPE: ["stage"]}},
		)

	def test_cc_114_b_invented_option_code_is_rejected_without_adding_options(self):
		sandbox = self._build_sandbox()
		record = sandbox.documents[self.RECORD]
		stage_field = sandbox.meta.get_field("stage")
		suggester = FixedOptionSuggester(self.INVENTED_CODE)
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)
		defined_choices = [
			{"value": "draft", "label": LABEL_DRAFT},
			{"value": "published", "label": LABEL_PUBLISHED},
		]

		with self.assertRaises(field_rules.InvalidSelectOptionError) as suggested_error:
			sandbox.run_in_site(
				lambda: sdk_mod.suggest_option(record, "stage", self.VERSION, service=service)
			)
		self.assertNotIn(self.INVENTED_CODE, str(suggested_error.exception))

		with self.assertRaises(field_rules.InvalidSelectOptionError) as preview_error:
			sandbox.run_in_site(
				lambda: sdk_mod.preview(
					record, {"field": "stage", "option": self.INVENTED_CODE}, self.VERSION
				)
			)
		self.assertNotIn(self.INVENTED_CODE, str(preview_error.exception))

		# GenUI rejects any attempt by the model to attach custom options or values to a select control.
		for malformed_component in (
			{"field": "stage", "type": "select", "choices": [{"value": self.INVENTED_CODE}]},
			{"field": "stage", "type": "select", "options": f"draft\npublished\n{self.INVENTED_CODE}"},
			{"field": "stage", "type": "text"},
		):
			with self.subTest(component=malformed_component), self.assertRaises(ValueError):
				sandbox.run_in_site(lambda comp=malformed_component: genui_mod.components(record, [comp]))

		denied_update = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": self.DOCTYPE, "name": self.RECORD, "data": {"stage": self.INVENTED_CODE}},
		)
		self.assertTrue(denied_update["isError"], denied_update)
		self.assertEqual(denied_update["structuredContent"]["error"]["code"], "invalid_arguments")
		self.assertNotIn(self.INVENTED_CODE, json.dumps(denied_update))

		denied_create = sandbox.call_mcp_tool(
			"plt_create_document",
			{"doctype": self.DOCTYPE, "data": {"headline": "Sample", "stage": self.INVENTED_CODE}},
		)
		self.assertTrue(denied_create["isError"], denied_create)
		self.assertEqual(denied_create["structuredContent"]["error"]["code"], "invalid_arguments")

		denied_child_row = sandbox.call_mcp_tool(
			"plt_update_document",
			{
				"doctype": self.DOCTYPE,
				"name": self.RECORD,
				"data": {"steps": [{"row_stage": self.INVENTED_CODE}]},
			},
		)
		self.assertTrue(denied_child_row["isError"], denied_child_row)
		self.assertEqual(denied_child_row["structuredContent"]["error"]["code"], "invalid_arguments")

		# No new option was added to the defined list, no proposal opened, and the record is untouched.
		self.assertEqual(stage_field.options, "draft\npublished")
		after_nodes = sandbox.run_in_site(lambda: sdk_mod.schema(record))
		stage_node = next(node for node in after_nodes if node["field"] == "stage")
		self.assertEqual(stage_node["choices"], defined_choices)

		schema_reply = sandbox.call_mcp_tool("plt_get_doctype_schema", {"doctype": self.DOCTYPE})
		self.assertFalse(schema_reply["isError"], schema_reply)
		mcp_stage = next(
			entry for entry in schema_reply["structuredContent"]["fields"] if entry["fieldname"] == "stage"
		)
		self.assertEqual(mcp_stage["options"], "draft\npublished")

		self.assertEqual(sandbox.proposals, {})
		self.assertFalse(record.saved)
		self.assertEqual(record.get("stage"), "draft")
		serialized_logs = json.dumps([sandbox.action_logs, sandbox.error_logs, sandbox.warning_logs])
		self.assertNotIn(self.INVENTED_CODE, serialized_logs)
		self.assertNotIn("CC114-B-RECORD-HEADLINE-8820", serialized_logs)


class TestCC114ServiceRules(unittest.TestCase):
	"""Constructor injection, live option refresh, permission gating and no-model fallback."""

	def test_constructor_validates_injected_collaborators(self):
		catalog = field_rules.SelectOptionCatalog()
		policy_service = field_rules.field_policy_service()
		with self.assertRaises(TypeError):
			field_rules.SelectOptionCatalog(meta_reader="not-callable")
		with self.assertRaises(TypeError):
			field_rules.SelectOptionCatalog(translator="not-callable")
		with self.assertRaises(TypeError):
			field_rules.GatewayOptionSuggester(route_reader="not-callable")
		with self.assertRaises(TypeError):
			field_rules.GatewayOptionSuggester(gateway_caller="not-callable")
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(None, policy_service)
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(catalog, None)
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(catalog, policy_service, suggester=object())

	def test_reads_updated_option_codes_at_runtime_without_stale_cache(self):
		doctype = "CC114 Dynamic Select Sample"
		priority_field = FakeField("priority", "Select", label="Priority", options="low\nhigh")
		meta = FakeMeta(doctype, [priority_field])
		sandbox = CC114Sandbox(
			site="cc114-dynamic.localhost",
			user="cc114-dynamic@example.test",
			meta=meta,
			translations={("low", doctype): "Low", ("high", doctype): "High", ("urgent", doctype): "Urgent"},
			records=[{"name": "CC114-DYN-1", "modified": "v1", "priority": "low"}],
			site_config={"sdk_ai_fields": {doctype: ["priority"]}},
		)
		record = sandbox.documents["CC114-DYN-1"]
		with self.assertRaises(field_rules.InvalidSelectOptionError):
			sandbox.run_in_site(
				lambda: sdk_mod.preview(record, {"field": "priority", "option": "urgent"}, "v1")
			)

		# A Property Setter updates the Select field's defined options on the server.
		priority_field.options = "low\nhigh\nurgent"
		refreshed = sandbox.run_in_site(
			lambda: sdk_mod.preview(record, {"field": "priority", "option": "urgent"}, "v1")
		)
		self.assertEqual((refreshed["option"], refreshed["label"]), ("urgent", "Urgent"))

	def test_permission_denial_sends_nothing_to_model_and_no_model_returns_manual_schema(self):
		doctype = "CC114 Guarded Select Sample"
		meta = FakeMeta(
			doctype,
			[FakeField("channel", "Select", label="Channel", options="email\nphone")],
		)
		suggester = FixedOptionSuggester("email")
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)

		read_only_sandbox = CC114Sandbox(
			site="cc114-denied.localhost",
			user="cc114-denied@example.test",
			meta=meta,
			records=[{"name": "CC114-G-1", "modified": "v1", "channel": "email"}],
			site_config={"sdk_ai_fields": {doctype: ["channel"]}},
			can_write=False,
		)
		with self.assertRaises(PermissionError):
			read_only_sandbox.run_in_site(
				lambda: sdk_mod.suggest_option(
					read_only_sandbox.documents["CC114-G-1"], "channel", "v1", service=service
				)
			)
		self.assertEqual(suggester.calls, [])

		no_model_service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			FixedOptionSuggester("email", configured=False),
		)
		permitted_sandbox = CC114Sandbox(
			site="cc114-nomodel.localhost",
			user="cc114-nomodel@example.test",
			meta=meta,
			translations={("email", doctype): "E-posta", ("phone", doctype): "Telefon"},
			records=[{"name": "CC114-G-2", "modified": "v1", "channel": "email"}],
			site_config={"sdk_ai_fields": {doctype: ["channel"]}},
		)
		fallback = permitted_sandbox.run_in_site(
			lambda: sdk_mod.suggest_option(
				permitted_sandbox.documents["CC114-G-2"], "channel", "v1", service=no_model_service
			)
		)
		self.assertEqual(
			fallback,
			{
				"type": "field",
				"field": "channel",
				"editable": True,
				"mode": "manual",
				"choices": [
					{"value": "email", "label": "E-posta"},
					{"value": "phone", "label": "Telefon"},
				],
			},
		)

	def test_gateway_option_suggester_parses_structured_reply_and_enforces_enum(self):
		captured_calls: list[tuple[str, list[dict[str, str]], dict[str, typing.Any]]] = []

		def fake_gateway(route: str, messages: list[dict[str, str]], schema: dict[str, typing.Any]):
			captured_calls.append((route, messages, schema))
			return {"text": '{"option": "open"}'}

		suggester = field_rules.GatewayOptionSuggester(
			route_reader=lambda: "select-route",
			gateway_caller=fake_gateway,
		)
		self.assertTrue(suggester.is_configured())
		candidate = suggester.suggest("CC114 Ticket", "ticket_state", ("open", "closed"), "Customer asked")
		self.assertEqual(candidate, "open")
		self.assertEqual(len(captured_calls), 1)
		route_used, _messages, reply_schema = captured_calls[0]
		self.assertEqual(route_used, "select-route")
		self.assertEqual(reply_schema["properties"]["option"]["enum"], ["open", "closed"])

		unconfigured = field_rules.GatewayOptionSuggester(
			route_reader=lambda: None,
			gateway_caller=fake_gateway,
		)
		self.assertFalse(unconfigured.is_configured())
		self.assertIsNone(unconfigured.suggest("CC114 Ticket", "ticket_state", ("open", "closed")))

		for broken_reply in ({}, {"text": "   "}, {"text": "{bad"}, {"text": '{"extra": "open"}'}):
			bad_suggester = field_rules.GatewayOptionSuggester(
				route_reader=lambda: "select-route",
				gateway_caller=lambda *_a, reply_payload=broken_reply: reply_payload,
			)
			with self.subTest(reply=broken_reply), self.assertRaises(field_rules.InvalidSelectOptionError):
				bad_suggester.suggest("CC114 Ticket", "ticket_state", ("open", "closed"))


if __name__ == "__main__":
	unittest.main()
