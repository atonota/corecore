"""Validate help responses against the published consumer contract (AJA-1038)."""

# ruff: noqa: RUF001 (Turkish sample notes use the dotless i)
import os
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from platform_core.shell.help_content import (
	resolve_component_help,
	resolve_release_notes,
	resolve_route_help,
)
from platform_core.shell.test_help_content import resolve, topic
from platform_core.shell.test_help_links import LINKS, component

ROOT = Path(__file__).resolve().parents[4]
CONTRACT = Path(os.environ.get("PLT_HELP_TEST_OPENAPI", ROOT / "contracts/platform_core-help.openapi.yaml"))


class HelpContractTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.contract = yaml.safe_load(CONTRACT.read_text())

	def validate_response(self, method, answer):
		schema = self.contract["paths"][f"/platform_core.api.help.{method}"]["get"]["responses"]["200"][
			"content"
		]["application/json"]["schema"]
		Draft202012Validator({"components": self.contract["components"], **schema}).validate(
			{"message": answer}
		)

	def test_field_topic_description_none_and_unavailable_match_contract(self):
		for answer in (
			resolve([topic("tenant", "Tenant", **LINKS)]),
			resolve([]),
			resolve([], description=""),
			resolve([], readable=False),
			resolve([], support_url="/support/new"),
			resolve([], description="", support_url="https://support.example.test/new"),
		):
			self.validate_response(
				"get_field_help", {"doctype": "Sales Invoice", "fieldname": "due_date", **answer}
			)

	def test_component_topic_and_empty_result_match_contract(self):
		for topics in ([component("tenant", **LINKS)], []):
			answer = resolve_component_help(
				component_id="invoice-editor", topics=topics, language="tr", versions={}, roles=[]
			)
			self.validate_response("get_component_help", answer)

	def test_route_topic_and_generic_answer_match_contract(self):
		page = topic("page", "Tenant", target_type="Route", route_pattern="/app/sales-invoice/:name", **LINKS)
		for topics, support_url in (([page], None), ([], "/support/new"), ([], None)):
			answer = resolve_route_help(
				route="/app/sales-invoice/SINV-0001",
				topics=topics,
				language="tr",
				versions={},
				roles=[],
				support_url=support_url,
			)
			self.validate_response("get_route_help", answer)

	def test_release_notes_with_and_without_fallback_match_contract(self):
		notes = [
			{"name": "RN-1", "version": "1.1.0", "language": "tr", "content": "Yeni yardım paneli."},
			{"name": "RN-2", "version": "1.2.0", "language": "en-GB", "content": "Saved views."},
		]
		for rows in (notes, []):
			answer = resolve_release_notes(notes=rows, language="tr", limit=10)
			self.validate_response("get_release_notes", {"language": "tr", "notes": answer})
