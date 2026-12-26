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

_LANGUAGE_TAG = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")
_HTML_START = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_DIR_ATTRIBUTE = re.compile(r"""\sdir\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_LANG_ATTRIBUTE = re.compile(r"\slang\s*=", re.IGNORECASE)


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


def text_direction(language_tag) -> str:
	"""Return "rtl" when the language tag is written right to left, else "ltr"."""
	tag = clean_language_tag(language_tag)
	if tag is None:
		return LTR
	language, script, _region = _LANGUAGE_TAG.match(tag).groups()
	script = script or LANGUAGE_SCRIPTS.get(language)
	return RTL if script in RTL_SCRIPTS else LTR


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
