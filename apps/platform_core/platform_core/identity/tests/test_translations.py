"""Translations of the identity module (PROJE-KAYDI.md O-21 and O-23).

Expected behaviour (D-1):
- every user-visible message of the module is English in code and is translated with a context,
- the Turkish text is in `translations/tr.csv` with the same context (Frappe 16 CSV: source, text, context),
- no row of this module is context-free, so Frappe's own translations are never overridden,
- DocType labels and descriptions use the DocType name as context, as the desk does
  (frappe/public/js/frappe/form/controls/base_input.js:188 and :232).
"""

import ast
import csv
import os
import re
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.tests.translation_context import context_of

CONTEXT = "platform_core.identity"
# These files belong to another module's texts, so their messages carry that module's context.
SHARED_CONTEXTS = {
	os.path.join("identity", "doctype", "plt_legal_hold", "plt_legal_hold.py"): {"platform_core.privacy"},
	os.path.join("identity", "doctype", "plt_subprocessor_list", "plt_subprocessor_list.py"): {
		"platform_core.privacy"
	},
	os.path.join("identity", "terms_acceptance.py"): {CONTEXT, "shell.session"},
}
LINK = "PLT Identity Link"
DOCTYPES = (LINK, "PLT Identity Deletion")
APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY_SOURCES = ("identity", "api/auth.py", "api/identity.py", "api/__init__.py", "www/login.py")
TEMPLATE = os.path.join(APP, "www", "login.html")
# Only the DocType names are context-free: the desk translates them without a context, and Frappe has no such string.
CONTEXT_FREE_ALLOWED = set(DOCTYPES)


def _python_files():
	for item in PY_SOURCES:
		path = os.path.join(APP, item)
		if os.path.isfile(path):
			yield path
			continue
		for folder, _dirs, files in os.walk(path):
			if f"{os.sep}tests" in folder:
				continue
			yield from (os.path.join(folder, name) for name in files if name.endswith(".py"))


def _calls():
	"""(path, line, message, context) for every `_()` call in the module's Python code."""
	for path in _python_files():
		tree = ast.parse(open(path, encoding="utf-8").read())
		for node in ast.walk(tree):
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_":
				first = node.args[0] if node.args else None
				message = first.value if isinstance(first, ast.Constant) else None
				yield path, node.lineno, message, context_of(node, Path(path), Path(APP))


def _context_free_elsewhere():
	"""Messages that code outside this module translates without a context (AJA-7149).

	Their context-free row belongs to that code, for example "Not permitted" of the access module.
	This module still translates them with its own context and has its own row.
	"""
	own = set(_python_files())
	shared_messages = set()
	for folder, _dirs, files in os.walk(APP):
		if f"{os.sep}tests" in folder:
			continue
		for name in files:
			path = os.path.join(folder, name)
			if not name.endswith(".py") or path in own or name.startswith("test_"):
				continue
			for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
				if (
					isinstance(node, ast.Call)
					and isinstance(node.func, ast.Name)
					and node.func.id == "_"
					and node.args
					and isinstance(node.args[0], ast.Constant)
					and not any(k.arg == "context" for k in node.keywords)
				):
					shared_messages.add(node.args[0].value)
	return shared_messages


def _template_calls():
	text = open(TEMPLATE, encoding="utf-8").read()
	for match in re.finditer(r"_\((\"[^\"]*\"|'[^']*')\s*(,\s*context=(\"[^\"]*\"|'[^']*'))?\)", text):
		context = match.group(3)[1:-1] if match.group(3) else None
		yield TEMPLATE, text[: match.start()].count("\n") + 1, match.group(1)[1:-1], context


def _rows():
	with open(os.path.join(APP, "translations", "tr.csv"), encoding="utf-8", newline="") as handle:
		return [row for row in csv.reader(handle) if row]


class TestTranslations(IntegrationTestCase):
	def test_every_message_has_a_literal_text_and_the_module_context(self):
		problems = []
		for path, line, message, context in list(_calls()) + list(_template_calls()):
			where = f"{os.path.relpath(path, APP)}:{line}"
			if message is None:
				problems.append(f"{where}: message is not a literal string")
			elif context not in SHARED_CONTEXTS.get(os.path.relpath(path, APP), {CONTEXT}):
				problems.append(f"{where}: context is {context!r} for {message!r}")
		self.assertEqual(problems, [])

	def test_every_message_has_a_turkish_row_with_the_same_context(self):
		rows = {(row[0], row[2] if len(row) > 2 else ""): row[1] for row in _rows()}
		missing = sorted(
			{(message, context) for _p, _l, message, context in [*_calls(), *_template_calls()] if message}
			- {key for key, text in rows.items() if text.strip()}
		)
		self.assertEqual(missing, [])

	def test_module_rows_are_never_context_free(self):
		messages = {m for _p, _l, m, _c in list(_calls()) + list(_template_calls()) if m}
		for doctype in DOCTYPES:
			messages |= self._doctype_texts(doctype)
		shared = _context_free_elsewhere()
		self.assertIn("Not permitted", shared)
		context_free = sorted(
			row[0]
			for row in _rows()
			if row[0] in messages
			and (len(row) < 3 or not row[2])
			and row[0] not in CONTEXT_FREE_ALLOWED | shared
		)
		self.assertEqual(context_free, [])

	def test_doctype_labels_and_descriptions_are_translated_with_the_doctype_context(self):
		rows = {(row[0], row[2] if len(row) > 2 else ""): row[1] for row in _rows()}
		for doctype in DOCTYPES:
			texts = self._doctype_texts(doctype)
			missing = sorted(text for text in texts if not rows.get((text, doctype), "").strip())
			self.assertEqual(missing, [], doctype)
			self.assertTrue(rows.get((doctype, ""), "").strip(), f"DocType name {doctype}")

	def test_translation_is_used_at_runtime_and_frappe_strings_stay(self):
		frappe.local.lang = "tr"
		frappe.clear_cache()
		self.assertEqual(_t("Sign in with {0}").format("Atonota"), "Atonota ile oturum aç")
		self.assertEqual(_t("Password"), frappe._("Password", context=CONTEXT))
		# Frappe's own context-free translation is not replaced by a row of this module.
		own = {row[0] for row in _rows() if len(row) < 3 or not row[2]}
		self.assertNotIn("Password", own)
		self.assertNotIn("Sign in", own)
		frappe.local.lang = "en"

	@staticmethod
	def _doctype_texts(doctype: str) -> set[str]:
		meta = frappe.get_meta(doctype)
		texts = {meta.description} if meta.description else set()
		for field in meta.fields:
			texts |= {text for text in (field.label, field.description) if text}
			if field.fieldtype == "Select" and field.options:
				texts |= {option for option in field.options.split("\n") if option}
		return texts


def _t(message: str) -> str:
	return frappe._(message, context=CONTEXT)
