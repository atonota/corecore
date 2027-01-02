# SPDX-License-Identifier: MIT
"""CC-P427: Arabic is a right-to-left trial language that opens only on a trial site.

Expected behaviour comes from task CC-P427 and contracts/locales.json (trial_languages):

- CC-P427-A: an Arabic user on a trial site gets a notification. The email is right to left.
  A number or code keeps its own direction. Plural and select forms still work.
- CC-P427-B: an Arabic PDF is made. Its root is right to left, the text keeps its order and no
  print style can split the joined letters.
- CC-P427-C: on a live site Arabic is not in the language list and the chain skips it.

Each sample builds its own site `cc-p427-*.test` with its own synthetic Arabic user. The samples
run through the product entry points: the notification dispatcher, the installed PDF entry
points, the request language hook and the bootstrap language list. Only Frappe is stood in. No
message is sent and no PDF is rendered. Real Chrome shaping is checked on the trial site only.
"""

import html
import importlib
import importlib.abc
import importlib.machinery
import sys
import types
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
ARABIC_TEXT = "فاتورة رقم INV-2027-0042"
ISOLATED_CODE = "\u2068INV-2027-0042\u2069"
NOTIFICATION = {
	"subject": "{count, plural, one {# new task} other {# new tasks}}: {code}",
	"message": "{assigner_gender, select, female {She gave you} other {They gave you}}"
	" {count, plural, one {# task} other {# tasks}}. Code: {code}.",
}
ARABIC_CATALOGUE = {
	NOTIFICATION["subject"]: "{count, plural, one {مهمة جديدة} two {مهمتان جديدتان} few {# مهام جديدة}"
	" other {# مهمة جديدة}}: {code}",
	NOTIFICATION["message"]: "{assigner_gender, select, female {أرسلت لك} other {أرسلوا لك}}"
	" {count, plural, one {مهمة واحدة} two {مهمتين} few {# مهام} other {# مهمة}}. الرمز: {code}.",
}


class _FrappeStandIn(importlib.abc.MetaPathFinder, importlib.abc.Loader):
	"""Stands in every Frappe module when no bench is installed. Names are test doubles."""

	ROOTS = frozenset({"frappe", "werkzeug", "redis", "pydantic"})

	def find_spec(self, name, path, target=None):
		if name.split(".")[0] in self.ROOTS:
			return importlib.machinery.ModuleSpec(name, self, is_package=True)
		return None

	def create_module(self, spec):
		module = types.ModuleType(spec.name)
		module.__path__ = []

		def stand_in(attribute):
			if attribute.startswith("__"):
				raise AttributeError(attribute)
			if attribute[0].isupper():
				return type(attribute, (Exception,), {})
			return MagicMock(name=f"{spec.name}.{attribute}")

		module.__getattr__ = stand_in
		return module

	def exec_module(self, module):
		pass


def _load(*names):
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	finder = _FrappeStandIn()
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	with patch.object(sys, "meta_path", [finder, *sys.meta_path]):
		loaded = [importlib.import_module(name) for name in names]
	# Only the stand-ins leave sys.modules. Real packages, such as Babel, stay loaded once.
	for name in [name for name in sys.modules if name.split(".")[0] in _FrappeStandIn.ROOTS]:
		del sys.modules[name]
	return loaded


locale_chain, notification_email, pdf_guard, request_language, bootstrap = _load(
	"platform_core.locale_chain",
	"platform_core.notification_email",
	"platform_core.net.pdf_guard",
	"platform_core.request_language",
	"platform_core.shell.bootstrap",
)


def _site(name: str, environment: str | None, language: str = "ar-EG") -> SimpleNamespace:
	"""One synthetic site with one user. environment None means a live site without the setting."""
	user = f"trial.arabic@{name}"
	return SimpleNamespace(
		user=user,
		conf={"site_environment": environment} if environment else {},
		db=SimpleNamespace(
			get_value=lambda doctype, _name, field: (
				language if (doctype, field) == ("User", "language") else None
			),
			get_single_value=lambda _doctype, _field: None,
			exists=lambda _doctype, _filters=None: False,
		),
		local=SimpleNamespace(form_dict={}, lang=language, site=name, session=SimpleNamespace(user=user)),
		get_hooks=lambda _hook: [],
	)


def _notify(site: SimpleNamespace, count: int = 2):
	sendmail = Mock(name="sendmail")
	dispatcher = notification_email.NotificationDispatcher(
		preferences=SimpleNamespace(allowed_channels=lambda _recipient, _event=None: ("email",)),
		queue_selector=SimpleNamespace(select=lambda _event=None: "default"),
		in_app_channel=None,
		email_channel=notification_email.FrappeEmailChannel(site.db, sendmail),
		translate=lambda text, lang, context: (
			ARABIC_CATALOGUE.get(text, text) if lang.startswith("ar") else text
		),
		escape_html=html.escape,
		id_builder=lambda key, recipient: f"{key}@{site.local.site}",
		gender_neutral=lambda: False,
	)
	with patch.object(notification_email, "frappe", site), patch.object(locale_chain, "frappe", site):
		delivery = dispatcher.deliver(
			recipient=site.user,
			event_key=f"cc-p427-{count}",
			notification=NOTIFICATION,
			args={"count": count, "code": "INV-2027-0042", "assigner_gender": "female"},
			event_type="task_assigned",
		)
	return delivery, sendmail


