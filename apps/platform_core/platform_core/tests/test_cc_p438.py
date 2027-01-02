# SPDX-License-Identifier: MIT
"""CC-P438: every language version of a Builder page is approved, published and restored on its own.

The service tests call `platform_core.ai.builder_assistant.BuilderAssistant`, the service behind the
site endpoints. The AI test calls the endpoint `builder_assistant_api.publish_page` with a stand-in
Frappe module. An in-memory page store and history stand in for Frappe Builder and "Version" rows.

	python3 -B -m unittest discover -s apps/platform_core/platform_core/tests -p test_cc_p438.py -v
"""

import json
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import builder_assistant as assistant
from platform_core.ai import test_builder_assistant_api as endpoint_tests
from platform_core.ai.tests.test_cc_p395 import FakeLedger, FakePages, FakeSwitch

ANSWERS = {
	"tr": {"title": "Kahve", "sections": [{"heading": "Menü", "text": "Türk kahvesi"}]},
	"de": {"title": "Kaffee", "sections": [{"heading": "Karte", "text": "Türkischer Kaffee"}]},
}


class LanguagePages(FakePages):
	def versions(self, name):
		slug = assistant.slug_of(self.pages[name]["route"])
		rows = ({"name": key, **page} for key, page in self.pages.items())
		return [row for row in rows if assistant.slug_of(row["route"]) == slug]

	def live_blocks(self, name):
		return self.pages[name]["blocks"]

	def set_live_blocks(self, name, blocks):
		self.pages[name]["blocks"], self.pages[name]["published"] = blocks, 1
		return self.pages[name]["route"]

	def set_language_links(self, name, links):
		self.pages[name]["head_html"] = assistant.with_language_links("", links, "https://cc-p438.test")


class History:
	def __init__(self):
		self.rows = []

	def append(self, page, entry):
		self.rows.append({"id": f"version-{len(self.rows) + 1}", "page": page, **entry})

	def entries(self, page):
		return [row for row in reversed(self.rows) if row["page"] == page]


def language_model(messages, schema):
	language = "de" if "de." in messages[0]["content"] else "tr"
	return {"text": json.dumps(ANSWERS[language])}


def make_service():
	pages, history = LanguagePages(), History()
	times = iter(f"2027-01-02 10:0{minute}:00" for minute in range(10))
	service = assistant.BuilderAssistant(
		pages=pages,
		model=language_model,
		ledger=FakeLedger(),
		switch=FakeSwitch(True),
		history=history,
		clock=lambda: next(times),
	)
	turkish = service.draft_page("Kahve dükkanı", language="tr", slug="kahve")["page"]
	german = service.draft_page("Kaffeeladen", language="de", slug="kahve")["page"]
	return service, pages, history, turkish, german


class TurkishLiveGermanDraft(unittest.TestCase):
	"""CC-P438-A: the Turkish page is published and the German one stays a draft."""

	def test_visitor_sees_only_turkish_page(self):
		service, pages, history, turkish, german = make_service()
		self.assertEqual({row["name"] for row in pages.versions(german)}, {turkish, german})

		service.publish(turkish, approved_by_human=True, can_publish=True, actor="editor@cc-p438.test")

		self.assertTrue(pages.visitor_can_open("tr/kahve"))
		self.assertFalse(pages.visitor_can_open("de/kahve"))
		self.assertEqual(service.language_links(german), [("tr", "tr/kahve")])
		head = pages.get(turkish)["head_html"]
		self.assertIn('hreflang="tr" href="https://cc-p438.test/tr/kahve"', head)
		self.assertNotIn("de/kahve", head)
		self.assertNotIn("head_html", pages.get(german))
		self.assertEqual(
			[(row["action"], row["actor"], row["at"]) for row in history.rows],
			[("publish", "editor@cc-p438.test", "2027-01-02 10:00:00")],
		)

		service.publish(german, approved_by_human=True, can_publish=True, actor="editor@cc-p438.test")
		for page in (turkish, german):
			self.assertEqual(pages.get(page)["head_html"].count('rel="alternate"'), 2)

	def test_new_links_replace_old_links_and_keep_other_head_html(self):
		head = assistant.with_language_links('<meta name="x">', [("tr", "tr/kahve")], "https://a.test")
		head = assistant.with_language_links(head, [("de", 'de/"x')], "https://a.test")
		self.assertTrue(head.startswith('<meta name="x">'))
		self.assertNotIn("tr/kahve", head)
		self.assertIn('href="https://a.test/de/&quot;x"', head)
		self.assertEqual(assistant.with_language_links(head, [], "https://a.test"), '<meta name="x">')


