# SPDX-License-Identifier: AGPL-3.0
import sys
import types
import unittest
from unittest import mock

from suite_modules.person import BACK_FILE, BACK_WORDS, add_person, after_request, back_script, person_script

PAGE = b"<!doctype html><html><head><title>x</title></head><body></body></html>"


class TestPerson(unittest.TestCase):
	def test_the_page_gets_the_person_before_any_other_script(self):
		page = add_person(PAGE, {"user_id": "person@example.test", "full_name": "Örnek Kişi"})
		self.assertTrue(page.startswith(b"<!doctype html><html><head><script>"))
		self.assertIn(b"user_id=person%40example.test; full_name=%C3%96rnek%20Ki%C5%9Fi", page)
		self.assertTrue(page.endswith(PAGE.split(b"<head>")[1]))

	def test_a_name_cannot_break_out_of_the_script(self):
		script = person_script({"full_name": '</script><img src=x onerror="a()">; user_id=other'})
		self.assertEqual(script.count("</script>"), 1)
		self.assertNotIn("<img", script)
		self.assertNotIn("; user_id=other", script)

	def test_a_page_without_a_head_stays_the_same(self):
		self.assertEqual(add_person(b"{}", {"user_id": "a"}), b"{}")


SUITE_PAGE = PAGE.replace(b"</head>", b'<script src="/assets/suite/frontend/start.js"></script></head>')


def answer(user: str, path: str, page: bytes = SUITE_PAGE, lang: str = "tr") -> bytes:
	"""Run the hook with a small stand-in for frappe and return the page."""
	frappe = types.ModuleType("frappe")
	frappe.session = types.SimpleNamespace(user=user)
	frappe.local = types.SimpleNamespace(session=frappe.session, lang=lang)
	frappe.db = types.SimpleNamespace(get_value=lambda *args: ("Örnek Kişi", None))
	response = types.SimpleNamespace(status_code=200, is_streamed=False, mimetype="text/html", data=page)
	with mock.patch.dict(sys.modules, {"frappe": frappe}):
		after_request(response, types.SimpleNamespace(path=path))
	return response.data


class TestBackToPanel(unittest.TestCase):
	def test_a_signed_in_person_gets_the_link_once_on_every_suite_page(self):
		for path in (
			"/mail",
			"/calendar",
			"/drive",
			"/writer",
			"/sheets",
			"/slides",
			"/meet",
			"/d/abc",
			"/home",
		):
			with self.subTest(path=path):
				self.assertEqual(answer("person@example.test", path).count(b"back_to_panel.js"), 1)

	def test_a_visitor_and_other_pages_do_not_get_the_link(self):
		self.assertEqual(answer("Guest", "/mail"), SUITE_PAGE)
		self.assertEqual(answer("person@example.test", "/panel", PAGE), PAGE)
		self.assertNotIn(b"back_to_panel", answer("person@example.test", "/login"))

	def test_the_link_speaks_the_language_of_the_person(self):
		for lang in ("tr", "tr-TR", "tr_TR"):
			self.assertIn('data-label="Panele dön"', back_script(lang))
		for lang in ("en", "en-US", "de", "", None):
			self.assertIn('data-label="Back to the panel"', back_script(lang))

	def test_every_language_has_every_text(self):
		for code, words in BACK_WORDS.items():
			self.assertEqual(words.keys(), BACK_WORDS["en"].keys())
			self.assertIn(words["short"].lower(), words["label"].lower())
			self.assertIn(words["opening-short"].lower(), words["opening"].lower())
			self.assertEqual(back_script(code).count(" data-"), len(words) + 1)

	def test_the_address_names_a_file_that_the_app_ships(self):
		self.assertEqual(BACK_FILE.parent.name, "public")
		self.assertIn(f'src="/assets/suite_modules/{BACK_FILE.name}?v=', back_script("tr"))


if __name__ == "__main__":
	unittest.main()
