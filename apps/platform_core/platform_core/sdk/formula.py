# SPDX-License-Identifier: MIT
"""User formulas stored as a language-independent syntax tree (CC-P284).

`parse_formula(text, language)` reads a formula the user typed in one language and returns a JSON
syntax tree. `render_formula(tree, language)` draws a stored tree for another language.

The tree keeps the English key of each function and a decimal point in each number. The argument
separator, the decimal mark and the function names come from config/formula_functions.json. For
example Turkish writes `=TOPLA(A1; 1,5)` and English writes `=SUM(A1, 1.5)`. Both give one tree.

The parser is a small hand-written tokenizer and recursive descent parser. It never runs Python
code. A name that is not in the function table is refused. The tree is checked again before it is
drawn, so a forged stored tree is refused too. This module does not calculate the formula.
"""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

FUNCTIONS_FILE = Path(__file__).resolve().parents[1] / "config" / "formula_functions.json"
FORMULA_VERSION = 1
MAX_LENGTH = 4096
MAX_DEPTH = 128
# Each counted parser step uses at most two Python stack frames, well under the default limit of 1000.
MAX_PARSER_STEPS = 128

# Excel order: comparison, text join, addition, multiplication, power. A sign binds tighter than power.
BINARY_PRECEDENCE = {
	"=": 1,
	"<>": 1,
	"<": 1,
	">": 1,
	"<=": 1,
	">=": 1,
	"&": 2,
	"+": 3,
	"-": 3,
	"*": 4,
	"/": 4,
	"^": 5,
}
UNARY_OPERATORS = frozenset({"+", "-"})
UNARY_PRECEDENCE = 6
ATOM_PRECEDENCE = 7
CASE_RULES = {"tr": {"i": "İ"}, "az": {"i": "İ"}}

_CELL = re.compile(r"[A-Za-z]{1,3}[1-9][0-9]{0,6}")
_STORED_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_NAME = re.compile(r"[^\W\d]\w*")
_OPERATOR = re.compile(r"<>|<=|>=|[-+*/^&=<>]")
_SPACE = re.compile(r"\s+")
_NODE_KEYS = {
	"number": {"type", "value"},
	"string": {"type", "value"},
	"cell": {"type", "ref"},
	"range": {"type", "start", "end"},
	"unary": {"type", "operator", "operand"},
	"binary": {"type", "operator", "left", "right"},
	"call": {"type", "function", "args"},
}


class FormulaError(ValueError):
	"""A formula or a stored tree is refused. `code` names the reason, `position` the text index."""

	def __init__(self, code: str, message: str, position: int | None = None):
		super().__init__(message)
		self.code = code
		self.position = position


@dataclass(frozen=True, slots=True)
class FormulaLanguage:
	code: str
	argument_separator: str
	decimal_separator: str

	def upper(self, text: str) -> str:
		"""Turkish writes the capital of a dotted i with a dot. Python's upper() alone drops the dot."""
		rule = CASE_RULES.get(self.code)
		if rule:
			text = unicodedata.normalize("NFC", text).translate(str.maketrans(rule))
		return text.upper()


@dataclass(frozen=True, slots=True)
class FormulaFunction:
	key: str
	min_args: int
	max_args: int
	names: Mapping[str, str]


class FunctionTable:
	"""Languages and function names. The English key is stored. The local name is shown."""

	def __init__(self, table: Mapping[str, Any]):
		self._languages: dict[str, FormulaLanguage] = {}
		for code, marks in table["languages"].items():
			language = FormulaLanguage(code, marks["argument_separator"], marks["decimal_separator"])
			if language.argument_separator == language.decimal_separator:
				raise ValueError(f"The formula marks of {code} must differ.")
			if language.argument_separator not in ",;" or language.decimal_separator not in ".,":
				raise ValueError(f"The formula marks of {code} are not supported.")
			self._languages[code] = language
		self._functions: dict[str, FormulaFunction] = {}
		self._by_name: dict[str, dict[str, str]] = {code: {} for code in self._languages}
		for key, spec in table["functions"].items():
			function = FormulaFunction(key, spec["min_args"], spec["max_args"], dict(spec["names"]))
			if not 0 <= function.min_args <= function.max_args:
				raise ValueError(f"The argument count of {key} is wrong.")
			if set(function.names) != set(self._languages) or function.names.get("en") != key:
				raise ValueError(f"The function {key} needs one name in each language.")
			for code, name in function.names.items():
				local = self._languages[code].upper(name)
				if local != name or not _NAME.fullmatch(name) or _CELL.fullmatch(name):
					raise ValueError(f"The {code} name of {key} is not a capital function name.")
				if local in self._by_name[code]:
					raise ValueError(f"The {code} name {name} is listed twice.")
				self._by_name[code][local] = key
			self._functions[key] = function

	@property
	def languages(self) -> tuple[str, ...]:
		return tuple(self._languages)

	def language(self, language_tag: object) -> FormulaLanguage:
		code = language_tag.split("-", 1)[0].lower() if isinstance(language_tag, str) else ""
		if code not in self._languages:
			raise FormulaError("unknown_language", f"Formulas are not available in {language_tag!r}.")
		return self._languages[code]

	def find(self, typed_name: str, language: FormulaLanguage) -> FormulaFunction | None:
		key = self._by_name[language.code].get(language.upper(typed_name))
		return self._functions[key] if key else None

	def function(self, key: object) -> FormulaFunction | None:
		return self._functions.get(key) if isinstance(key, str) else None