class RestoreEarlierVersion(unittest.TestCase):
	"""CC-P438-B: an authorized person brings the earlier page back, and the history records it."""

	def test_restore_brings_old_page_live_and_records_it(self):
		service, pages, history, turkish, _german = make_service()
		service.publish(turkish, approved_by_human=True, can_publish=True, actor="editor@cc-p438.test")
		old_blocks = pages.get(turkish)["blocks"]
		first = history.entries(turkish)[0]["id"]
		pages.pages[turkish]["draft_blocks"] = "[]"
		service.publish(turkish, approved_by_human=True, can_publish=True, actor="editor@cc-p438.test")
		self.assertEqual(pages.get(turkish)["blocks"], "[]")

		route = service.restore(
			turkish, first, approved_by_human=True, can_publish=True, actor="manager@cc-p438.test"
		)

		self.assertEqual(route, "tr/kahve")
		self.assertEqual(pages.get(turkish)["blocks"], old_blocks)
		latest = history.entries(turkish)[0]
		self.assertEqual(
			(latest["action"], latest["actor"], latest["at"], latest["restored_from"], latest["blocks"]),
			("restore", "manager@cc-p438.test", "2027-01-02 10:02:00", first, old_blocks),
		)

	def test_restore_needs_permission_and_a_known_version(self):
		service, pages, history, turkish, german = make_service()
		service.publish(turkish, approved_by_human=True, can_publish=True, actor="editor@cc-p438.test")
		version = history.entries(turkish)[0]["id"]
		with self.assertRaises(assistant.PublishDeniedError):
			service.restore(turkish, version, approved_by_human=True, can_publish=False)
		# A version of the Turkish page cannot be put on the German page.
		with self.assertRaises(assistant.InvalidDraftError):
			service.restore(german, version, approved_by_human=True, can_publish=True)
		self.assertFalse(pages.visitor_can_open("de/kahve"))
		self.assertEqual(len(history.rows), 1)


class AiCannotPublish(unittest.TestCase):
	"""CC-P438-C: an AI session asks to publish a page. The endpoint refuses it."""

	def test_ai_publish_request_is_refused(self):
		# The stand-in site of the endpoint tests. Its access check refuses a session that is not human.
		site = endpoint_tests.BuilderAssistantRefusalTests("test_publish_page_guest_denied")
		site.setUp()
		site.site.session.user = "editor@cc-p438.test"
		site.modules["platform_core.ai.access"].require_human.side_effect = PermissionError("not_human_session")
		for endpoint, args in (("publish_page", ("page-1",)), ("restore_page", ("page-1", "version-1"))):
			with self.subTest(endpoint=endpoint), self.assertRaises(PermissionError):
				site.call(endpoint, *args)
		site.site.get_doc.assert_not_called()
		site.assert_nothing_sent_or_written()

	def test_service_refuses_publish_without_human_approval(self):
		service, pages, history, turkish, _german = make_service()
		with self.assertRaises(assistant.PublishDeniedError):
			service.publish(turkish, approved_by_human=False, can_publish=True, actor="ai")
		self.assertFalse(pages.visitor_can_open("tr/kahve"))
		self.assertEqual(history.rows, [])


if __name__ == "__main__":
	unittest.main()
