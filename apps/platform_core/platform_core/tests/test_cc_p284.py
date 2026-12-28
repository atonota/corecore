# SPDX-License-Identifier: MIT
"""A user formula is stored as a language-independent syntax tree (CC-P284).

The tests call the SDK's public functions `parse_formula` and `render_formula`. The real function
table in config/formula_functions.json is used. Each case builds its own formula text. No Frappe
site is needed, because the formula module does not import Frappe.
"""

import ast
import builtins
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from platform_core.sdk import formula
from platform_core.sdk.formula import FormulaError, parse_formula, render_formula

ROOT = Path(__file__).resolve().parents[4]
LOCALES = ROOT / "contracts" / "locales.json"
TABLE = Path(formula.__file__).resolve().parents[1] / "config" / "formula_functions.json"


class TurkishFormulaTest(unittest.TestCase):
	def test_cc_p284_a_turkish_sum_is_parsed_and_drawn_in_english(self):
		tree = parse_formula("=TOPLA(A1; 1,5)", "tr")

		self.assertEqual(
			tree,
			{
				"formula_version": 1,
				"expression": {
					"type": "call",
					"function": "SUM",
					"args": [{"type": "cell", "ref": "A1"}, {"type": "number", "value": "1.5"}],
				},
			},
		)
		stored = json.loads(json.dumps(tree))
		self.assertEqual(render_formula(stored, "en"), "=SUM(A1, 1.5)")
		self.assertEqual(render_formula(stored, "tr"), "=TOPLA(A1; 1,5)")

	def test_english_and_turkish_text_give_the_same_tree(self):
		turkish = parse_formula("=eğer(a2>=10; ortalama(b1:b3); -2^2*3,25)", "tr-TR")
		english = parse_formula("=IF(A2>=10, AVERAGE(B1:B3), -2^2*3.25)", "en-GB")

		self.assertEqual(turkish, english)
		self.assertEqual(render_formula(english, "tr"), "=EĞER(A2>=10; ORTALAMA(B1:B3); -2^2*3,25)")

	def test_parentheses_and_text_survive_a_round_trip(self):
		tree = parse_formula('=(A1+2)*3&"a;b ""c"""', "tr")

		self.assertEqual(render_formula(tree, "en"), '=(A1+2)*3&"a;b ""c"""')
		self.assertEqual(parse_formula(render_formula(tree, "en"), "en"), tree)

	def test_stored_trees_get_the_parentheses_they_need(self):
		def number(digits):
			return {"type": "number", "value": digits}

		def binary(operator, left, right):
			return {"type": "binary", "operator": operator, "left": left, "right": right}

		trees = {
			"=1-(2-3)": binary("-", number("1"), binary("-", number("2"), number("3"))),
			"=1-2-3": binary("-", binary("-", number("1"), number("2")), number("3")),
			"=-(2^2)": {"type": "unary", "operator": "-", "operand": binary("^", number("2"), number("2"))},
			"=(1+2)*3": binary("*", binary("+", number("1"), number("2")), number("3")),
		}
		for text, expression in trees.items():
			tree = {"formula_version": 1, "expression": expression}
			with self.subTest(text=text):
				self.assertEqual(render_formula(tree, "en"), text)
				self.assertEqual(parse_formula(text, "en"), tree)

	def test_decomposed_turkish_letters_are_read(self):
		decomposed = "=eg\u0306er(A1>1; 1; 2)"

		self.assertEqual(parse_formula(decomposed, "tr")["expression"]["function"], "IF")

	def test_turkish_function_names_follow_turkish_case(self):
		self.assertEqual(parse_formula("=min(A1; A2)", "tr")["expression"]["function"], "MIN")
		self.assertEqual(render_formula(parse_formula("=MIN(A1, A2)", "en"), "tr"), "=MİN(A1; A2)")