@cache
def function_table() -> FunctionTable:
	return FunctionTable(json.loads(FUNCTIONS_FILE.read_text(encoding="utf-8")))


@dataclass(frozen=True, slots=True)
class _Token:
	kind: str
	text: str
	position: int


class _Tokenizer:
	"""Split the text into numbers, texts, names, operators and marks. Anything else is refused."""

	def __init__(self, language: FormulaLanguage):
		decimal = re.escape(language.decimal_separator)
		self._number = re.compile(rf"[0-9]+(?:{decimal}[0-9]+)?")
		self._separator = language.argument_separator
		self._decimal = language.decimal_separator

	def tokens(self, text: str, start: int) -> list[_Token]:
		tokens: list[_Token] = []
		index = start
		while index < len(text):
			if space := _SPACE.match(text, index):
				index = space.end()
				continue
			character = text[index]
			if number := self._number.match(text, index):
				tokens.append(_Token("number", number.group(), index))
				index = number.end()
			elif character == '"':
				index = self._string(text, index, tokens)
			elif name := _NAME.match(text, index):
				tokens.append(_Token("name", name.group(), index))
				index = name.end()
			elif character in "():":
				tokens.append(_Token(character, character, index))
				index += 1
			elif character == self._separator:
				tokens.append(_Token("separator", character, index))
				index += 1
			elif operator := _OPERATOR.match(text, index):
				tokens.append(_Token("operator", operator.group(), index))
				index = operator.end()
			else:
				raise FormulaError("syntax", f"The character {character!r} is not allowed here.", index)
		tokens.append(_Token("end", "", len(text)))
		return tokens

	def _string(self, text: str, start: int, tokens: list[_Token]) -> int:
		parts: list[str] = []
		index = start + 1
		while index < len(text):
			if text[index] != '"':
				parts.append(text[index])
				index += 1
			elif text.startswith('""', index):
				parts.append('"')
				index += 2
			else:
				tokens.append(_Token("string", "".join(parts), start))
				return index + 1
		raise FormulaError("syntax", "A text is not closed with a quotation mark.", start)


