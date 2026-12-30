# SPDX-License-Identifier: MIT
"""CC-P275: the opening data carries text direction, trend colours and a density hint.

Expected behaviour comes from task CC-P275 and from the Locale component of
contracts/platform_core-shell.openapi.yaml:

- CC-P275-A: the user's language is ar. The bootstrap returns text_direction "rtl".
- CC-P275-B: the user's region is JP. The bootstrap returns trend_colors with a red rise.
- CC-P275-C: the user chooses the compact density. The bootstrap returns density_hint "compact".
- The emails and PDF documents the server produces write the same direction to the dir
  attribute of their root element.

Each sample builds its own trial site (`cc-p275-*.test`) with its own synthetic user. The
bootstrap samples run through the product entry point `platform_core.api.shell.get_bootstrap`,
with the same Frappe stand-ins as CC-P247. The email sample runs through the product email
channel and the PDF sample through the installed PDF entry points. No message is sent and no
PDF is rendered. All data is synthetic.
"""

import importlib
import sys
import types
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from platform_core import locale_chain
from platform_core.tests.test_cc_p247 import PACKAGE, CCP247Sandbox, session_locale

HOST = "https://cc-p275-pdf.test"


def _sandbox(name: str, language: str, country: str | None = None) -> CCP247Sandbox:
	return CCP247Sandbox(f"cc-p275-{name}.test", f"trial.{name}@cc-p275-{name}.test", language, country)


def _load_with_frappe(module_name: str, frappe_stand_in) -> types.ModuleType:
	"""Import one product module against a Frappe stand-in when no bench is installed."""
	if "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None:
		return importlib.import_module(module_name)
	with (
		patch.object(sys, "path", [str(PACKAGE.parent), *sys.path]),
		patch.dict(sys.modules, {"frappe": frappe_stand_in}),
	):
		sys.modules.pop(module_name, None)
		return importlib.import_module(module_name)


class OpenedLanguages(unittest.TestCase):
	"""Arabic and Korean are closed for users. These tests open them to keep the region rules checked."""

	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(locale_chain, "OPEN_LANGUAGES", ("en", "tr", "ar", "ko")))


class TestCCP275TextDirection(OpenedLanguages):
	def test_cc_p275_a_arabic_user_gets_rtl(self):
		payload = _sandbox("a", "ar-EG", "EG").open_panel()
		self.assertEqual(payload["locale"]["text_direction"], "rtl")

	def test_left_to_right_languages_get_ltr(self):
		for language in ("tr-TR", "en-GB", "ja-JP"):
			with self.subTest(language=language):
				payload = _sandbox("ltr", language).open_panel()
				self.assertEqual(payload["locale"]["text_direction"], "ltr")

	def test_script_of_the_language_decides(self):
		for language_tag, direction in (
			("ar", "rtl"),
			("he-IL", "rtl"),
			("fa-IR", "rtl"),
			("ur-PK", "rtl"),
			("az-Arab-IR", "rtl"),
			("az-Latn-AZ", "ltr"),
			("ar-Latn", "ltr"),
			("tr", "ltr"),
			("", "ltr"),
			(None, "ltr"),
		):
			with self.subTest(language_tag=language_tag):
				self.assertEqual(session_locale.text_direction(language_tag), direction)


class TestCCP275TrendColours(OpenedLanguages):
	def test_cc_p275_b_user_in_japan_sees_a_rise_in_red(self):
		# The English (United Kingdom) interface would point to green. The region decides.
		payload = _sandbox("b", "en-GB", "JP").open_panel()
		self.assertEqual(payload["locale"]["trend_colors"], {"increase": "red", "decrease": "green"})

	def test_user_in_turkey_sees_a_rise_in_green(self):
		payload = _sandbox("b-tr", "tr-TR", "TR").open_panel()
		self.assertEqual(payload["locale"]["trend_colors"], {"increase": "green", "decrease": "red"})

	def test_language_region_decides_when_the_country_is_unknown(self):
		payload = _sandbox("b-kr", "ko-KR").open_panel()
		self.assertEqual(payload["locale"]["trend_colors"]["increase"], "red")


