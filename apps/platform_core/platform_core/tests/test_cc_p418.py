# SPDX-License-Identifier: MIT
"""CC-P418: SDK error messages are written in en-GB and translated through `tr.po`.

Expected behaviour comes from task CC-P418 (GILT 4):

- CC-P418-A: a Turkish user gets an SDK error. The message reads in Turkish with today's meaning.
  An English user gets the same error in en-GB.
- CC-P418-B: someone adds a Turkish error message to the SDK code. The check fails and names the
  line.

The tests call the published SDK entry points (`preview`, `extract_field`, `Registry.register`)
and Frappe 16's own `frappe._`. Only the site cache is a stand-in: the translation catalogue is
read from the real `platform_core/locale/tr.po` with Babel's PO reader, which Frappe uses to
compile it, and keyed as `frappe.gettext.translate.get_translations_from_mo` keys it. Both users belong to the fictional site
`cc-p418.localhost`.
"""

import ast
import importlib
import io
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from babel.messages.pofile import read_po

import platform_core.sdk as sdk

SDK_DIR = Path(sdk.__file__).resolve().parent
APP_DIR = SDK_DIR.parent
REPO_ROOT = APP_DIR.parents[2]
TR_PO = APP_DIR / "locale" / "tr.po"
SITE = "cc-p418.localhost"
SDK_CONTEXT = "platform_core.sdk"

# Turkish text the SDK showed before CC-P418. The meaning must stay the same.
TODAY_IN_TURKISH = {
	"A module version is required.": "Modül sürümü gerekli.",
	"Invalid module definition.": "Geçersiz modül tanımı.",
	"The field is closed to suggestions.": "Alan öneriye kapalı.",
	"The record has changed.": "Kayıt değişti.",
	"Invalid suggestion.": "Geçersiz öneri.",
	"Invalid text.": "Geçersiz metin.",
	"Invalid record.": "Geçersiz kayıt.",
	"The linked record is not accessible.": "İlişkili kayıt erişilebilir değil.",
	"Invalid cell.": "Geçersiz hücre.",
	"The target row was not found.": "Hedef satır bulunamadı.",
}


def _catalogue(language):
	if language != "tr":
		return {}
	with TR_PO.open("rb") as handle:
		catalog = read_po(handle)
	return {f"{m.id}:{m.context}" if m.context else m.id: m.string for m in catalog if m.id and m.string}


@contextmanager
def _user(email, language, conf=None):
	"""One signed-in user of the test site. Frappe resolves `_()` with the user's language."""
	saved = {name: getattr(frappe.local, name) for name in ("site", "lang", "session", "conf") if hasattr(frappe.local, name)}
	frappe.local.site = SITE
	frappe.local.lang = language
	frappe.local.session = frappe._dict(user=email)
	frappe.local.conf = frappe._dict(conf or {})
	try:
		with patch("frappe.translate.get_all_translations", _catalogue):
			yield
	finally:
		for name in ("site", "lang", "session", "conf"):
			if name in saved:
				setattr(frappe.local, name, saved[name])
			elif hasattr(frappe.local, name):
				delattr(frappe.local, name)


def _message(call, *args, **kwargs):
	try:
		call(*args, **kwargs)
	except (ValueError, PermissionError, LookupError) as error:
		return type(error), str(error)
	raise AssertionError("The SDK call did not fail.")


def _sdk_message_sources():
	"""Literal message sources the SDK passes to its translation helper."""
	found = {}
	for path in sorted(SDK_DIR.glob("*.py")):
		if path.name.startswith("test_"):
			continue
		for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
			if (
				isinstance(node, ast.Call)
				and isinstance(node.func, ast.Name)
				and node.func.id == "sdk_message"
				and node.args
				and isinstance(node.args[0], ast.Constant)
			):
				found.setdefault(node.args[0].value, f"{path.name}:{node.lineno}")
	return found