class _Parser:
	"""Recursive descent parser. Each method returns the node and the depth of its subtree."""

	def __init__(self, table: FunctionTable, language: FormulaLanguage, tokens: list[_Token]):
		self._table = table
		self._language = language
		self._tokens = tokens
		self._index = 0
		self._nesting = 0

	def parse(self) -> dict[str, Any]:
		node, _depth = self._expression(1)
		token = self._peek()
		if token.kind != "end":
			raise FormulaError("syntax", f"Unexpected {token.text!r}.", token.position)
		return node

	def _peek(self) -> _Token:
		return self._tokens[self._index]

	def _take(self) -> _Token:
		token = self._tokens[self._index]
		self._index += 1
		return token

	def _expect(self, kind: str) -> _Token:
		token = self._take()
		if token.kind != kind:
			found = token.text or "the end"
			raise FormulaError("syntax", f"Expected {kind!r} but found {found!r}.", token.position)
		return token

	def _enter(self, position: int) -> None:
		"""Count every recursive step, so mixed operators cannot exhaust the Python stack."""
		self._nesting += 1
		if self._nesting > MAX_PARSER_STEPS:
			raise FormulaError("too_deep", "The formula is nested too deeply.", position)

	def _expression(self, minimum: int) -> tuple[dict[str, Any], int]:
		self._enter(self._peek().position)
		left, depth = self._unary()
		while (token := self._peek()).kind == "operator" and BINARY_PRECEDENCE[token.text] >= minimum:
			self._take()
			right, right_depth = self._expression(BINARY_PRECEDENCE[token.text] + 1)
			depth = _checked_depth(1 + max(depth, right_depth), token.position)
			left = {"type": "binary", "operator": token.text, "left": left, "right": right}
		self._nesting -= 1
		return left, depth

	def _unary(self) -> tuple[dict[str, Any], int]:
		token = self._peek()
		if token.kind == "operator" and token.text in UNARY_OPERATORS:
			self._take()
			self._enter(token.position)
			operand, depth = self._unary()
			self._nesting -= 1
			return {"type": "unary", "operator": token.text, "operand": operand}, _checked_depth(
				depth + 1, token.position
			)
		return self._primary()

	def _primary(self) -> tuple[dict[str, Any], int]:
		token = self._take()
		if token.kind == "number":
			return {"type": "number", "value": token.text.replace(self._language.decimal_separator, ".")}, 1
		if token.kind == "string":
			return {"type": "string", "value": token.text}, 1
		if token.kind == "(":
			self._enter(token.position)
			node, depth = self._expression(1)
			self._expect(")")
			self._nesting -= 1
			return node, depth
		if token.kind == "name":
			if self._peek().kind == "(":
				return self._call(token)
			return self._reference(token)
		found = token.text or "the end"
		raise FormulaError("syntax", f"Expected a value but found {found!r}.", token.position)

	def _call(self, name: _Token) -> tuple[dict[str, Any], int]:
		function = self._table.find(name.text, self._language)
		if function is None:
			raise FormulaError("unknown_function", f"The function {name.text!r} is not known.", name.position)
		self._expect("(")
		self._enter(name.position)
		args: list[dict[str, Any]] = []
		depth = 0
		if self._peek().kind != ")":
			while True:
				argument, argument_depth = self._expression(1)
				args.append(argument)
				depth = max(depth, argument_depth)
				if self._peek().kind != "separator":
					break
				self._take()
		self._expect(")")
		self._nesting -= 1
		_check_arguments(function, len(args), name.position)
		return {"type": "call", "function": function.key, "args": args}, _checked_depth(
			depth + 1, name.position
		)

	def _reference(self, start: _Token) -> tuple[dict[str, Any], int]:
		if not _CELL.fullmatch(start.text):
			raise FormulaError("syntax", f"{start.text!r} is not a cell or a function.", start.position)
		if self._peek().kind != ":":
			return {"type": "cell", "ref": start.text.upper()}, 1
		self._take()
		end = self._expect("name")
		if not _CELL.fullmatch(end.text):
			raise FormulaError("syntax", f"{end.text!r} is not a cell.", end.position)
		return {"type": "range", "start": start.text.upper(), "end": end.text.upper()}, 1


def _checked_depth(depth: int, position: int | None) -> int:
	if depth > MAX_DEPTH:
		raise FormulaError("too_deep", "The formula is nested too deeply.", position)
	return depth


def _check_arguments(function: FormulaFunction, count: int, position: int | None) -> None:
	if not function.min_args <= count <= function.max_args:
		raise FormulaError(
			"argument_count",
			f"{function.key} takes {function.min_args} to {function.max_args} arguments, not {count}.",
			position,
		)


