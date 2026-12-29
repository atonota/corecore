"""Visible text of the access rule engine is English in the source and Turkish in `tr.csv` (O-21).

The translation file is `platform_core/translations/tr.csv`. Its columns are source,
translation and context (O-23). Field labels of the Access Rule document type carry the
document type name as context, because short labels such as "Scope" mean other things elsewhere.
"""

# The expected Turkish text below is test data. Ruff reads the Turkish dotless i as a typo.
# ruff: noqa: RUF001
import ast
import csv
import json
from pathlib import Path

import frappe

import platform_core
from platform_core.access import ai_tools
from platform_core.access.tests.base import DOCTYPE, EMPLOYEE_1, EMPLOYEE_2, RULE_DOCTYPE, AccessRuleTestCase
from platform_core.tests.translation_context import context_of

ROOT = Path(platform_core.__file__).parent
CSV_PATH = ROOT / "translations" / "tr.csv"
# Words that Turkish writes the same way as English.
SAME_IN_TURKISH = {"Site"}
TURKISH_LETTERS = set("çğıöşüÇĞİÖŞÜ")


def doctype_strings() -> dict[str, tuple[set[str], set[str]]]:
	"""Labels and descriptions of every document type of the engine, keyed by document type name."""
	found = {}
	for path in sorted((ROOT / "access" / "doctype").glob("*/*.json")):
		definition = json.loads(path.read_text())
		labels = {definition["name"]}
		descriptions = {definition["description"]}
		for field in definition["fields"]:
			if field.get("label"):
				labels.add(field["label"])
			if field.get("description"):
				descriptions.add(field["description"])
		found[definition["name"]] = (labels, descriptions)
	return found


def message_keys() -> set[tuple[str, str]]:
	"""Every text and its translation context passed to `_()` in the engine's code, tests excluded."""
	files = [
		*(ROOT / "access").glob("*.py"),
		*(ROOT / "access" / "doctype").rglob("*.py"),
		ROOT / "api" / "access.py",
	]
	messages = set()
	for path in files:
		if path.name.startswith("test_"):
			continue
		for node in ast.walk(ast.parse(path.read_text())):
			if (
				isinstance(node, ast.Call)
				and isinstance(node.func, ast.Name)
				and node.func.id == "_"
				and node.args
				and isinstance(node.args[0], ast.Constant)
			):
				context = context_of(node, path, ROOT) or ""
				messages.add((node.args[0].value, context))
	return messages


def tool_strings() -> set[str]:
	return {declaration["description"] for declaration in ai_tools.declare()}


def csv_rows() -> dict[tuple[str, str], str]:
	"""Rows of the translation file keyed by (source, context)."""
	if not CSV_PATH.exists():
		return {}
	rows = {}
	with CSV_PATH.open(newline="", encoding="utf-8") as handle:
		for row in csv.reader(handle):
			if len(row) >= 2:
				rows[(row[0], row[2] if len(row) > 2 else "")] = row[1]
	return rows


