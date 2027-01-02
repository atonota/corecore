# SPDX-License-Identifier: MIT
"""CC-P438: every language version of a Builder page is approved, published and restored on its own.

The service tests call `platform_core.ai.builder_assistant.BuilderAssistant`, the service behind the
site endpoints. The AI test calls the endpoint `builder_assistant_api.publish_page` with a stand-in
Frappe module. An in-memory page store and history stand in for Frappe Builder and "Version" rows.
`BuilderPageReleaseTests` calls the endpoints with the real page, history and store adapters.

	python3 -B -m unittest discover -s apps/platform_core/platform_core/tests -p test_cc_p438.py -v
"""

import copy
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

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
		return self.rows[-1]["id"]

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

		restored = service.restore(
			turkish, first, approved_by_human=True, can_publish=True, actor="manager@cc-p438.test"
		)

		self.assertEqual(
			restored, {"route": "tr/kahve", "version": "version-3", "previous_version": "version-2"}
		)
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


class QueryDeadlockError(Exception):
	"""Stands in for Frappe's deadlock error. MariaDB has dropped the whole transaction."""


class Record(dict):
	"""A Frappe document of the stand-in site. `save` checks the write right like Frappe."""

	def __init__(self, site, values):
		super().__init__(values)
		self.__dict__.update(site=site, flags=SimpleNamespace(ignore_permissions=False))
		self.__dict__["meta"] = SimpleNamespace(has_field=lambda field: True)

	__getattr__ = dict.get

	def __setattr__(self, field, content):
		self[field] = content

	def check_permission(self, right):
		if (self.name, right) in self.site.denied:
			self.site.frappe.local.message_log.append(f"no {right} right")
			raise PermissionError(self.name)

	def save(self):
		# Frappe queues the notices of a save until the commit. The write itself may still fail.
		self.site.after_commit.append(self.name)
		if self.name in self.site.save_errors:
			self.site.records[self.name]["head_html"] = "half written"
			raise self.site.save_errors[self.name]
		self.check_permission("write")
		self.site.records[self.name] = dict(self)

	def insert(self):
		if self.doctype == "Version" and not self.flags.ignore_permissions:
			raise PermissionError("Version")
		self["name"] = f"version-{len(self.site.records)}"
		self.site.records[self.name] = dict(self)
		return self

	def publish(self):
		# Like Builder's own method: the draft blocks go live.
		self.published, self.staging = 1, 0
		if self.draft_blocks:
			self.blocks, self.draft_blocks = self.draft_blocks, None
		self.save()
		return self.route


class CallbackQueue(list):
	def truncate(self, count):
		del self[count:]


class StandInSite:
	"""Records, savepoints and the commit queue of one site. Filters are applied as they are sent."""

	def __init__(self, frappe):
		self.frappe = frappe
		self.records, self.denied, self.save_errors, self.savepoints = {}, set(), {}, {}
		self.after_commit = CallbackQueue()
		frappe.get_doc, frappe.get_list, frappe.get_all = self.get_doc, self.get_list, self.get_all
		frappe.local.message_log = []
		frappe.log_error = Mock()
		frappe.QueryDeadlockError = QueryDeadlockError
		frappe.db = SimpleNamespace(
			after_commit=self.after_commit,
			savepoint=lambda name: self.savepoints.update({name: copy.deepcopy(self.records)}),
			release_savepoint=lambda name: self.savepoints.pop(name),
			rollback=self.rollback,
		)

	def rollback(self, *, save_point):
		# A rollback to a savepoint does not touch the commit queue.
		self.records = copy.deepcopy(self.savepoints[save_point])

	def add_page(self, name, language=None, **values):
		page = {"doctype": "Builder Page", "name": name, "route": f"{name}/kahve", "language": language}
		self.records[name] = {**page, "blocks": "[]", "published": 0, "staging": 0, **values}

	def get_doc(self, doctype, name=None):
		if name is None:
			return Record(self, doctype)
		if self.records.get(name, {}).get("doctype") != doctype:
			raise LookupError(name)
		return Record(self, self.records[name])

	def _rows(self, doctype, filters, fields):
		def matches(record):
			for field, wanted in filters.items():
				if isinstance(wanted, (list, tuple)):
					if wanted[1].strip("%") not in (record[field] or ""):
						return False
				elif record[field] != wanted:
					return False
			return True

		found = [row for row in self.records.values() if row["doctype"] == doctype and matches(row)]
		return [Record(self, {field: row[field] for field in fields}) for row in found]

	def get_list(self, doctype, filters, fields):
		return self._rows(doctype, filters, fields)

	def get_all(self, doctype, filters, fields, order_by):
		if order_by != "creation desc":
			raise AssertionError(order_by)
		return self._rows(doctype, filters, fields)[::-1]

	def releases(self, page):
		rows = [row for row in self.records.values() if row.get("docname") == page]
		return [json.loads(row["data"])["platform_core_builder_release"] for row in rows]