class TestCCP427ArabicEmail(unittest.TestCase):
	def test_cc_p427_a_arabic_user_gets_right_to_left_email(self):
		delivery, sendmail = _notify(_site("cc-p427-a.test", "alpha"))
		self.assertEqual(delivery.delivered_channels, ("email",))
		self.assertEqual(delivery.locale, "ar-EG")
		body = sendmail.call_args.kwargs["message"]
		self.assertTrue(body.startswith('<div dir="rtl" lang="ar-EG">'), body)
		# The code stays in its own direction. The dual plural and the select form are chosen.
		self.assertIn(f"أرسلت لك مهمتين. الرمز: {ISOLATED_CODE}.", body)
		self.assertEqual(sendmail.call_args.kwargs["subject"], f"مهمتان جديدتان: {ISOLATED_CODE}")
		self.assertEqual(sendmail.call_args.kwargs["email_headers"], {"Content-Language": "ar-EG"})

	def test_few_plural_form_of_arabic(self):
		_delivery, sendmail = _notify(_site("cc-p427-a-few.test", "beta"), count=3)
		self.assertIn("مهام. الرمز", sendmail.call_args.kwargs["message"])

	def test_live_site_sends_the_same_user_a_left_to_right_email(self):
		delivery, sendmail = _notify(_site("cc-p427-a-live.test", "production"))
		self.assertEqual(delivery.locale, "en-GB")
		body = sendmail.call_args.kwargs["message"]
		self.assertEqual(body, '<div dir="ltr" lang="en-GB">She gave you 2 tasks. Code: INV-2027-0042.</div>')


class TestCCP427ArabicPdf(unittest.TestCase):
	def _render(self, language: str, document: str):
		chrome = Mock(name="get_chrome_pdf", return_value=b"%PDF-chrome")
		wkhtmltopdf = Mock(name="get_pdf", return_value=b"%PDF-wk")
		pdf = ModuleType("frappe.utils.pdf")
		pdf.get_chrome_pdf, pdf.get_pdf = chrome, wkhtmltopdf
		pdf.get_host_url = Mock(return_value="https://cc-p427-b.test")
		page = ModuleType("frappe.utils.pdf_generator.page")
		page.read_external_resource = Mock()
		site = SimpleNamespace(
			_=lambda text: text,
			throw=Mock(side_effect=PermissionError),
			local=SimpleNamespace(lang=language),
			utils=SimpleNamespace(pdf=pdf),
		)
		modules = {
			"frappe": site,
			"frappe.utils": site.utils,
			"frappe.utils.pdf": pdf,
			"frappe.utils.pdf_generator": ModuleType("frappe.utils.pdf_generator"),
			"frappe.utils.pdf_generator.page": page,
		}
		with patch.dict(sys.modules, modules), patch.object(pdf_guard, "frappe", site):
			pdf_guard.install()
			pdf.get_chrome_pdf(None, document, {}, None, "chrome")
			pdf.get_pdf(document)
		return chrome.call_args.args[1], wkhtmltopdf.call_args.args[0]

	def test_cc_p427_b_arabic_pdf_keeps_letters_joined_and_in_order(self):
		document = (
			"<!doctype html><html><head><style>.print-format{letter-spacing:1px}</style></head>"
			f"<body><p>{ARABIC_TEXT}</p></body></html>"
		)
		for rendered in self._render("ar", document):
			self.assertIn('<html dir="rtl" lang="ar">', rendered)
			# The text stays in logical order. Chrome shapes and orders it from the root direction.
			self.assertIn(f"<p>{ARABIC_TEXT}</p>", rendered)
			joined = rendered.index(
				'<style data-cc-p427="joined-letters">*{letter-spacing:0 !important}</style>'
			)
			self.assertLess(rendered.index(".print-format{letter-spacing:1px}"), joined)
			self.assertLess(joined, rendered.index("</head>"))

	def test_latin_pdf_keeps_its_letter_spacing(self):
		document = "<html><head></head><body><p>Fatura</p></body></html>"
		for rendered in self._render("tr", document):
			self.assertIn('<html dir="ltr" lang="tr">', rendered)
			self.assertNotIn("joined-letters", rendered)


class TestCCP427LiveSite(unittest.TestCase):
	LANGUAGES = [
		{"language_code": "ar", "language_name": "العربية"},
		{"language_code": "en", "language_name": "English"},
		{"language_code": "tr", "language_name": "Türkçe"},
	]

	def _languages(self, site) -> list[str]:
		with (
			patch.object(locale_chain, "frappe", site),
			patch.object(bootstrap, "get_all_languages", lambda with_language_name=False: self.LANGUAGES),
		):
			return [row["code"] for row in bootstrap.enabled_languages()]

	def test_cc_p427_c_live_site_does_not_list_arabic(self):
		for environment in (None, "live", "Prod", "production"):
			with self.subTest(environment=environment):
				self.assertEqual(self._languages(_site("cc-p427-c.test", environment)), ["en", "tr"])

	def test_trial_site_lists_arabic(self):
		self.assertEqual(self._languages(_site("cc-p427-c-trial.test", "alpha")), ["ar", "en", "tr"])

	def test_error_messages_use_arabic_only_on_a_trial_site(self):
		for environment, language in (("alpha", "ar-EG"), (None, "en-GB")):
			with self.subTest(environment=environment):
				site = _site("cc-p427-error.test", environment)
				with (
					patch.object(request_language, "frappe", site),
					patch.object(locale_chain, "frappe", site),
				):
					request_language.keep_open_language()
				self.assertEqual(site.local.lang, language)

	def test_outside_a_site_arabic_stays_closed(self):
		with patch.object(locale_chain, "frappe", SimpleNamespace()):
			self.assertFalse(locale_chain.is_open_language("ar"))
			self.assertTrue(locale_chain.is_open_language("tr-TR"))


if __name__ == "__main__":
	unittest.main()