class TestTranslations(AccessRuleTestCase):
	def all_visible(self) -> set[str]:
		visible = {text for text, _context in message_keys()} | tool_strings()
		for labels, descriptions in doctype_strings().values():
			visible |= labels | descriptions
		return visible

	def test_source_text_is_english(self):
		for text in sorted(self.all_visible()):
			with self.subTest(text=text[:60]):
				self.assertFalse(TURKISH_LETTERS & set(text), text)
				self.assertTrue(text.isascii(), text)

	def test_every_visible_text_has_a_turkish_row(self):
		rows = csv_rows()
		expected = message_keys() | {(text, "") for text in tool_strings()}
		for doctype, (labels, descriptions) in doctype_strings().items():
			expected |= {(text, doctype) for text in labels | descriptions}
		for source, context in sorted(expected):
			with self.subTest(source=source[:60]):
				translation = rows.get((source, context), "")
				self.assertTrue(translation.strip(), f"no Turkish row for: {source}")
				if source not in SAME_IN_TURKISH:
					self.assertNotEqual(translation, source)

	def test_translations_keep_the_placeholders(self):
		for (source, _context), translation in csv_rows().items():
			for placeholder in ("{0}", "{1}"):
				self.assertEqual(source.count(placeholder), translation.count(placeholder), source)

	def test_label_is_turkish_in_turkish_and_english_in_english(self):
		for label, turkish in (
			("Match Field", "Eşleşme Alanı"),
			("Scope", "Kapsam"),
			("Allow Read", "Okumaya İzin Ver"),
		):
			with self.subTest(label=label):
				self.assertEqual(frappe._(label, lang="tr", context=RULE_DOCTYPE), turkish)
				self.assertEqual(frappe._(label, lang="en", context=RULE_DOCTYPE), label)

	def test_document_type_label_follows_the_language(self):
		previous = frappe.local.lang
		self.addCleanup(setattr, frappe.local, "lang", previous)

		frappe.local.lang = "tr"
		turkish = frappe.get_meta(RULE_DOCTYPE).get_translated_label("match_field")
		frappe.local.lang = "en"
		english = frappe.get_meta(RULE_DOCTYPE).get_translated_label("match_field")

		self.assertEqual((turkish, english), ("Eşleşme Alanı", "Match Field"))

	def test_error_message_follows_the_users_language(self):
		message = "Only a System Manager can explain another user's permission."
		turkish = "Başka kullanıcının iznini yalnız System Manager açıklayabilir."
		query = {"doctype": DOCTYPE, "name": self.records[EMPLOYEE_1], "user": EMPLOYEE_2}
		self.addCleanup(self.set_language, EMPLOYEE_1, "en")

		self.set_language(EMPLOYEE_1, "tr")
		in_turkish = self.api(self.login(EMPLOYEE_1), "GET", "explain_permission", query=query)
		self.set_language(EMPLOYEE_1, "en")
		in_english = self.api(self.login(EMPLOYEE_1), "GET", "explain_permission", query=query)

		self.assertEqual((in_turkish.status_code, in_english.status_code), (403, 403))
		self.assertIn(turkish, json.dumps(in_turkish.json, ensure_ascii=False))
		self.assertIn(message, json.dumps(in_english.json, ensure_ascii=False))
		self.assertNotIn(turkish, json.dumps(in_english.json, ensure_ascii=False))

	def set_language(self, user: str, language: str) -> None:
		frappe.set_user("Administrator")
		frappe.db.set_value("User", user, "language", language)
		frappe.clear_cache(user=user)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def test_empty_document_type_has_a_complete_translated_permission_message(self):
		# Contract introduction: read/search denials never interpolate an empty type name.
		self.addCleanup(self.set_language, EMPLOYEE_1, "en")
		for language, read_message, search_message in (
			(
				"en",
				"No permission to read this document type.",
				"No permission to search this document type.",
			),
			("tr", "Bu kayıt türünü okuma izniniz yok.", "Bu kayıt türünde arama izniniz yok."),
		):
			self.set_language(EMPLOYEE_1, language)
			client = self.login(EMPLOYEE_1)
			for endpoint, parameters, expected in (
				("platform_core.api.access.explain_permission", {"name": "unused"}, read_message),
				("platform_core.api.access.get_access_summary", {}, read_message),
				("platform_core.access.link_search.search_link", {"txt": ""}, search_message),
				("platform_core.access.link_search.search_widget", {"txt": ""}, search_message),
				(
					"platform_core.access.link_search.validate_link_and_fetch",
					{"docname": "unused"},
					search_message,
				),
			):
				with self.subTest(language=language, endpoint=endpoint):
					response = self.send(
						client, "GET", f"/api/method/{endpoint}", query={"doctype": "", **parameters}
					)
					self.assertEqual(response.status_code, 403)
					self.assertEqual(response.json["exc_type"], "PermissionError")
					messages = [
						json.loads(message)["message"]
						for message in json.loads(response.json["_server_messages"])
					]
					self.assertIn(expected, messages)
