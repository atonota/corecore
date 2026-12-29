# SPDX-License-Identifier: MIT
"""Stand-in for `nh3` in test runs without a bench. Frappe 16 ships the real package.

It follows the `nh3.clean` arguments that `platform_core.shell.public_html` passes, so the tests
of the page services run on any machine. It proves nothing about the real parser, so tests that try
to bypass the sanitizer use `requires_real_nh3` and skip here.
"""

from __future__ import annotations

import types
import unittest
from html import escape
from html.parser import HTMLParser

VOID_TAGS = frozenset({"br", "col", "hr", "img", "source"})
try:
	# The stand-in has no `ALLOWED_TAGS`, so it never counts as the real package.
	from nh3 import ALLOWED_TAGS as _REAL_ALLOWED_TAGS

	REAL_NH3_INSTALLED = bool(_REAL_ALLOWED_TAGS)
except ImportError:
	REAL_NH3_INSTALLED = False
requires_real_nh3 = unittest.skipUnless(REAL_NH3_INSTALLED, "Sanitizer bypass tests need the real nh3 package.")


class _AllowlistWriter(HTMLParser):
	def __init__(self, options: dict) -> None:
		super().__init__(convert_charrefs=True)
		self._options = options
		self._dropped_depth: list[str] = []
		self.parts: list[str] = []

	def _allowed_attribute(self, tag: str, attribute: str) -> bool:
		allowed = self._options["attributes"]
		return (
			attribute in allowed.get("*", ())
			or attribute in allowed.get(tag, ())
			or attribute.startswith(tuple(self._options["generic_attribute_prefixes"]))
		)

	def handle_starttag(self, tag, attrs):
		if tag in self._options["clean_content_tags"]:
			self._dropped_depth.append(tag)
		if self._dropped_depth or tag not in self._options["tags"]:
			return
		kept = ""
		for attribute, content in attrs:
			if not self._allowed_attribute(tag, attribute):
				continue
			content = self._options["attribute_filter"](tag, attribute, content or "")
			if content is not None:
				kept += f' {attribute}="{escape(content)}"'
		self.parts.append(f"<{tag}{kept}>")

	def handle_endtag(self, tag):
		if self._dropped_depth:
			if tag == self._dropped_depth[-1]:
				self._dropped_depth.pop()
		elif tag in self._options["tags"] and tag not in VOID_TAGS:
			self.parts.append(f"</{tag}>")

	def handle_data(self, page_text):
		if not self._dropped_depth:
			self.parts.append(escape(page_text, quote=False))


def clean(markup: str, **options: object) -> str:
	writer = _AllowlistWriter(options)
	writer.feed(markup)
	writer.close()
	return "".join(writer.parts)


def missing_nh3_modules() -> dict[str, types.ModuleType]:
	"""Return the stand-in module only when the real package is not installed."""
	if REAL_NH3_INSTALLED:
		return {}
	module = types.ModuleType("nh3")
	module.clean = clean
	return {"nh3": module}