class RejectedFormulaTest(unittest.TestCase):
	def test_cc_p284_b_an_unknown_function_name_is_rejected(self):
		with self.assertRaises(FormulaError) as caught:
			parse_formula("=CARPIM(A1; 2)", "tr")

		self.assertEqual(caught.exception.code, "unknown_function")
		self.assertEqual(caught.exception.position, 1)

	def test_an_english_name_is_unknown_in_turkish(self):
		with self.assertRaises(FormulaError) as caught:
			parse_formula("=SUM(A1; 2)", "tr")
		self.assertEqual(caught.exception.code, "unknown_function")

	def test_a_stored_tree_with_an_unknown_function_is_not_drawn(self):
		with self.assertRaises(FormulaError) as caught:
			render_formula(
				{"formula_version": 1, "expression": {"type": "call", "function": "EXEC", "args": []}}, "en"
			)
		self.assertEqual(caught.exception.code, "unknown_function")

	def test_cc_p284_c_import_text_is_rejected_and_runs_no_code(self):
		attack = '=__import__("os").system("touch /tmp/cc_p284")'
		real_import = builtins.__import__

		def guarded_import(name, *args, **kwargs):
			if name == "os":
				raise AssertionError("The parser imported a module.")
			return real_import(name, *args, **kwargs)

		with (
			patch.object(builtins, "eval", side_effect=AssertionError("eval ran")) as fake_eval,
			patch.object(builtins, "exec", side_effect=AssertionError("exec ran")) as fake_exec,
			patch.object(builtins, "compile", side_effect=AssertionError("compile ran")) as fake_compile,
			patch.object(builtins, "__import__", side_effect=guarded_import),
			patch.object(os, "system", side_effect=AssertionError("os.system ran")) as fake_system,
			patch("subprocess.Popen", side_effect=AssertionError("a process ran")) as fake_popen,
		):
			for language, text in (
				("tr", attack),
				("en", attack),
				("en", "=__import__"),
				("tr", "=A1+__import__"),
			):
				with self.subTest(language=language, text=text), self.assertRaises(FormulaError):
					parse_formula(text, language)

		for fake in (fake_eval, fake_exec, fake_compile, fake_system, fake_popen):
			fake.assert_not_called()

	def test_the_module_never_names_eval_exec_or_compile(self):
		tree = ast.parse(Path(formula.__file__).read_text(encoding="utf-8"))
		names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
		imported = {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import | ast.ImportFrom)
			for alias in node.names
		} | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

		self.assertFalse({"eval", "exec", "compile", "__import__", "getattr"} & names)
		self.assertFalse({"__import__", "__builtins__", "__globals__"} & attributes)
		self.assertFalse({"builtins", "importlib", "os", "subprocess", "ast", "pickle"} & imported)

	def test_broken_text_is_rejected(self):
		cases = {
			("tr", "=TOPLA(A1, 2)"): "syntax",
			("tr", "=1.5"): "syntax",
			("en", "=SUM(A1; 2)"): "syntax",
			("en", "=SUM(A1, 2"): "syntax",
			("en", "=1+"): "syntax",
			("en", "=ROUND(A1)"): "argument_count",
			("en", "="): "syntax",
			("en", "=A1 B1"): "syntax",
			("de", "=SUM(A1)"): "unknown_language",
		}
		for (language, text), code in cases.items():
			with self.subTest(language=language, text=text), self.assertRaises(FormulaError) as caught:
				parse_formula(text, language)
			self.assertEqual(caught.exception.code, code)

	def test_deep_or_long_text_is_rejected(self):
		with self.assertRaises(FormulaError) as deep:
			parse_formula("=" + "(" * 200 + "1" + ")" * 200, "en")
		self.assertEqual(deep.exception.code, "too_deep")
		with self.assertRaises(FormulaError) as long:
			parse_formula("=" + "+".join(["1"] * 5000), "en")
		self.assertEqual(long.exception.code, "too_long")

	def test_mixed_operator_nesting_is_refused_without_a_crash(self):
		for level in ("(1=1&1+1*1^", "SUM(1=1&1+1*1^"):
			text = "=" + level * 128 + "1" + ")" * 128
			with self.subTest(level=level), self.assertRaises(FormulaError) as caught:
				parse_formula(text, "en")
			self.assertEqual(caught.exception.code, "too_deep")

	def test_a_formula_that_cannot_be_drawn_within_the_limit_is_refused(self):
		count = "COUNT(" + ",".join(["1"] * 255) + ")"
		count_calls = "=SUM(" + ",".join([count] * 7) + ")"
		self.assertLess(len(count_calls), formula.MAX_LENGTH)

		with self.assertRaises(FormulaError) as caught:
			parse_formula(count_calls, "en")
		self.assertEqual(caught.exception.code, "too_long")

	def test_every_accepted_formula_draws_back_in_every_language(self):
		text = "=SUM(" + ",".join(["COUNT(1)"] * 150) + ")"
		tree = parse_formula(text, "en")
		for language in ("en", "tr"):
			with self.subTest(language=language):
				self.assertEqual(parse_formula(render_formula(tree, language), language), tree)

	def test_a_forged_stored_tree_is_not_drawn(self):
		forged = [
			{"formula_version": 2, "expression": {"type": "number", "value": "1"}},
			{"formula_version": 1, "expression": {"type": "number", "value": "1e9"}},
			{"formula_version": 1, "expression": {"type": "cell", "ref": "A1)+B1"}},
			{
				"formula_version": 1,
				"expression": {"type": "binary", "operator": "**", "left": {}, "right": {}},
			},
			{"formula_version": 1, "expression": {"type": "number", "value": "1", "extra": True}},
			{"formula_version": 1, "expression": {"type": "call", "function": "SUM", "args": "A1"}},
			{"formula_version": 1, "expression": {"type": []}},
			{
				"formula_version": 1,
				"expression": {"type": "unary", "operator": [], "operand": {"type": "number", "value": "1"}},
			},
			{"formula_version": 1, "expression": {"type": "call", "function": [], "args": []}},
			[],
		]
		for tree in forged:
			with self.subTest(tree=tree), self.assertRaises(FormulaError):
				render_formula(tree, "en")


class FunctionTableTest(unittest.TestCase):
	def test_every_function_has_a_name_in_every_open_language(self):
		table = json.loads(TABLE.read_text(encoding="utf-8"))
		open_languages = json.loads(LOCALES.read_text(encoding="utf-8"))["open_languages"]

		# Names of closed languages stay in the table as drafts.
		self.assertLessEqual(set(open_languages), set(table["languages"]))
		self.assertEqual(table["functions"]["SUM"]["names"]["tr"], "TOPLA")
		for canonical, spec in table["functions"].items():
			with self.subTest(function=canonical):
				self.assertEqual(sorted(spec["names"]), sorted(table["languages"]))
				self.assertEqual(spec["names"]["en"], canonical)


if __name__ == "__main__":
	unittest.main()
