# SPDX-License-Identifier: MIT
"""AI-09 (CC-P484): the MCP endpoint checks the input and output schema of a registered AI tool.

Expected behaviour comes from task CC-P484 (AI-09):

- A: a call of an existing tool with input or output outside its published schema is refused.
- B: a valid sample call runs and its result fits the published `outputSchema`.

The call goes through the real MCP entry point `platform_core.api.ai.mcp`, like CC-107 and CC-112.
Each case builds its own ai_09 sandbox with its own site, user, DocType, record and action log.
Two sandboxes stand for two separate companies. No production data and no network are used.
"""

import json
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_107 import CC107Sandbox, FakeField, FakeMeta, frappe_mod, schema_check
from platform_core.tests.test_cc_112 import ShellNumberReaderCase

TOOL = "plt_get_document"
RECORD = "AI09-001"
STORED_NOTE = "AI09 sample stored note"


def _sandbox(company: str) -> CC107Sandbox:
	"""One isolated ai_09 company. Nothing is shared between the cases."""
	meta = FakeMeta(
		f"AI09 Sample {company}",
		[
			FakeField("title", "Data", description="Title of the sample."),
			FakeField("note", "Small Text", description="Free note of the sample."),
		],
		module=f"AI09 Sandbox {company}",
	)
	return CC107Sandbox(
		site=f"ai09-{company.lower()}.localhost",
		user=f"ai09-{company.lower()}@example.test",
		meta=meta,
		records=[{"name": RECORD, "title": f"Card {company}", "note": STORED_NOTE}],
	)


def _published_output_schema() -> dict:
	from platform_core.ai.tools import results

	return results.schema_for(TOOL, "read")


def _broken_get_document(doctype: str, name: str) -> dict:
	"""A read tool that breaks its own output schema: no provenance and a text document."""
	return {"document": f"{doctype} {name} {STORED_NOTE}", "truncated": "no"}


class TestAi09ToolSchemas(ShellNumberReaderCase):
	def call(self, sandbox: CC107Sandbox, arguments: dict) -> dict:
		return sandbox.call_mcp_tool(TOOL, arguments)

	def assert_denied(self, sandbox: CC107Sandbox, reply: dict, code: str) -> None:
		self.assertTrue(reply["isError"], reply)
		self.assertEqual(reply["structuredContent"]["error"]["code"], code, reply)
		self.assertNotIn(STORED_NOTE, json.dumps(reply, ensure_ascii=False))
		last = sandbox.action_logs[-1]
		self.assertEqual((last["decision"], last["deny_reason"], last["tool"]), ("denied", code, TOOL))
		self.assertNotIn(STORED_NOTE, json.dumps(sandbox.action_logs, ensure_ascii=False, default=str))

	def test_ai_09_a_input_outside_the_schema_is_refused(self):
		"""A: unknown and missing arguments are refused before the tool runs."""
		sandbox = _sandbox("A")
		with patch("platform_core.ai.tools.read.get_document", side_effect=AssertionError("tool ran")):
			unknown = self.call(sandbox, {"doctype": sandbox.meta.name, "name": RECORD, "sql": "x"})
			self.assert_denied(sandbox, unknown, "invalid_arguments")
			missing = self.call(sandbox, {"doctype": sandbox.meta.name})
			self.assert_denied(sandbox, missing, "invalid_arguments")

	def test_ai_09_a_output_outside_the_schema_is_refused(self):
		"""A: a result that breaks the published `outputSchema` does not reach the client."""
		sandbox = _sandbox("A")
		with patch("platform_core.ai.tools.read.get_document", _broken_get_document):
			reply = self.call(sandbox, {"doctype": sandbox.meta.name, "name": RECORD})

		self.assert_denied(sandbox, reply, "invalid_tool_output")
		self.assertEqual(
			reply["structuredContent"]["error"]["message"], "The tool returned an invalid output."
		)

	def test_ai_09_b_valid_sample_runs_in_two_companies(self):
		"""B: the valid call works, fits the schema and reads only its own company's record."""
		first, second = _sandbox("A"), _sandbox("B")

		first_reply = self.call(first, {"doctype": first.meta.name, "name": RECORD})
		second_reply = self.call(second, {"doctype": second.meta.name, "name": RECORD})

		for sandbox, reply in ((first, first_reply), (second, second_reply)):
			self.assertFalse(reply["isError"], reply)
			body = reply["structuredContent"]
			self.assertEqual(schema_check.problems(body, _published_output_schema(), "output"), [])
			self.assertEqual(body["document"]["title"], sandbox.documents[RECORD].get("title"))
			self.assertEqual(body["site"], sandbox.site)
			self.assertEqual(sandbox.action_logs[-1]["decision"], "allowed")
		# The first company cannot read the record of the second one through the same tool.
		crossed = self.call(first, {"doctype": second.meta.name, "name": RECORD})
		self.assertTrue(crossed["isError"], crossed)
		self.assertEqual(crossed["structuredContent"]["error"]["code"], "unknown_doctype", crossed)
		self.assertNotIn("Card B", json.dumps(crossed, ensure_ascii=False))

	def test_ai_09_role_without_read_permission_gets_no_output(self):
		"""A user whose role may not read the record is refused. No output leaves the tool."""
		sandbox = _sandbox("A")
		refuse = patch.object(
			sandbox.documents[RECORD], "check_permission", side_effect=frappe_mod.PermissionError("no role")
		)
		with refuse:
			reply = sandbox.call_mcp_tool(TOOL, {"doctype": sandbox.meta.name, "name": RECORD})

		self.assert_denied(sandbox, reply, "permission")


if __name__ == "__main__":
	unittest.main()
