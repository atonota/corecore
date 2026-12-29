"""Translations of the AI access layer (PROJE-KAYDI.md O-21 and O-23).

Expected behaviour (D-1):
- every user-visible message of the layer is English in code and is translated with a context,
- the shared MCP token rejection uses the identity layer's translation context,
- the Turkish text is in `translations/tr.csv` with the same context (Frappe 16 CSV: source, text, context),
- no row of this layer is context-free, except the two DocType names, so Frappe's own translations
  are never overridden,
- DocType labels and descriptions use the DocType name as context, as the desk does,
- the layer's Python code, DocType files and contract carry no Turkish letters.
"""

import ast
import csv
import re
from pathlib import Path

import frappe

import platform_core
from platform_core.ai.errors import CONTEXT
from platform_core.ai.tests.base import AiTestCase

APP = Path(platform_core.__file__).parent
LAYER = APP / "ai"
DOCTYPES = ("PLT AI Action Log", "PLT AI Action Proposal")
SHARED_CONTEXTS = {"MCP token rejected.": "platform_core.identity"}
# Turkish letters, written as code points so that this file passes its own check.
TURKISH_CODE_POINTS = (231, 287, 305, 304, 246, 351, 252, 199, 286, 214, 350, 220, 226)
TURKISH_LETTERS = re.compile("[" + "".join(map(chr, TURKISH_CODE_POINTS)) + "]")
# Lines that must hold Turkish letters: they read Turkish input or are Turkish test input. No text for a
# person comes from them. The count is exact, so a new Turkish line in these files fails the test.
TURKISH_INPUT_LINES = {
	"fields.py": 2,  # month names of a typed date
	"instruction_guard.py": 1,  # the dotless i of a typed text
	"test_cc_p248.py": 4,  # keywords of the Turkish requests
	"test_turn_budget.py": 2,  # a Turkish instruction inside a document
}
# The requests of the Turkish tool choice test and the Turkish page drafts of the Builder test.
TURKISH_INPUT_FILES = {"tool_selection_cases_tr.json", "test_cc_p395.py"}
PLACEHOLDER = re.compile(r"\{\d+\}")


def layer_sources() -> list[Path]:
	files = [path for path in LAYER.rglob("*.py") if "tests" not in path.relative_to(LAYER).parts]
	return sorted([*files, APP / "api" / "ai.py"])


def is_translation(function: ast.expr) -> bool:
	if isinstance(function, ast.Attribute):
		return function.attr == "_" and isinstance(function.value, ast.Name) and function.value.id == "frappe"
	return isinstance(function, ast.Name) and function.id == "_"


def is_conductor_text(node: ast.Call) -> bool:
	"""`self._t(text, language)` of the conductor, which always uses the layer context."""
	return (
		isinstance(node.func, ast.Attribute)
		and node.func.attr == "_t"
		and bool(node.args)
		and isinstance(node.args[0], ast.Constant)
	)


def is_option_label(node: ast.Call) -> bool:
	"""`frappe._(option_code, context=doctype)`: the label belongs to the DocType, not to this layer."""
	context = next((kw.value for kw in node.keywords if kw.arg == "context"), None)
	return (
		bool(node.args)
		and isinstance(node.args[0], ast.Name)
		and node.args[0].id == "option_code"
		and isinstance(context, ast.Name)
		and context.id == "doctype"
	)


def text_constants() -> set[str]:
	"""Every string written in the layer. Some messages wait in a table before the translation call."""
	return {
		node.value
		for path in layer_sources()
		for node in ast.walk(ast.parse(path.read_text()))
		if isinstance(node, ast.Constant) and isinstance(node.value, str)
	}


def message_calls() -> list[tuple[Path, int, str | None, str | None]]:
	"""(path, line, message, context) for every `_()` and `frappe._()` call of the layer."""
	found = []
	for path in layer_sources():
		for node in ast.walk(ast.parse(path.read_text())):
			if isinstance(node, ast.Call) and is_conductor_text(node):
				found.append((path, node.lineno, node.args[0].value, CONTEXT))
			elif isinstance(node, ast.Call) and is_translation(node.func) and not is_option_label(node):
				first = node.args[0] if node.args else None
				message = first.value if isinstance(first, ast.Constant) else None
				argument = next((kw.value for kw in node.keywords if kw.arg == "context"), None)
				context = None
				if isinstance(argument, ast.Name) and argument.id == "CONTEXT":
					context = CONTEXT
				elif isinstance(argument, ast.Constant) and isinstance(argument.value, str):
					context = argument.value
				found.append((path, node.lineno, message, context))
	return found


