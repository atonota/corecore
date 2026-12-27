"""Check that Press translations are scoped to their source."""

import ast
import csv
import json
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "press_tr"
REPO_ROOT = APP.parents[2]
CRITICAL_MESSAGES = REPO_ROOT / "contracts/critical_messages.json"
LOCALES_CONTRACT = REPO_ROOT / "contracts/locales.json"
HTML_TRANSLATION = re.compile(
	r"""_\(\s*(["'])(?P<source>.*?)\1(?:\s*,\s*context\s*=\s*(["'])(?P<context>.*?)\3)?\s*\)""",
	re.DOTALL,
)
NAMED_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


class TranslationContractTest(unittest.TestCase):
	def setUp(self):
		with (APP / "translations/tr.csv").open(encoding="utf-8", newline="") as source:
			self.rows = list(csv.reader(source))

	def test_translations_have_unique_contextual_keys(self):
		self.assertTrue(all(len(row) == 3 and all(row) for row in self.rows))
		keys = [(source, context) for source, _translation, context in self.rows]
		self.assertEqual(len(keys), len(set(keys)))

	def test_missing_anonymization_key_error_is_translated(self):
		message = "Configure a stable site key for Press anonymization."
		tree = ast.parse((APP / "press_identity/identity.py").read_text())
		key_error = next(
			node.exc
			for node in ast.walk(tree)
			if isinstance(node, ast.Raise)
			and isinstance(node.exc, ast.Call)
			and isinstance(node.exc.func, ast.Name)
			and node.exc.func.id == "ServiceUnavailable"
		)
		self.assertEqual(ast.unparse(key_error.args[0]), f"_({message!r}, context='press_tr')")
		self.assertIn((message, "press_tr"), {(row[0], row[2]) for row in self.rows})

	def test_doctype_descriptions_and_labels_have_form_context(self):
		keys = {(row[0], row[2]) for row in self.rows if len(row) == 3}
		for path in sorted(APP.glob("*/doctype/*/*.json")):
			doc = json.loads(path.read_text())
			texts = [doc["description"]]
			for field in doc["fields"]:
				texts.extend((field["label"], field["description"]))
			for source in texts:
				with self.subTest(source=source, doctype=doc["name"]):
					self.assertIn((source, doc["name"]), keys)

	def test_contextual_messages_have_turkish_translations(self):
		keys = {(row[0], row[2]) for row in self.rows if len(row) == 3}
		for path in APP.rglob("*.py"):
			for node in ast.walk(ast.parse(path.read_text())):
				if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
					continue
				if node.func.id != "_" or not isinstance(node.args[0], ast.Constant):
					continue
				# Frappe owns this lookup for matching its generated audit comment.
				if node.args[0].value == "renamed from {0} to {1}":
					continue
				with self.subTest(path=path.name, source=node.args[0].value):
					context = next((arg.value.value for arg in node.keywords if arg.arg == "context"), None)
					self.assertIn((node.args[0].value, context), keys)

	def test_openapi_prose_has_turkish_translations(self):
		path = APP.parents[2] / "contracts/press_tr.openapi.yaml"
		if not path.exists():
			path = APP.parent / "tests/press_tr.openapi.yaml"
		keys = {(row[0], row[2]) for row in self.rows if len(row) == 3}
		for source in re.findall(r"^ +(?:summary|description): (.+)$", path.read_text(), re.MULTILINE):
			with self.subTest(source=source):
				self.assertIn((source, "press_tr.openapi"), keys)

	def test_html_templates_have_turkish_translations(self):
		with (APP / "translations/tr.csv").open(encoding="utf-8", newline="") as stream:
			catalog = {(row[0], row[2]): row[1] for row in csv.reader(stream) if len(row) == 3}
		for html_path in sorted(APP.rglob("*.html")):
			for match in HTML_TRANSLATION.finditer(html_path.read_text(encoding="utf-8")):
				source = match.group("source")
				context = match.group("context")
				with self.subTest(template=html_path.name, source=source):
					self.assertIn((source, context), catalog)
					translated = catalog[(source, context)].strip()
					self.assertTrue(translated)
					self.assertEqual(
						NAMED_PLACEHOLDER.findall(source),
						NAMED_PLACEHOLDER.findall(translated),
					)

	def test_critical_announcement_templates_exist_in_every_translated_language(self):
		if not (CRITICAL_MESSAGES.is_file() and LOCALES_CONTRACT.is_file()):
			return
		critical_entries = json.loads(CRITICAL_MESSAGES.read_text(encoding="utf-8"))["messages"]
		# The other open languages fall back to English (CC-P334).
		languages = json.loads(LOCALES_CONTRACT.read_text(encoding="utf-8"))["translated_languages"]
		for message in critical_entries:
			for place in message["used_in"]:
				if place["surface"] != "backend" or place["app"] != "apps/press_tr/press_tr":
					continue
				template_rel = place.get("template")
				self.assertTrue(template_rel, f"{message['key']} must reference a template")
				template_path = APP / template_rel
				self.assertTrue(template_path.is_file(), f"{template_path} is missing")
				template_calls = [
					(match.group("source"), match.group("context"))
					for match in HTML_TRANSLATION.finditer(template_path.read_text(encoding="utf-8"))
				]
				self.assertIn((place["source"], place.get("context")), template_calls)
				for language in languages:
					if language == "en":
						continue
					csv_path = APP / "translations" / f"{language}.csv"
					self.assertTrue(csv_path.is_file(), f"{csv_path} is missing")
					with csv_path.open(encoding="utf-8", newline="") as stream:
						catalog = {(row[0], row[2]): row[1] for row in csv.reader(stream) if len(row) == 3}
					for source, context in template_calls:
						with self.subTest(key=message["key"], language=language, source=source):
							self.assertIn((source, context), catalog)
							self.assertTrue(catalog[(source, context)].strip())


class GuestRateLimitContractTest(unittest.TestCase):
	def test_login_callback_has_a_request_limit(self):
		tree = ast.parse((APP / "api/auth.py").read_text())
		callback = next(
			node
			for node in tree.body
			if isinstance(node, ast.FunctionDef) and node.name == "keycloak_callback"
		)
		self.assertTrue(
			any(
				isinstance(decorator, ast.Call)
				and isinstance(decorator.func, ast.Name)
				and decorator.func.id == "rate_limit"
				for decorator in callback.decorator_list
			)
		)
