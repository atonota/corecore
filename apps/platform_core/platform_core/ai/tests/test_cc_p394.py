# SPDX-License-Identifier: MIT
"""CC-P394-A: a described screen becomes an unpublished Studio Page draft that only its owner sees.

The tests call `platform_core.ai.studio_drafts`, the service behind the `draft_screen` endpoint and
the `has_permission` hook of `platform_core.ai.studio_drafts_api`. A fake model and an in-memory
page store stand in for the model gateway and Frappe Studio. The module has no Frappe import:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p394.py -v
"""

import json
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import studio_drafts as drafts

OWNER = "owner@example.test"


class FakeModel:
	def __init__(self, answer):
		self.answer = answer
		self.calls = []

	def __call__(self, messages, schema):
		self.calls.append((messages, schema))
		return {"text": json.dumps(self.answer)}


class FakePages:
	"""In-memory Studio Page store inside the Corecore Studio App."""

	def __init__(self):
		self.pages = {}

	def create_draft(self, title, draft_blocks):
		name = f"page-{len(self.pages) + 1}"
		self.pages[name] = {
			"page_title": title,
			"studio_app": drafts.STUDIO_APP,
			"draft_blocks": draft_blocks,
			"blocks": "[]",
			"published": 0,
			"owner": OWNER,
		}
		return name


ANSWER = {
	"title": "Leave request",
	"components": [
		{"type": "TextBlock", "props": {"text": "<b>İzin'i iste & gönder</b>"}},
		{"type": "TextInput", "props": {"label": "Reason", "placeholder": "Why?"}},
		{"type": "Button", "props": {"label": "Send"}},
	],
}


class DraftScreenTest(unittest.TestCase):
	def setUp(self):
		self.pages = FakePages()
		self.model = FakeModel(ANSWER)
		self.service = drafts.StudioDraftService(pages=self.pages, model=self.model)

	def test_description_becomes_unpublished_draft_of_registered_components(self):
		draft = self.service.draft_screen("A form to ask for leave")
		self.assertEqual(draft, {"page": "page-1", "status": "draft", "published": 0})
		page = self.pages.pages["page-1"]
		self.assertEqual((page["published"], page["blocks"]), (0, "[]"))
		self.assertEqual(page["studio_app"], "corecore")
		root = json.loads(page["draft_blocks"])[0]
		names = [block["componentName"] for block in root["children"]]
		self.assertEqual(names, ["TextBlock", "TextInput", "Button"])
		# Studio prints the props as text (Vue `{{ }}`), so escaping here would show `&#x27;` on the screen.
		self.assertEqual(root["children"][0]["componentProps"]["text"], "<b>İzin'i iste & gönder</b>")
		self.assertEqual(self.model.calls[0][1], drafts.DRAFT_SCHEMA)

	def test_unregistered_component_or_prop_is_refused_and_nothing_is_written(self):
		for component in (
			{"type": "ScriptBlock", "props": {"text": "x"}},
			{"type": "Button", "props": {"label": "Send", "onClick": "alert(1)"}},
			{"type": "TextBlock", "props": {"text": "{{ frappe.session.user }}"}},
		):
			service = drafts.StudioDraftService(
				pages=self.pages, model=FakeModel({"title": "T", "components": [component]})
			)
			with self.assertRaises(drafts.InvalidDraftError):
				service.draft_screen("A screen")
		self.assertEqual(self.pages.pages, {})

	def test_text_that_studio_runs_as_code_is_refused(self):
		# Studio turns a text that parses as a function into one with `new Function`, also in the title.
		for code in (
			"function(){}),(alert(1)),(0",
			"\ufefffunction/**/x(){}),(alert(1)),(0",
			"(function(){})",
			"()=>0),(alert(1)),(0",
			"async x => x",
		):
			for answer in (
				{"title": code, "components": [{"type": "Button", "props": {"label": "Send"}}]},
				{"title": "T", "components": [{"type": "Button", "props": {"label": code}}]},
			):
				with self.subTest(answer=answer), self.assertRaises(drafts.InvalidDraftError):
					drafts.draft_blocks(answer)

	def test_ordinary_text_about_functions_is_kept(self):
		for text in ("(isteğe bağlı) Açıklama", "Job function (required)", "a -> b", "async import"):
			title, _blocks = drafts.draft_blocks(
				{"title": text, "components": [{"type": "Button", "props": {"label": text}}]}
			)
			self.assertEqual(title, text)

	def test_a_title_of_slashes_still_gets_a_name(self):
		self.assertEqual(drafts.page_title("/", "abc123"), "Screen abc123")

	def test_without_model_only_the_ai_step_waits(self):
		service = drafts.StudioDraftService(pages=self.pages, model=None)
		with self.assertRaises(drafts.ModelUnavailableError):
			service.draft_screen("A form to ask for leave")
		self.assertEqual(self.pages.pages, {})
		# Manual drafting in Studio goes on: the visibility rule does not depend on the model.
		draft = {"studio_app": drafts.STUDIO_APP, "published": 0, "owner": OWNER}
		self.assertTrue(drafts.can_see_page(draft, OWNER, roles=["Studio User"]))


class DraftVisibilityTest(unittest.TestCase):
	DRAFT = {"studio_app": drafts.STUDIO_APP, "published": 0, "owner": OWNER}

	def test_owner_and_publisher_see_the_draft(self):
		self.assertTrue(drafts.can_see_page(self.DRAFT, OWNER, roles=[]))
		self.assertTrue(drafts.can_see_page(self.DRAFT, "boss@example.test", roles=["System Manager"]))

	def test_other_users_including_studio_user_do_not_see_the_draft(self):
		for roles in ([], ["Studio User"], ["Studio User", "Desk User"]):
			self.assertFalse(drafts.can_see_page(self.DRAFT, "other@example.test", roles=roles))
		self.assertEqual(
			drafts.list_condition("other@example.test", roles=["Studio User"], quote=repr),
			"(`tabStudio Page`.`studio_app` is null or `tabStudio Page`.`studio_app` != 'corecore'"
			" or `tabStudio Page`.`published` = 1 or `tabStudio Page`.`owner` = 'other@example.test')",
		)
		self.assertEqual(drafts.list_condition(OWNER, roles=["System Manager"], quote=repr), "")

	def test_published_or_other_app_pages_keep_studio_rules(self):
		published = dict(self.DRAFT, published=1)
		other_app = dict(self.DRAFT, studio_app="sales")
		for page in (published, other_app):
			self.assertTrue(drafts.can_see_page(page, "other@example.test", roles=["Studio User"]))


if __name__ == "__main__":
	unittest.main()
