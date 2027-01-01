# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-118: a field proposal shows its source.

Expected behaviour comes from task CC-118:

- CC-118-A: the model proposes a field value and cites a readable sample record. The preview
  shows the proposal with the right source: the server's own label and link of that record.
- CC-118-B: the model cites a made-up record. No link to it is published. The proposal is
  refused and the answer does not repeat the made-up name, label or address.

The allowed source ids are the records the user may read. The server matches every cited id
against them and builds each label and link itself. The model never supplies a link.

Each case builds its own cc-118 sandbox with its own site, DocType, records and action log.
The call goes through the real MCP entry point `platform_core.api.ai.mcp`, like CC-107.
Without a Frappe bench the CC-107 stand-ins supply only the framework boundary.
"""

import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

# The CC-107 module installs the framework stand-ins before it loads the product modules.
from platform_core.tests.test_cc_107 import (
	REAL_FRAPPE,
	CC107Sandbox,
	FakeField,
	FakeMeta,
	field_rules,
	frappe_mod,
)

TARGET = "CC118-001"
SOURCE = "CC118-SOURCE"
SOURCE_TITLE = "Okunabilir örnek belge"
FAKE_NAME = "CC118-MADE-UP"
FAKE_LABEL = "Uydurulmuş belge atfı"
FAKE_LINK = "https://cc118-fake.example.test/belge"
STORED_NOTE = "CC118 private stored note"
PROPOSED_NOTE = "Teslim süresi 14 gün olarak güncellendi."


def _sandbox(case: str) -> CC107Sandbox:
	"""One isolated cc-118 arena. Nothing is shared between the cases."""
	meta = FakeMeta(
		f"CC118 Source Sample {case}",
		[
			FakeField("title", "Data", label="Title", description="Record title."),
			FakeField("note", "Small Text", label="Note", description="Editable note."),
		],
		module=f"CC118 Sandbox {case}",
	)
	return CC107Sandbox(
		site=f"cc118-{case.lower()}.localhost",
		user=f"cc118-{case.lower()}@example.test",
		meta=meta,
		records=[
			{"name": TARGET, "title": "CC118 target", "note": STORED_NOTE},
			{"name": SOURCE, "title": SOURCE_TITLE, "note": "CC118 source body"},
		],
	)


def _propose(sandbox: CC107Sandbox, sources: list) -> dict:
	# The framework flags hold the message switch. The stand-in framework has no flags.
	flags = (
		nullcontext()
		if REAL_FRAPPE
		else patch.object(frappe_mod, "flags", SimpleNamespace(mute_messages=False), create=True)
	)
	with flags:
		return sandbox.call_mcp_tool(
			"plt_update_document",
			{
				"doctype": sandbox.meta.name,
				"name": TARGET,
				"data": {"note": PROPOSED_NOTE},
				"sources": sources,
			},
		)


def _expected_link(sandbox: CC107Sandbox, name: str) -> str:
	slug = sandbox.meta.name.lower().replace(" ", "-")
	return f"/app/{slug}/{name}"


class TestCC118SuggestionSource(unittest.TestCase):
	def assert_refused_without_trace(self, sandbox: CC107Sandbox, reply: dict, *hidden: str) -> None:
		self.assertTrue(reply["isError"], reply)
		self.assertEqual(reply["structuredContent"]["error"]["code"], "source_not_verified")
		self.assertEqual(sandbox.proposals, {})
		self.assertFalse(sandbox.documents[TARGET].saved)
		serialized = json.dumps(reply, ensure_ascii=False)
		logs = json.dumps(sandbox.action_logs, ensure_ascii=False)
		for text in (*hidden, PROPOSED_NOTE, "/app/"):
			self.assertNotIn(text, serialized)
			self.assertNotIn(text, logs)

	def test_cc_118_a_readable_sample_record_is_shown_as_source(self):
		"""CC-118-A: the proposal carries the right source of a readable sample record."""
		sandbox = _sandbox("A")

		reply = _propose(sandbox, [{"field": "note", "doctype": sandbox.meta.name, "name": SOURCE}])

		self.assertFalse(reply["isError"], reply)
		body = reply["structuredContent"]
		self.assertEqual(body["status"], "approval_required")
		changes = {change["fieldname"]: change for change in body["preview"]["changes"]}
		self.assertEqual(changes["note"]["new"], PROPOSED_NOTE)
		self.assertEqual(
			changes["note"]["sources"],
			[
				{
					"doctype": sandbox.meta.name,
					"name": SOURCE,
					"label": SOURCE_TITLE,
					"link": _expected_link(sandbox, SOURCE),
				}
			],
		)
		# A proposal only opens a proposal. The model cannot change the record.
		self.assertFalse(sandbox.documents[TARGET].saved)
		self.assertEqual(sandbox.documents[TARGET].get("note"), STORED_NOTE)
		self.assertEqual(len(sandbox.proposals), 1)
		# Raw record values never reach the action log.
		logs = json.dumps(sandbox.action_logs, ensure_ascii=False)
		for text in (STORED_NOTE, PROPOSED_NOTE, SOURCE_TITLE):
			self.assertNotIn(text, logs)

	def test_cc_118_a_matching_label_from_the_model_is_accepted(self):
		sandbox = _sandbox("Label")

		reply = _propose(
			sandbox,
			[{"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, "label": SOURCE_TITLE}],
		)

		self.assertFalse(reply["isError"], reply)
		change = reply["structuredContent"]["preview"]["changes"][0]
		self.assertEqual(change["sources"][0]["label"], SOURCE_TITLE)

	def test_cc_118_b_made_up_record_publishes_no_link(self):
		"""CC-118-B: a made-up record is refused. Its name and label are not published."""
		sandbox = _sandbox("B")

		reply = _propose(
			sandbox,
			[{"field": "note", "doctype": sandbox.meta.name, "name": FAKE_NAME, "label": FAKE_LABEL}],
		)

		self.assert_refused_without_trace(sandbox, reply, FAKE_NAME, FAKE_LABEL)

	def test_cc_118_b_link_from_the_model_is_never_published(self):
		sandbox = _sandbox("Link")

		reply = _propose(
			sandbox,
			[{"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, "link": FAKE_LINK}],
		)

		self.assert_refused_without_trace(sandbox, reply, FAKE_LINK)

	def test_cc_118_b_wrong_label_on_a_real_record_is_refused(self):
		sandbox = _sandbox("WrongLabel")

		reply = _propose(
			sandbox,
			[{"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, "label": FAKE_LABEL}],
		)

		self.assert_refused_without_trace(sandbox, reply, FAKE_LABEL)

	def test_cc_118_b_unknown_doctype_and_unproposed_field_are_refused(self):
		for case, source in (
			("Doctype", {"field": "note", "doctype": "CC118 Missing Type", "name": SOURCE}),
			("Field", {"field": "title", "doctype": None, "name": SOURCE}),
		):
			with self.subTest(case=case):
				sandbox = _sandbox(case)
				source = {**source, "doctype": source["doctype"] or sandbox.meta.name}
				reply = _propose(sandbox, [source])
				self.assert_refused_without_trace(sandbox, reply, "CC118 Missing Type")


SHORT_REASON = "Kaynak belgedeki teslim süresi 14 gün."
HIDDEN_THOUGHT = "CC-P486 hidden model thought"


class TestCCP486SourceReason(unittest.TestCase):
	"""CC-P486: a verified source shows the short reason of the model. Nothing else is shown.

	- CC-P486-A: a readable source with a short plain reason shows that reason next to the
	  server's own label and link.
	- CC-P486-B: a reason on a source the user may not read, a record of another company, or
	  model reasoning in any other shape refuses the proposal and is never repeated.
	"""

	def _refused(self, sandbox: CC107Sandbox, reply: dict, *hidden: str) -> None:
		TestCC118SuggestionSource.assert_refused_without_trace(self, sandbox, reply, *hidden)

	def test_cc_p486_a_short_reason_is_shown_with_its_verified_source(self):
		sandbox = _sandbox("ReasonA")
		cited = {"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, "reason": SHORT_REASON}

		reply = _propose(sandbox, [cited])

		self.assertFalse(reply["isError"], reply)
		source = reply["structuredContent"]["preview"]["changes"][0]["sources"][0]
		self.assertEqual(source["reason"], SHORT_REASON)
		self.assertEqual(source["label"], SOURCE_TITLE)
		self.assertEqual(source["link"], _expected_link(sandbox, SOURCE))
		# The reason is shown to the human only. It never reaches the record or the action log.
		self.assertFalse(sandbox.documents[TARGET].saved)
		self.assertNotIn(SHORT_REASON, json.dumps(sandbox.action_logs, ensure_ascii=False))

	def test_cc_p486_b_reason_on_a_source_the_role_may_not_read_is_not_shown(self):
		sandbox = _sandbox("ReasonRole")
		cited = {"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, "reason": SHORT_REASON}

		with patch.object(field_rules, "_may_read_record", lambda doctype, record: False):
			reply = _propose(sandbox, [cited])

		self._refused(sandbox, reply, SHORT_REASON, SOURCE_TITLE)

	def test_cc_p486_b_reason_on_a_record_of_another_company_is_not_shown(self):
		own, other = _sandbox("ReasonCompanyA"), _sandbox("ReasonCompanyB")
		other.documents["CC118-OTHER-COMPANY"] = other.documents.pop(SOURCE)
		cited = {
			"field": "note",
			"doctype": own.meta.name,
			"name": "CC118-OTHER-COMPANY",
			"reason": SHORT_REASON,
		}

		reply = _propose(own, [cited])

		self._refused(own, reply, SHORT_REASON, "CC118-OTHER-COMPANY")

	def test_cc_p486_b_model_reasoning_is_never_returned(self):
		for case, extra in (
			("Reasoning", {"reasoning": HIDDEN_THOUGHT}),
			("Thinking", {"thinking": HIDDEN_THOUGHT}),
			("Long", {"reason": f"{HIDDEN_THOUGHT} " * 20}),
			("Lines", {"reason": f"{SHORT_REASON}\n{HIDDEN_THOUGHT}"}),
			("Link", {"reason": f"{HIDDEN_THOUGHT} {FAKE_LINK}"}),
			("Type", {"reason": {"text": HIDDEN_THOUGHT}}),
			("Blank", {"reason": "   "}),
		):
			with self.subTest(case=case):
				sandbox = _sandbox(f"Reason{case}")
				cited = {"field": "note", "doctype": sandbox.meta.name, "name": SOURCE, **extra}
				reply = _propose(sandbox, [cited])
				self._refused(sandbox, reply, HIDDEN_THOUGHT, FAKE_LINK)


class TestCC118SourceVerifier(unittest.TestCase):
	"""The verifier takes its record reader and permission check through the constructor."""

	def setUp(self):
		self.meta = FakeMeta(
			"CC118 Verifier Sample",
			[FakeField("title", "Data", label="Title"), FakeField("note", "Small Text")],
		)
		self.records = {SOURCE: {"name": SOURCE, "title": SOURCE_TITLE}}

	def _verifier(self, *, may_read: bool = True):
		return field_rules.SuggestionSourceVerifier(
			meta_reader=lambda doctype: self.meta,
			record_reader=lambda doctype, name: self.records.get(name),
			read_permission=lambda doctype, name: may_read,
			readable_fields=lambda meta: {"title", "note"},
		)

	def test_record_the_user_may_not_read_is_refused_like_a_missing_one(self):
		cited = [{"field": "note", "doctype": self.meta.name, "name": SOURCE}]
		with self.assertRaises(field_rules.ToolDenied) as denied:
			self._verifier(may_read=False).verify({"note"}, cited)
		self.assertEqual(denied.exception.code, "source_not_verified")
		self.assertNotIn(SOURCE, str(denied.exception))

	def test_no_sources_gives_no_attribution(self):
		self.assertEqual(self._verifier().verify({"note"}, None), {})
		self.assertEqual(self._verifier().verify({"note"}, []), {})

	def test_duplicate_citations_are_shown_once(self):
		cited = [{"field": "note", "doctype": self.meta.name, "name": SOURCE}] * 2
		verified = self._verifier().verify({"note"}, cited)
		self.assertEqual(len(verified["note"]), 1)

	def test_malformed_and_too_many_citations_are_refused(self):
		too_many = [
			{"field": "note", "doctype": self.meta.name, "name": f"{SOURCE}-{index}"}
			for index in range(field_rules.MAX_SUGGESTION_SOURCES + 1)
		]
		for cited in ("text", [42], [{"field": "note"}], too_many):
			with self.subTest(cited=str(cited)[:40]), self.assertRaises(field_rules.ToolDenied):
				self._verifier().verify({"note"}, cited)

	def test_personal_title_falls_back_to_the_record_name(self):
		meta = FakeMeta("CC118 Personal Sample", [FakeField("tckn", "Data"), FakeField("note", "Small Text")])
		self.records = {SOURCE: {"name": SOURCE, "tckn": "10000000146"}}
		verifier = field_rules.SuggestionSourceVerifier(
			meta_reader=lambda doctype: meta,
			record_reader=lambda doctype, name: self.records.get(name),
			read_permission=lambda doctype, name: True,
			readable_fields=lambda meta: {"tckn", "note"},
		)
		verified = verifier.verify({"note"}, [{"field": "note", "doctype": meta.name, "name": SOURCE}])
		self.assertEqual(verified["note"][0]["label"], SOURCE)


if __name__ == "__main__":
	unittest.main()
