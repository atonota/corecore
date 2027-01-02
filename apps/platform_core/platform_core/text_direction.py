# SPDX-License-Identifier: MIT
"""Writing direction of a language and the dir attribute of server documents (CC-P275).

The script of the language decides the direction. A script subtag in the language tag comes
first, such as Arab in az-Arab. Otherwise the usual script of the language counts. Arabic,
Hebrew, Persian and Urdu are written right to left, so ar, he, fa and ur give "rtl".

The bootstrap Locale, the notification emails and the PDF documents use this one rule. The
module imports no framework code, so every caller and test can load it.
"""

import re

LTR = "ltr"
RTL = "rtl"
TEXT_DIRECTIONS = (LTR, RTL)

# ISO 15924 scripts written right to left.
RTL_SCRIPTS = frozenset({"Adlm", "Arab", "Hebr", "Mand", "Nkoo", "Rohg", "Samr", "Syrc", "Thaa"})
# Usual script of a language written right to left. Every other language uses a left-to-right one.
LANGUAGE_SCRIPTS = {
	"ar": "Arab",
	"ckb": "Arab",
	"dv": "Thaa",
	"fa": "Arab",
	"he": "Hebr",
	"ps": "Arab",
	"sd": "Arab",
	"ug": "Arab",
	"ur": "Arab",
	"yi": "Hebr",
}

# Scripts whose letters join each other. Letter spacing breaks the joins, so it is turned off.
JOINING_SCRIPTS = frozenset({"Adlm", "Arab", "Mand", "Nkoo", "Rohg", "Syrc"})
JOINING_STYLE = '<style data-cc-p427="joined-letters">*{letter-spacing:0 !important}</style>'
# Unicode first strong isolate and pop directional isolate (UAX #9). A number or a code between
# them keeps its own direction inside right-to-left text.
FIRST_STRONG_ISOLATE = "\u2068"
POP_DIRECTIONAL_ISOLATE = "\u2069"

_LANGUAGE_TAG = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
_HTML_START = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_DIR_ATTRIBUTE = re.compile(r"""\sdir\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_LANG_ATTRIBUTE = re.compile(r"\slang\s*=", re.IGNORECASE)
_HEAD_END = re.compile(r"</head\s*>", re.IGNORECASE)
# Name of an argument that a select reads, such as assigner_gender in {assigner_gender, select, ...}.
_SELECT_ARGUMENT = re.compile(r"\{\s*([^\s,{}]+)\s*,\s*select\s*,")


def clean_language_tag(raw_tag) -> str | None:
	"""Language tag such as ar-EG or az-Arab-IR in normal case, or None when it is not valid."""
	if not isinstance(raw_tag, str) or not raw_tag.strip():
		return None
	parts = raw_tag.strip().replace("_", "-").split("-")
	normal = [parts[0].lower()]
	for part in parts[1:]:
		normal.append(part.title() if len(part) == 4 else part.upper())
	tag = "-".join(normal)
	return tag if _LANGUAGE_TAG.match(tag) else None


def language_script(language_tag) -> str | None:
	"""ISO 15924 script of the tag, such as Arab for ar-EG. None for a left-to-right default."""
	tag = clean_language_tag(language_tag)
	if tag is None:
		return None
	language, script, _region = _LANGUAGE_TAG.match(tag).groups()
	return script or LANGUAGE_SCRIPTS.get(language)


def text_direction(language_tag) -> str:
	"""Return "rtl" when the language tag is written right to left, else "ltr"."""
	return RTL if language_script(language_tag) in RTL_SCRIPTS else LTR


def isolate(text: str, language_tag) -> str:
	"""Keep a number or code in its own direction inside right-to-left text (CC-P427).

	Left-to-right text is returned as it is.
	"""
	if text_direction(language_tag) != RTL or not text:
		return text
	return f"{FIRST_STRONG_ISOLATE}{text}{POP_DIRECTIONAL_ISOLATE}"


def isolate_values(values, language_tag, *templates: str) -> dict:
	"""Isolate the text values of ICU messages in right-to-left text (CC-P427).

	A code such as INV-2027-0042 or a Latin name stays in its order in an Arabic email. A value
	that a select form of a template reads is kept plain, so the select still finds its form. A
	translation keeps the arguments of its English source, so the source templates are enough.
	"""
	sources = [template for template in templates if isinstance(template, str)]
	selectors = {name for template in sources for name in _SELECT_ARGUMENT.findall(template)}
	return {
		key: (argument if key in selectors else isolate(argument, language_tag))
		if isinstance(argument, str)
		else argument
		for key, argument in values.items()
	}


def with_joined_letters(html: str, language_tag) -> str:
	"""Keep the letters of a joining script, such as Arabic, joined in a rendered document.

	Letter spacing from a print style would split the letters. The style goes to the end of
	<head>, else after the root element. Other scripts get the document as it is.
	"""
	if language_script(language_tag) not in JOINING_SCRIPTS or JOINING_STYLE in html:
		return html
	head_end = _HEAD_END.search(html)
	root = _HTML_START.search(html)
	position = head_end.start() if head_end else (root.end() if root else 0)
	return html[:position] + JOINING_STYLE + html[position:]


def with_root_direction(html: str, language_tag) -> str:
	"""Write the direction of the language to the dir attribute of the document root.

	A full document keeps its <html> element and gets one dir attribute. Any earlier dir value is
	replaced. A document without lang gets the language tag too. An email body without an <html>
	element is wrapped in one root <div> that carries dir and lang.
	"""
	direction = text_direction(language_tag)
	tag = clean_language_tag(language_tag) or "en"
	match = _HTML_START.search(html)
	if match is None:
		return f'<div dir="{direction}" lang="{tag}">{html}</div>'
	start_tag = _DIR_ATTRIBUTE.sub("", match.group(0))
	attributes = f' dir="{direction}"'
	if not _LANG_ATTRIBUTE.search(start_tag):
		attributes += f' lang="{tag}"'
	start_tag = start_tag[:5] + attributes + start_tag[5:]
	return html[: match.start()] + start_tag + html[match.end() :]