def rows() -> list[list[str]]:
	with open(APP / "translations" / "tr.csv", encoding="utf-8", newline="") as handle:
		return [row for row in csv.reader(handle) if row]


class TestTranslations(AiTestCase):
	def test_every_message_is_a_literal_with_the_expected_context(self):
		calls = message_calls()

		self.assertGreater(len(calls), 70)
		for path, line, message, context in calls:
			self.assertIsInstance(message, str, f"{path.name}:{line}")
			self.assertEqual(context, SHARED_CONTEXTS.get(message, CONTEXT), f"{path.name}:{line}")

	def test_every_message_has_a_turkish_row_with_the_same_context(self):
		translated = {(row[0], row[2]): row[1] for row in rows() if len(row) == 3}

		for path, line, message, context in message_calls():
			key = (message, context)
			self.assertIn(key, translated, f"{path.name}:{line}")
			text = translated[key]
			self.assertTrue(text.strip() and text != message, message)
			self.assertEqual(sorted(PLACEHOLDER.findall(text)), sorted(PLACEHOLDER.findall(message)), message)

	def test_no_row_of_the_layer_is_left_without_a_use(self):
		used = text_constants()
		unused = [row[0] for row in rows() if len(row) == 3 and row[2] == CONTEXT and row[0] not in used]

		self.assertEqual(unused, [])

	def test_labels_and_descriptions_are_translated_with_the_doctype_as_context(self):
		table = {(row[0], row[2]): row[1] for row in rows() if len(row) == 3}

		for doctype in DOCTYPES:
			meta = frappe.get_meta(doctype)
			texts = [
				meta.description,
				*(text for field in meta.fields for text in (field.label, field.description)),
			]
			for text in texts:
				self.assertTrue(table.get((text, doctype), "").strip(), f"{doctype}: {text}")
			self.assertTrue(table.get((doctype, ""), "").strip(), doctype)

	def test_no_message_of_the_layer_is_context_free(self):
		"""Other modules own the other context-free rows of this shared file."""
		mine = {message for _path, _line, message, _context in message_calls()}
		context_free = [row[0] for row in rows() if len(row) < 3 or not row[2]]

		self.assertEqual(sorted(set(context_free) & mine), [])
		self.assertLessEqual(set(DOCTYPES), set(context_free))

	def test_a_message_reaches_the_user_in_turkish(self):
		frappe.clear_cache()
		original = frappe.local.lang
		frappe.local.lang = "tr"
		try:
			text = frappe._("Proposal not found.", context=CONTEXT)
		finally:
			frappe.local.lang = original

		self.assertEqual(
			text,
			{row[0]: row[1] for row in rows() if len(row) == 3 and row[2] == CONTEXT}["Proposal not found."],
		)

	def test_source_text_of_the_layer_carries_no_turkish_letters(self):
		contract = APP.parents[2] / "contracts" / "platform_core-ai.openapi.yaml"
		files = [
			*LAYER.rglob("*.py"),
			*LAYER.rglob("*.json"),
			APP / "api" / "ai.py",
			APP / "api" / "test_ai.py",
		]
		if contract.exists():
			files.append(contract)
		offenders = [
			f"{path.name}:{number}"
			for path in sorted(files)
			for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
			if TURKISH_LETTERS.search(line)
		]

		counts = {name: sum(row.startswith(f"{name}:") for row in offenders) for name in TURKISH_INPUT_LINES}
		self.assertEqual(counts, TURKISH_INPUT_LINES, offenders)
		allowed = TURKISH_INPUT_FILES | set(TURKISH_INPUT_LINES)
		self.assertEqual([row for row in offenders if row.split(":")[0] not in allowed], [])