class _Renderer:
	"""Check a stored tree node by node and draw it with the marks and names of one language."""

	def __init__(self, table: FunctionTable, language: FormulaLanguage):
		self._table = table
		self._language = language
		self._drawers = {
			"number": self._number,
			"string": self._string,
			"cell": self._cell,
			"range": self._range,
			"unary": self._unary,
			"binary": self._binary,
			"call": self._call,
		}

	def draw(self, node: object, depth: int = 1) -> tuple[str, int]:
		"""Return the text and the precedence of the node."""
		if depth > MAX_DEPTH:
			raise FormulaError("too_deep", "The stored formula is nested too deeply.")
		kind = node.get("type") if isinstance(node, dict) else None
		if not isinstance(kind, str) or kind not in _NODE_KEYS or set(node) != _NODE_KEYS[kind]:
			raise FormulaError("invalid_tree", "The stored formula has an unknown node.")
		return self._drawers[kind](node, depth)

	def _number(self, node: dict, _depth: int) -> tuple[str, int]:
		digits = node["value"]
		if not isinstance(digits, str) or not _STORED_NUMBER.fullmatch(digits):
			raise FormulaError("invalid_tree", "The stored formula has an invalid number.")
		return digits.replace(".", self._language.decimal_separator), ATOM_PRECEDENCE

	def _string(self, node: dict, _depth: int) -> tuple[str, int]:
		if not isinstance(node["value"], str):
			raise FormulaError("invalid_tree", "The stored formula has an invalid text.")
		return '"' + node["value"].replace('"', '""') + '"', ATOM_PRECEDENCE

	def _cell(self, node: dict, _depth: int) -> tuple[str, int]:
		return _stored_cell(node["ref"]), ATOM_PRECEDENCE

	def _range(self, node: dict, _depth: int) -> tuple[str, int]:
		return f"{_stored_cell(node['start'])}:{_stored_cell(node['end'])}", ATOM_PRECEDENCE

	def _unary(self, node: dict, depth: int) -> tuple[str, int]:
		if not isinstance(node["operator"], str) or node["operator"] not in UNARY_OPERATORS:
			raise FormulaError("invalid_tree", "The stored formula has an invalid sign.")
		operand, precedence = self.draw(node["operand"], depth + 1)
		if precedence < UNARY_PRECEDENCE:
			operand = f"({operand})"
		return node["operator"] + operand, UNARY_PRECEDENCE

	def _binary(self, node: dict, depth: int) -> tuple[str, int]:
		operator = node["operator"]
		if not isinstance(operator, str) or operator not in BINARY_PRECEDENCE:
			raise FormulaError("invalid_tree", "The stored formula has an invalid operator.")
		own = BINARY_PRECEDENCE[operator]
		left, left_precedence = self.draw(node["left"], depth + 1)
		right, right_precedence = self.draw(node["right"], depth + 1)
		if left_precedence < own:
			left = f"({left})"
		if right_precedence <= own:
			right = f"({right})"
		return f"{left}{operator}{right}", own

	def _call(self, node: dict, depth: int) -> tuple[str, int]:
		function = self._table.function(node["function"])
		if function is None:
			raise FormulaError("unknown_function", f"The function {node['function']!r} is not known.")
		if not isinstance(node["args"], list):
			raise FormulaError("invalid_tree", "The stored formula has invalid arguments.")
		_check_arguments(function, len(node["args"]), None)
		args = [self.draw(argument, depth + 1)[0] for argument in node["args"]]
		separator = f"{self._language.argument_separator} "
		return f"{function.names[self._language.code]}({separator.join(args)})", ATOM_PRECEDENCE


def _stored_cell(ref: object) -> str:
	if not isinstance(ref, str) or not _CELL.fullmatch(ref) or ref != ref.upper():
		raise FormulaError("invalid_tree", "The stored formula has an invalid cell.")
	return ref


def parse_formula(text: object, language: str, table: FunctionTable | None = None) -> dict[str, Any]:
	"""Read a typed formula and return its JSON syntax tree. A wrong formula raises FormulaError."""
	table = table or function_table()
	formula_language = table.language(language)
	if not isinstance(text, str):
		raise FormulaError("syntax", "A formula must be text.")
	if len(text) > MAX_LENGTH:
		raise FormulaError("too_long", f"A formula may have at most {MAX_LENGTH} characters.")
	# Pasted text may write a letter and its accent as two characters. Error positions refer to the joined text.
	text = unicodedata.normalize("NFC", text)
	start = len(text) - len(text.lstrip())
	if text.startswith("=", start):
		start += 1
	tokens = _Tokenizer(formula_language).tokens(text, start)
	try:
		expression = _Parser(table, formula_language, tokens).parse()
	except RecursionError:
		raise FormulaError("too_deep", "The formula is nested too deeply.") from None
	tree = {"formula_version": FORMULA_VERSION, "expression": expression}
	# A saved formula must open again in every language. Local names and spaces can make it longer.
	for code in table.languages:
		if len(render_formula(tree, code, table)) > MAX_LENGTH:
			raise FormulaError("too_long", f"The formula is longer than {MAX_LENGTH} characters in {code}.")
	return tree


def render_formula(tree: object, language: str, table: FunctionTable | None = None) -> str:
	"""Draw a stored syntax tree with the marks and function names of the language."""
	table = table or function_table()
	formula_language = table.language(language)
	if (
		not isinstance(tree, dict)
		or set(tree) != {"formula_version", "expression"}
		or tree["formula_version"] != FORMULA_VERSION
		or type(tree["formula_version"]) is not int
	):
		raise FormulaError("invalid_tree", "The stored formula has an unknown version.")
	text, _precedence = _Renderer(table, formula_language).draw(tree["expression"])
	return f"={text}"
