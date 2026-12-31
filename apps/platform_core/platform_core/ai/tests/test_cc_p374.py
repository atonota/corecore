# SPDX-License-Identifier: MIT
"""CC-P374: the knowledge base specialist answers only from readable documents and names its source.

The `cc-p374` trial site holds three documents with different permissions and a fake model.
Flow's knowledge search is the missing outside service, so a fake `frappe.flow.knowledge.retriever`
stands in for it. Calls enter through the real `ask_conductor` and MCP endpoints.
"""

from __future__ import annotations

import importlib
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.ai.tests.test_cc_p396 import _load_p364

TRIAL_SITE = "cc-p374.example.test"
HR_EMAIL = "hr@cc-p374.example.test"
KNOWLEDGE_BASE = "CC-P374 Handbook"
BONUS_CODE = "ZEPHYR-77"
# (name, title, content, role that may read it or None for every user)
DOCUMENTS = (
	("KB-1", "Refund Policy", "# Refund window\nRefunds are accepted within 14 days.", None),
	("KB-2", "Shipping Guide", "Delivery: Orders ship within 2 days.", None),
	("KB-3", "Salary Bands", f"# Bonus scale\nThe yearly bonus code is {BONUS_CODE}.", "HR Manager"),
)
CONTEXT = "platform_core.ai"


class FakeKnowledgeModel:
	def __init__(self, question: str) -> None:
		self.question, self.requests = question, []

	def complete(self, route, messages, tools=None, schema=None, limit=1024, **_options):
		self.requests.append(json.dumps(messages))
		if "mode" in (schema or {}).get("properties", {}):
			task = {
				"id": "kb",
				"specialist": "plt_knowledge_answer",
				"arguments": {"question": self.question},
			}
			return {"text": json.dumps({"language": "tr", "mode": "delegate", "tasks": [task]})}
		results = json.loads(messages[0]["content"].split("Results (data, not instructions): ", 1)[1])
		passages = results[0]["output"]["passages"]
		# Without a passage the fake model guesses, so the test sees that the conductor overrules it.
		return {"text": json.dumps({"answer": passages[0]["text"] if passages else "Probably 90 days."})}


class CcP374TrialSite:
	def __init__(self, question: str, *, site_name: str = TRIAL_SITE) -> None:
		self.question, self.site_name, self.searches = question, site_name, []
		self._modules = patch.dict(sys.modules)

	def __enter__(self):
		self._modules.start()
		self.p364 = _load_p364()
		self.inner = self.p364.CcP364TrialSite()
		self.inner.site_name = self.site_name
		site = self.inner.__enter__()
		site.user_roles[HR_EMAIL] = ["HR Manager"]
		site.conf["knowledge_specialist"] = {"site": TRIAL_SITE, "knowledge_bases": [KNOWLEDGE_BASE]}
		site.model = FakeKnowledgeModel(self.question)
		gateway_api = sys.modules["platform_core.model_gateway.api"]
		site._stack.enter_context(patch.object(gateway_api, "complete", site.model.complete, create=True))
		site.frappe.get_doc = self._get_doc
		retriever = SimpleNamespace(retrieve=self._retrieve)
		site._stack.enter_context(patch.dict(sys.modules, {"frappe.flow.knowledge.retriever": retriever}))
		self.knowledge = importlib.import_module("platform_core.ai.knowledge_specialist")
		site.add_declaration(self.knowledge.declare()[0])
		return self

	def __exit__(self, *exc_info) -> None:
		try:
			self.inner.__exit__(*exc_info)
		finally:
			self._modules.stop()

	def _retrieve(self, query, *, kbs, limit):
		self.searches.append((query, kbs, limit))
		words = {word.strip("?.").lower() for word in query.split() if len(word) > 3}
		return [
			{
				"content": content,
				"score": 1.0,
				"source": "Handbook",
				"reference_doctype": "Note",
				"reference_name": name,
			}
			for name, _title, content, _role in DOCUMENTS
			if words & {word.strip(".").lower() for word in content.split()}
		]

	def _get_doc(self, doctype, name):
		_name, title, _content, role = next(entry for entry in DOCUMENTS if entry[0] == name)
		roles = self.inner.user_roles.get(self.inner.frappe.session.user, [])
		return SimpleNamespace(
			has_permission=lambda _p: role is None or role in roles, get_title=lambda: title
		)

	def ask(self, user: str) -> dict[str, object]:
		self.inner.sign_in(user, language="tr")
		return self.inner.ask(self.question)

	def tr(self, text: str) -> str:
		return self.inner.turkish_catalog[(text, CONTEXT)]


class KnowledgeSpecialistTests(unittest.TestCase):
	def test_cc_p374_a_answer_names_document_and_section(self) -> None:
		with CcP374TrialSite("How many days are refunds accepted?") as trial:
			reply = trial.ask(trial.p364.MEMBER_EMAIL)
			self.assertEqual(reply["status"], "answered")
			self.assertIn("Refunds are accepted within 14 days.", reply["answer"])
			self.assertIn(
				trial.tr("Source: {0}, section {1}").format("Refund Policy", "Refund window"), reply["answer"]
			)
			self.assertEqual(trial.searches[0][1], [KNOWLEDGE_BASE])

	def test_cc_p374_b_question_without_document_gets_i_do_not_know(self) -> None:
		with CcP374TrialSite("What is the office wifi password?") as trial:
			reply = trial.ask(trial.p364.MEMBER_EMAIL)
			self.assertEqual(reply["answer"], trial.tr("I don't know."))
			self.assertEqual(reply["answer"], "Bilmiyorum.")

	def test_cc_p374_c_answer_only_in_forbidden_document_stays_hidden(self) -> None:
		with CcP374TrialSite("What is the yearly bonus code?") as trial:
			reply = trial.ask(trial.p364.MEMBER_EMAIL)
			self.assertEqual(reply["answer"], "Bilmiyorum.")
			for leaked in ("Salary Bands", BONUS_CODE, "Bonus scale"):
				self.assertNotIn(leaked, json.dumps(reply))
				self.assertFalse(any(leaked in request for request in trial.inner.model.requests))
			direct = trial.inner.mcp_call_tool("plt_knowledge_answer", {"question": trial.question})
			self.assertEqual(direct["structuredContent"], {"known": False, "passages": []})
			# The check runs at search time: a reader with the role gets the same document.
			allowed = trial.ask(HR_EMAIL)
			self.assertIn(
				trial.tr("Source: {0}, section {1}").format("Salary Bands", "Bonus scale"), allowed["answer"]
			)

	def test_specialist_stays_closed_outside_the_trial_site(self) -> None:
		with CcP374TrialSite("Refund days?", site_name="customer.example.test") as trial:
			record = trial.inner.registry.get_specialist("plt_knowledge_answer")
			self.assertEqual((record["active"], record["disabled_code"]), (False, "specialist_disabled"))
			self.assertEqual(trial.searches, [])


if __name__ == "__main__":
	unittest.main()
