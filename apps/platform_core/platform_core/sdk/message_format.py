# SPDX-License-Identifier: MIT
"""Server messages with plural, ordinal, select and list forms (CC-P259).

`format_message(message, values, language_tag)` reads a subset of ICU MessageFormat 1.0:

- `{name}` writes a value. A list or tuple value is written as a list of the language,
  Turkish joins the last two items with its own word for "and".
- `{count, plural, =0 {...} one {...} other {...}}` picks a form by the CLDR plural rules.
  The six CLDR classes are zero, one, two, few, many and other. `offset:n` is accepted.
- `{place, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}` picks an ordinal form.
- `{gender, select, female {...} male {...} other {...}}` picks a form by a key.
- `#` inside a plural or ordinal form writes the number in the language's number format.
- An apostrophe quotes a brace: `'{'` writes "{". Two apostrophes write one apostrophe.

Every plural, ordinal and select needs an `other` form. When the person's gender is unknown,
select writes the `other` form. When the organisation asks for gender-neutral language,
select always writes the `other` form, whatever the value.

A message is one full sentence. Do not build a sentence by joining translated parts with `+`.
dev/check_translations.py reports such joins.

Babel holds the CLDR plural and list rules. Frappe 16 already installs it (Babel~=2.18.0).
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from babel import Locale, UnknownLocaleError
from babel.lists import format_list as _babel_format_list
from babel.numbers import format_decimal

PLURAL_CATEGORIES = ("zero", "one", "two", "few", "many", "other")
OTHER = "other"
FALLBACK_LANGUAGE = "en"
_SPECIAL_AFTER_QUOTE = frozenset("{}#|")


class MessageFormatError(ValueError):
	"""The message text does not follow the supported ICU MessageFormat syntax."""

	def __init__(self, reason: str, message: str):
		super().__init__(f"{reason}: {message}")
		self.reason = reason


@dataclass(frozen=True, slots=True)
class _Text:
	text: str


@dataclass(frozen=True, slots=True)
class _Argument:
	name: str


@dataclass(frozen=True, slots=True)
class _Pound:
	pass


@dataclass(frozen=True, slots=True)
class _Choice:
	name: str
	kind: str  # plural, selectordinal or select
	forms: tuple[tuple[str, tuple], ...]
	offset: int = 0

	def form(self, key: str) -> tuple | None:
		for form_key, parts in self.forms:
			if form_key == key:
				return parts
		return None


_KINDS = ("plural", "selectordinal", "select")


class _Parser:
	def __init__(self, source: str):
		self.source = source
		self.at = 0

	def fail(self, reason: str):
		raise MessageFormatError(reason, self.source)

	def parse(self) -> tuple:
		parts = self.read_parts(in_choice=False, in_plural=False)
		if self.at < len(self.source):
			self.fail("unmatched closing brace")
		return parts

	def skip_space(self) -> None:
		while self.at < len(self.source) and self.source[self.at].isspace():
			self.at += 1

	def read_word(self) -> str:
		self.skip_space()
		start = self.at
		while self.at < len(self.source) and not (
			self.source[self.at].isspace() or self.source[self.at] in ",{}"
		):
			self.at += 1
		return self.source[start : self.at]

	def expect(self, char: str) -> None:
		self.skip_space()
		if self.at >= len(self.source) or self.source[self.at] != char:
			self.fail(f'expected "{char}"')
		self.at += 1

	def read_quoted(self, in_plural: bool) -> str | None:
		"""Read text after an apostrophe. Return None when the apostrophe is plain text."""
		source = self.source
		following = source[self.at + 1] if self.at + 1 < len(source) else ""
		if following == "'":
			self.at += 2
			return "'"
		if following not in _SPECIAL_AFTER_QUOTE or (following in "#|" and not in_plural):
			return None
		self.at += 1
		text = ""
		while self.at < len(source):
			char = source[self.at]
			if char == "'":
				if self.at + 1 < len(source) and source[self.at + 1] == "'":
					text += "'"
					self.at += 2
					continue
				self.at += 1
				return text
			text += char
			self.at += 1
		return text

	def read_parts(self, in_choice: bool, in_plural: bool) -> tuple:
		parts: list = []
		text = ""

		def flush() -> None:
			nonlocal text
			if text:
				parts.append(_Text(text))
				text = ""

		source = self.source
		while self.at < len(source):
			char = source[self.at]
			if char == "}":
				if not in_choice:
					self.fail("unmatched closing brace")
				break
			if char == "'":
				quoted = self.read_quoted(in_plural)
				if quoted is not None:
					text += quoted
					continue
			elif char == "#" and in_plural:
				flush()
				parts.append(_Pound())
				self.at += 1
				continue
			elif char == "{":
				flush()
				self.at += 1
				parts.append(self.read_argument(in_plural))
				continue
			text += char
			self.at += 1
		flush()
		return tuple(parts)

	def read_argument(self, in_plural: bool):
		name = self.read_word()
		if not name.isidentifier() or not name.isascii():
			self.fail(f'invalid variable name "{name}"')
		self.skip_space()
		if self.at < len(self.source) and self.source[self.at] == "}":
			self.at += 1
			return _Argument(name)
		self.expect(",")
		kind = self.read_word()
		if kind not in _KINDS:
			self.fail(f'unsupported argument type "{kind}"')
		self.expect(",")
		offset = 0
		self.skip_space()
		if kind == "plural" and self.source.startswith("offset:", self.at):
			self.at += len("offset:")
			digits = self.read_word()
			if not digits.isdigit():
				self.fail("offset must be a whole number")
			offset = int(digits)
		forms: list[tuple[str, tuple]] = []
		while True:
			self.skip_space()
			if self.at >= len(self.source):
				self.fail("unclosed brace")
			if self.source[self.at] == "}":
				self.at += 1
				break
			key = self.read_word()
			self.check_key(kind, key)
			if any(key == known for known, _parts in forms):
				self.fail(f'repeated form "{key}"')
			self.expect("{")
			nested_plural = in_plural or kind != "select"
			form_parts = self.read_parts(in_choice=True, in_plural=nested_plural)
			if self.at >= len(self.source):
				self.fail("unclosed brace")
			self.at += 1
			forms.append((key, form_parts))
		if not any(key == OTHER for key, _parts in forms):
			self.fail(f'{kind} needs an "other" form')
		return _Choice(name=name, kind=kind, forms=tuple(forms), offset=offset)

	def check_key(self, kind: str, key: str) -> None:
		if kind == "select":
			if not key or not key.isidentifier() or not key.isascii():
				self.fail(f'invalid select key "{key}"')
			return
		if key.startswith("=") and key[1:].isdigit():
			return
		if key not in PLURAL_CATEGORIES:
			self.fail(f'invalid plural form "{key}"')


@lru_cache(maxsize=512)
def parse_message(message: str) -> tuple:
	"""Parse and check a message once. A wrong message raises MessageFormatError."""
	if not isinstance(message, str):
		raise MessageFormatError("message must be text", repr(message))
	return _Parser(message).parse()


@lru_cache(maxsize=64)
def resolve_locale(language_tag: str | None) -> Locale:
	"""Return the Babel locale of a tag such as tr, en-GB or ar. Unknown tags fall back to English."""
	tag = (language_tag or "").strip().replace("_", "-")
	candidates = [tag, tag.partition("-")[0]] if tag else []
	for candidate in candidates:
		try:
			return Locale.parse(candidate, sep="-")
		except (UnknownLocaleError, ValueError, TypeError):
			continue
	return Locale.parse(FALLBACK_LANGUAGE)


def plural_category(number, language_tag: str | None, *, ordinal: bool = False) -> str:
	"""Return the CLDR class of a number: zero, one, two, few, many or other."""
	locale = resolve_locale(language_tag)
	rule = locale.ordinal_form if ordinal else locale.plural_form
	return rule(_number(number, "number"))


def format_list(items: Iterable[object], language_tag: str | None, style: str = "standard") -> str:
	"""Join items the way the language writes a list, with that language's word for "and"."""
	words = [str(entry) for entry in items]
	return _babel_format_list(words, style=style, locale=resolve_locale(language_tag))