class BuilderPageReleaseTests(unittest.TestCase):
	"""CC-P438: the endpoints with the real page, history and store adapters."""

	def setUp(self):
		stand_in = endpoint_tests.BuilderAssistantRefusalTests("test_publish_page_guest_denied")
		stand_in.setUp()
		stand_in.site.session.user = "editor@cc-p438.test"
		frappe_utils = stand_in.modules["frappe.utils"]
		frappe_utils.__path__ = []
		frappe_utils.now = Mock(return_value="2027-01-02 10:00:00")
		frappe_utils.add_days = frappe_utils.now_datetime = Mock()
		model, document = ModuleType("frappe.model"), ModuleType("frappe.model.document")
		model.__path__, document.Document = [], object
		password = ModuleType("frappe.utils.password")
		password.get_encryption_key = Mock()
		stand_in.modules.update(
			{"frappe.model": model, "frappe.model.document": document, "frappe.utils.password": password}
		)
		with patch.dict(sys.modules, stand_in.modules):
			sys.modules.pop("platform_core.ai.store")
			# The real store module, bound to the stand-in site.
			stand_in.modules["platform_core.ai.store"] = importlib.import_module("platform_core.ai.store")
		# `from package import module` reads the attribute of the package first.
		package = sys.modules["platform_core.ai"]
		for name in ("store", "access"):
			changed = patch.object(package, name, stand_in.modules[f"platform_core.ai.{name}"], create=True)
			changed.start()
			self.addCleanup(changed.stop)
		self.site = StandInSite(stand_in.site)
		self.call = stand_in.call

	def test_publish_answers_with_release_and_restore_brings_it_back(self):
		self.site.add_page("tr", "tr", draft_blocks='["first"]')
		first = self.call("publish_page", "tr")
		self.assertEqual((first["route"], first["previous_version"]), ("tr/kahve", None))
		self.site.records["tr"]["draft_blocks"] = '["second"]'
		second = self.call("publish_page", "tr")
		self.assertEqual(second["previous_version"], first["version"])
		# The page went back to staging in Builder.
		self.site.records["tr"].update(published=0, staging=1, published_at="2026-12-01 09:00:00")

		restored = self.call("restore_page", "tr", second["previous_version"])

		page = self.site.records["tr"]
		self.assertEqual(
			(page["blocks"], page["published"], page["staging"], page["published_at"]),
			('["first"]', 1, 0, "2027-01-02 10:00:00"),
		)
		self.assertEqual((restored["route"], restored["previous_version"]), ("tr/kahve", second["version"]))
		self.assertEqual(self.site.records[restored["version"]]["docname"], "tr")
		self.assertEqual(
			[(row["action"], row["actor"], row["blocks"]) for row in self.site.releases("tr")],
			[
				("publish", "editor@cc-p438.test", '["first"]'),
				("publish", "editor@cc-p438.test", '["second"]'),
				("restore", "editor@cc-p438.test", '["first"]'),
			],
		)

	def test_version_of_another_record_is_refused(self):
		self.site.add_page("tr", "tr", draft_blocks='["turkish"]')
		self.site.add_page("de", "de", blocks='["german"]')
		version = self.call("publish_page", "tr")["version"]
		# The same record name in another DocType.
		other = {**self.site.records[version], "name": "version-other", "ref_doctype": "Web Page"}
		self.site.records["version-other"] = {**other, "docname": "de"}
		before = copy.deepcopy(self.site.records)
		for foreign in (version, "version-other", "missing"):
			with self.subTest(version=foreign), self.assertRaises(ValueError):
				self.call("restore_page", "de", foreign)
		self.assertEqual(self.site.records, before)

	def test_live_content_from_builder_is_kept_before_publish_and_restore(self):
		self.site.add_page("tr", "tr", published=1, blocks='["by hand"]', draft_blocks='["new"]')
		published = self.call("publish_page", "tr")
		self.assertEqual([row["blocks"] for row in self.site.releases("tr")], ['["by hand"]', '["new"]'])
		self.site.records["tr"]["blocks"] = '["by hand again"]'
		restored = self.call("restore_page", "tr", published["previous_version"])
		self.assertEqual(self.site.records["tr"]["blocks"], '["by hand"]')
		self.assertEqual(
			[(row["action"], row["blocks"]) for row in self.site.releases("tr")],
			[
				("snapshot", '["by hand"]'),
				("publish", '["new"]'),
				("snapshot", '["by hand again"]'),
				("restore", '["by hand"]'),
			],
		)
		self.call("restore_page", "tr", restored["previous_version"])
		self.assertEqual(self.site.records["tr"]["blocks"], '["by hand again"]')

	def test_language_comes_from_the_route(self):
		for language in (None, "{{ frappe.session.user }}"):
			with self.subTest(language=language):
				self.site.add_page("tr", "tr", draft_blocks='["turkish"]')
				self.site.add_page("de", language, published=1)
				self.call("publish_page", "tr")
				for name in ("tr", "de"):
					head = self.site.records[name]["head_html"]
					self.assertIn('hreflang="de" href="https://cc-p438.test/de/kahve"', head)
					self.assertNotIn("{{", head)

	def test_failed_language_links_do_not_stop_the_publish(self):
		for failure in ("no right", "changed meanwhile"):
			with self.subTest(failure=failure):
				self.site.add_page("de", "de", published=1)
				self.site.add_page("tr", "tr", draft_blocks='["turkish"]')
				self.site.add_page("en", "en", published=1)
				self.site.after_commit.clear()
				self.site.frappe.log_error.reset_mock()
				if failure == "no right":
					self.site.denied = {("de", "write")}
				else:
					self.site.denied = set()
					self.site.save_errors = {"de": RuntimeError("TimestampMismatch")}

				self.assertEqual(self.call("publish_page", "tr")["route"], "tr/kahve")

				self.assertEqual(self.site.records["tr"]["blocks"], '["turkish"]')
				self.assertIn('hreflang="de"', self.site.records["tr"]["head_html"])
				self.assertIn('hreflang="tr"', self.site.records["en"]["head_html"])
				self.assertNotIn("head_html", self.site.records["de"])
				# The notices of the failed save go, and those of the other pages stay.
				self.assertEqual(self.site.after_commit, ["tr", "tr", "en"])
				self.assertEqual(self.site.frappe.local.message_log, [])
				self.assertEqual(self.site.savepoints, {})
				logged = self.site.frappe.log_error.call_args.kwargs
				self.assertEqual(logged["reference_doctype"], "Builder Page")
				self.assertEqual(logged["reference_name"], "de")

	def test_deadlock_is_not_hidden(self):
		"""The database dropped the publish too, so the request must fail."""
		self.site.add_page("tr", "tr", draft_blocks='["turkish"]')
		self.site.add_page("de", "de", published=1)
		self.site.save_errors = {"de": QueryDeadlockError()}
		with self.assertRaises(QueryDeadlockError):
			self.call("publish_page", "tr")


if __name__ == "__main__":
	unittest.main()