class TurkishUserSeesTurkishErrors(unittest.TestCase):
	"""CC-P418-A."""

	doc = SimpleNamespace(doctype="Note", name="NOTE-0001", modified="2026-12-27 10:00:00")

	def errors(self, email, language):
		stale = "2026-12-26 09:00:00"
		current = self.doc.modified
		with _user(email, language, {"sdk_ai_fields": {}}):
			return [
				_message(sdk.preview, self.doc, {"field": "summary", "text": "Draft"}, stale),
				_message(sdk.preview, self.doc, ["not", "a", "reply"], current),
				_message(sdk.preview, self.doc, {"field": "summary", "text": "   "}, current),
				_message(sdk.preview, self.doc, {"field": "customer", "record": ""}, current),
				_message(sdk.extract_field, self.doc, "summary", "Fictional source text"),
				_message(
					sdk.Registry({"demo_notes"}, {"demo_notes"}).register,
					sdk.Extension("demo_notes", "notes", ("list",), ""),
				),
			]

	def test_turkish_user_reads_todays_turkish_message(self):
		self.assertEqual(
			self.errors("turkish.user@example.invalid", "tr"),
			[
				(ValueError, "Kayıt değişti."),
				(ValueError, "Geçersiz öneri."),
				(ValueError, "Geçersiz metin."),
				(ValueError, "Geçersiz kayıt."),
				(PermissionError, "Alan öneriye kapalı."),
				(ValueError, "Modül sürümü gerekli."),
			],
		)

	def test_english_user_reads_the_en_gb_source(self):
		self.assertEqual(
			self.errors("english.user@example.invalid", "en-GB"),
			[
				(ValueError, "The record has changed."),
				(ValueError, "Invalid suggestion."),
				(ValueError, "Invalid text."),
				(ValueError, "Invalid record."),
				(PermissionError, "The field is closed to suggestions."),
				(ValueError, "A module version is required."),
			],
		)

	def test_every_sdk_message_has_a_turkish_row(self):
		sources = _sdk_message_sources()
		self.assertTrue(set(TODAY_IN_TURKISH) <= set(sources), sorted(set(TODAY_IN_TURKISH) - set(sources)))
		catalogue = _catalogue("tr")
		missing = {
			source: where for source, where in sources.items() if f"{source}:{SDK_CONTEXT}" not in catalogue
		}
		self.assertEqual(missing, {})
		for source, turkish in TODAY_IN_TURKISH.items():
			self.assertEqual(catalogue[f"{source}:{SDK_CONTEXT}"], turkish)


def _checker():
	path = str(REPO_ROOT / "dev" / "ai_readiness")
	if path not in sys.path:
		sys.path.insert(0, path)
	return importlib.import_module("sdk_source_language")


class TurkishSourceTextFailsTheCheck(unittest.TestCase):
	"""CC-P418-B."""

	def test_new_turkish_error_message_fails_and_names_the_line(self):
		with tempfile.TemporaryDirectory() as temp_root:
			module = Path(temp_root) / "apps/platform_core/platform_core/sdk/sample_module.py"
			module.parent.mkdir(parents=True)
			module.write_text(
				"def check(value):\n"
				"\tif not value:\n"
				"\t\traise ValueError(\"Geçersiz değer\")\n",
				encoding="utf-8",
			)
			output = io.StringIO()
			with redirect_stdout(output):
				code = _checker().main(["--root", temp_root])
		self.assertEqual(code, 1)
		self.assertIn("apps/platform_core/platform_core/sdk/sample_module.py:3 [sdk-source-language]", output.getvalue())

	def test_sdk_folder_has_no_turkish_message_source(self):
		output = io.StringIO()
		with redirect_stdout(output):
			code = _checker().main(["--root", str(REPO_ROOT)])
		self.assertEqual((code, output.getvalue()), (0, ""))


if __name__ == "__main__":
	unittest.main()