def format_message(
	message: str,
	values: Mapping[str, object] | None,
	language_tag: str | None,
	*,
	gender_neutral: bool = False,
) -> str:
	"""Write a message with its values in the given language.

	`gender_neutral=True` makes every select write its `other` form.
	"""
	return _render(parse_message(message), values or {}, language_tag, None, gender_neutral)


def _number(raw_number, name: str):
	if isinstance(raw_number, bool) or not isinstance(raw_number, (int, float, Decimal)):
		raise TypeError(f"{name} must be a number")
	if not math.isfinite(raw_number):
		raise ValueError(f"{name} must be a finite number")
	return raw_number


def _render(parts: tuple, values: Mapping[str, object], language_tag, pound, gender_neutral: bool) -> str:
	written: list[str] = []
	for part in parts:
		if isinstance(part, _Text):
			written.append(part.text)
		elif isinstance(part, _Pound):
			written.append(format_decimal(pound, locale=resolve_locale(language_tag)))
		elif isinstance(part, _Argument):
			written.append(_write_value(values[part.name], language_tag))
		else:
			form, pound_value = _choose(part, values, language_tag, pound, gender_neutral)
			written.append(_render(form, values, language_tag, pound_value, gender_neutral))
	return "".join(written)


def _write_value(argument, language_tag) -> str:
	if isinstance(argument, (list, tuple)):
		return format_list(argument, language_tag)
	return str(argument)


def _choose(choice: _Choice, values: Mapping[str, object], language_tag, pound, gender_neutral: bool):
	if choice.kind == "select":
		selector = values.get(choice.name)
		key = OTHER if gender_neutral or selector is None else str(selector)
		form = choice.form(key) if key.isidentifier() else None
		return (form if form is not None else choice.form(OTHER)), pound
	if choice.name not in values:
		raise KeyError(choice.name)
	number = _number(values[choice.name], choice.name)
	exact = choice.form(f"={int(number)}") if number == int(number) else None
	shown = number - choice.offset
	if exact is not None:
		return exact, shown
	category = plural_category(shown, language_tag, ordinal=choice.kind == "selectordinal")
	form = choice.form(category)
	return (form if form is not None else choice.form(OTHER)), shown