class TestCCP275DensityHint(unittest.TestCase):
	def test_cc_p275_c_users_compact_choice_wins(self):
		# Turkey's default is comfortable. The user's own choice comes first.
		sandbox = _sandbox("c", "tr-TR", "TR")
		with patch.object(session_locale, "frappe", sandbox.frappe):
			session_locale.set_density_hint(sandbox.user, "compact")
		self.assertEqual(sandbox.open_panel()["locale"]["density_hint"], "compact")

	def test_region_default_applies_without_a_choice(self):
		self.assertEqual(_sandbox("c-jp", "en-GB", "JP").open_panel()["locale"]["density_hint"], "compact")
		self.assertEqual(
			_sandbox("c-tr", "tr-TR", "TR").open_panel()["locale"]["density_hint"], "comfortable"
		)

	def test_comfortable_choice_wins_over_a_compact_region(self):
		sandbox = _sandbox("c-cn", "zh-CN", "CN")
		sandbox.db.set_default("density_hint", "comfortable", sandbox.user)
		self.assertEqual(sandbox.open_panel()["locale"]["density_hint"], "comfortable")

	def test_unknown_density_choice_is_refused(self):
		sandbox = _sandbox("c-bad", "tr-TR", "TR")
		with patch.object(session_locale, "frappe", sandbox.frappe), self.assertRaises(Exception):
			session_locale.set_density_hint(sandbox.user, "tiny")
		self.assertIsNone(sandbox.db.get_default("density_hint", sandbox.user))


class TestCCP275ServerDocuments(unittest.TestCase):
	def test_email_root_carries_the_direction_of_its_language(self):
		notification_email = _load_with_frappe("platform_core.notification_email", SimpleNamespace())
		for locale, direction in (("ar", "rtl"), ("tr", "ltr"), ("en-GB", "ltr")):
			with self.subTest(locale=locale):
				sendmail = Mock()
				db = SimpleNamespace(exists=lambda _doctype, _filters: False)
				channel = notification_email.FrappeEmailChannel(db, sendmail)
				channel.deliver(
					recipient="trial.mail@cc-p275-mail.test",
					delivery_id=f"cc-p275-{locale}",
					subject="Sample",
					message="<p>Sample message</p>",
					locale=locale,
				)
				message = sendmail.call_args.kwargs["message"]
				self.assertTrue(message.startswith(f'<div dir="{direction}" lang="{locale}">'), message)
				self.assertIn("<p>Sample message</p>", message)

	def test_pdf_root_carries_the_direction_of_the_print_language(self):
		chrome = Mock(name="get_chrome_pdf", return_value=b"%PDF-chrome")
		wkhtmltopdf = Mock(name="get_pdf", return_value=b"%PDF-wk")
		pdf = ModuleType("frappe.utils.pdf")
		pdf.get_chrome_pdf, pdf.get_pdf = chrome, wkhtmltopdf
		pdf.get_host_url = Mock(return_value=HOST)
		page = ModuleType("frappe.utils.pdf_generator.page")
		page.read_external_resource = Mock()
		frappe_stand_in = SimpleNamespace(
			_=lambda text: text,
			throw=Mock(side_effect=PermissionError),
			local=SimpleNamespace(lang="ar"),
			utils=SimpleNamespace(pdf=pdf),
		)
		guard = _load_with_frappe("platform_core.net.pdf_guard", frappe_stand_in)
		modules = {
			"frappe": frappe_stand_in,
			"frappe.utils": frappe_stand_in.utils,
			"frappe.utils.pdf": pdf,
			"frappe.utils.pdf_generator": ModuleType("frappe.utils.pdf_generator"),
			"frappe.utils.pdf_generator.page": page,
		}
		document = '<!doctype html><html lang="ar" dir="ltr"><body><p>Sample</p></body></html>'
		with patch.dict(sys.modules, modules), patch.object(guard, "frappe", frappe_stand_in):
			guard.install()
			pdf.get_chrome_pdf(None, document, {}, None, "chrome")
			pdf.get_pdf(document)
			frappe_stand_in.local.lang = "tr"
			pdf.get_pdf(document)
		self.assertIn('<html dir="rtl" lang="ar">', chrome.call_args.args[1])
		self.assertIn('<html dir="rtl" lang="ar">', wkhtmltopdf.call_args_list[0].args[0])
		self.assertIn('<html dir="ltr" lang="ar">', wkhtmltopdf.call_args_list[1].args[0])
		self.assertNotIn('dir="ltr"', chrome.call_args.args[1])


if __name__ == "__main__":
	unittest.main()
