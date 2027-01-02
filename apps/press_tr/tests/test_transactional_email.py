"""G-17's seven mail kinds must preserve their facts and use the Turkish brand set."""
# ruff: noqa: RUF001  # Expected Turkish text contains the dotless i on purpose.

import importlib
import re
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from jinja2 import DebugUndefined, FileSystemLoader
from jinja2.sandbox import SandboxedEnvironment

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402
sys.path.insert(0, str(APP_ROOT))

from press_tr.outbound_email.messages import KINDS, prepare, subject_for

TEMPLATES = APP_ROOT / "press_tr/templates/emails"
METHODS = "press_tr.outbound_email.template_methods"
# The old product name is built from parts, so this file does not carry it either.
OLD_NAME = "".join(("ato", "nota"))


class TransactionalEmailTest(unittest.TestCase):
	def setUp(self):
		rows = translation_catalog.read_rows(APP_ROOT / "press_tr/locale/tr.po")
		self.translations = {(row[0], row[2]): row[1] for row in rows}
		frappe = types.ModuleType("frappe")
		frappe._ = self.translate
		self.enterContext(patch.dict(sys.modules, {"frappe": frappe}))
		sys.modules.pop(METHODS, None)
		self.addCleanup(sys.modules.pop, METHODS, None)
		self.methods = importlib.import_module(METHODS)
		# Frappe renders e-mail templates in a sandbox, with DebugUndefined and the `jinja` hook methods.
		self.env = SandboxedEnvironment(
			loader=FileSystemLoader(APP_ROOT / "press_tr"), undefined=DebugUndefined
		)
		self.env.globals["_"] = self.translate
		self.env.globals["ptr_email_args"] = self.methods.ptr_email_args

	def translate(self, message, **kwargs):
		return self.translations[(message, "press_tr.email")]

	def render(self, template, args):
		"""Render the way Press sends: `frappe.sendmail(template=..., args=...)` with no call before it."""
		return self.env.get_template("templates/emails/" + template + ".html").render(args)

	def test_each_required_event_selects_its_own_turkish_template(self):
		cases = [
			(
				"ptr_invoice",
				{
					"invoice_name": "INV-TEST",
					"amount": "125,00 TRY",
					"billing_link": "https://panel.example.test/billing",
				},
				"Faturanız hazır",
				"INV-TEST",
			),
			(
				"payment_failed",
				{
					"amount": "125,00 TRY",
					"last_4": "1234",
					"account_update_link": "https://panel.example.test/billing",
					"payment_link": "https://panel.example.test/pay",
					"sites": ["site.example.test"],
				},
				"Ödemeniz alınamadı",
				"125,00 TRY",
			),
			(
				"payment_failed_partner",
				{
					"amount": "125,00 TRY",
					"account_update_link": "https://panel.example.test/billing",
					"payment_link": "https://panel.example.test/pay",
				},
				"Ödemeniz alınamadı",
				"125,00 TRY",
			),
			(
				"suspended_sites",
				{"sites": ["site.example.test"]},
				"Siteleriniz durduruldu",
				"site.example.test",
			),
			(
				"notify_before_site_archival",
				{"site_name": "site.example.test", "site_archive_notification_days": 7},
				"Siteniz arşivlenecek",
				"7",
			),
			(
				"product_trial_email",
				{"message": "Deneme süreniz bitti.", "title": "Example"},
				"Deneme süreniz bitti",
				"Deneme süreniz bitti",
			),
			(
				"payment_method_invalid",
				{"amount": "125,00 TRY", "billing_link": "https://panel.example.test/billing"},
				"Kart bilginizi güncelleyin",
				"125,00 TRY",
			),
			(
				"invite_team_member",
				{"invited_by": "Example Team", "link": "https://panel.example.test/invite"},
				"Takıma davet edildiniz",
				"Example Team",
			),
			(
				"ptr_disk_quota_exceeded",
				{"site_name": "site.example.test", "used": "5,9 GB", "limit": "5,0 GB"},
				"Siteniz disk kotasını aştı",
				"5,9 GB",
			),
		]
		selected = set()
		for name, args, expected_subject, fact in cases:
			with self.subTest(event=name):
				body = self.render(name, args)
				self.assertEqual(subject_for(name, self.translate), expected_subject)
				self.assertIn(expected_subject, body)
				self.assertIn("corecore", body)
				self.assertNotIn(OLD_NAME, body.lower())
				self.assertIn(fact, body)
				self.assertNotIn("Frappe Cloud", body)
				selected.add(name)
		self.assertEqual(selected, set(KINDS))

	def test_new_customer_text_does_not_carry_the_old_product_name(self):
		for path in sorted(TEMPLATES.glob("*.html")):
			with self.subTest(template=path.name):
				self.assertNotIn(OLD_NAME, path.read_text().lower())
		for (message, context), text in self.translations.items():
			if context == "press_tr.email":
				with self.subTest(message=message):
					self.assertNotIn(OLD_NAME, (message + text).lower())

	def test_press_subjects_are_replaced_with_the_turkish_subject_of_their_kind(self):
		from press_tr.outbound_email.messages import localized_subject

		# Subjects written in Press v0.154.1 code (O-69). Press passes them as plain strings, not through _().
		cases = [
			("Your sites have been suspended on Frappe Cloud", "Siteleriniz durduruldu"),
			("Alert: Your site site.example.test will be archived in 7 days", "Siteniz arşivlenecek"),
			("Invoice Payment Failed for Frappe Cloud Subscription", "Ödemeniz alınamadı"),
			("Card on Frappe Cloud could not be charged", "Kart bilginizi güncelleyin"),
			("You are invited by Example Team to join Frappe Cloud", "Takıma davet edildiniz"),
			("Your Example site is expired", "Deneme süreniz bitti"),
		]
		for original, expected in cases:
			with self.subTest(subject=original):
				self.assertEqual(localized_subject(original, translate=self.translate), expected)

	def test_other_subjects_are_left_unchanged(self):
		from press_tr.outbound_email.messages import localized_subject

		for subject in ("Your login code", "Alert: Your site will be archived soon", "", None):
			with self.subTest(subject=subject):
				self.assertIsNone(localized_subject(subject, translate=self.translate))

	def test_unknown_template_is_not_misclassified(self):
		self.assertIsNone(prepare("custom_tenant_notice", {}, translate=self.translate))

	def test_untrusted_names_are_escaped_without_losing_data(self):
		body = self.render(
			"invite_team_member",
			{"invited_by": "<img src=x onerror=alert(1)>", "link": "https://panel.example.test/invite"},
		)
		self.assertIn("&lt;img", body)
		self.assertNotIn("<img", body)

	def test_missing_required_data_fails_instead_of_sending_empty_email(self):
		for template in (
			"ptr_invoice",
			"payment_failed",
			"notify_before_site_archival",
			"invite_team_member",
		):
			with self.subTest(template=template), self.assertRaises(ValueError):
				prepare(template, {}, translate=self.translate)
			with self.subTest(sent_template=template), self.assertRaises(ValueError):
				self.render(template, {})

	def test_unsafe_action_url_stops_the_real_send(self):
		"""Press renders the template directly. The link check must run there too, not only in `prepare`."""
		for url in (
			"javascript:alert(1)",
			"http://panel.example.test/invite",
			"https://user:password@example.test",
			"//example.test",
		):
			with self.subTest(url=url), self.assertRaises(ValueError):
				prepare("invite_team_member", {"invited_by": "Team", "link": url}, translate=self.translate)
			with self.subTest(sent_url=url), self.assertRaises(ValueError):
				self.render("invite_team_member", {"invited_by": "Team", "link": url})
		with self.assertRaises(ValueError):
			self.render(
				"payment_failed",
				{
					"amount": "125,00 TRY",
					"account_update_link": "https://panel.example.test/billing",
					"payment_link": "http://pay.example.test/invoice",
				},
			)

	def test_real_send_goes_through_prepare_and_check_link(self):
		from press_tr.outbound_email import messages

		args = {"invited_by": "Example Team", "link": "https://panel.example.test/invite"}
		with (
			patch.object(messages, "prepare", wraps=messages.prepare) as prepare_call,
			patch.object(messages, "check_link", wraps=messages.check_link) as link_call,
		):
			self.render("invite_team_member", args)
		self.assertEqual(prepare_call.call_args.args[:2], ("invite_team_member", args))
		link_call.assert_called_once_with("https://panel.example.test/invite")

	def test_every_template_checks_its_data_and_writes_only_checked_links(self):
		for name, (_subject, _required, links) in KINDS.items():
			source = (TEMPLATES / f"{name}.html").read_text()
			with self.subTest(template=name):
				if name == "payment_failed_partner":
					self.assertIn('{% extends "templates/emails/payment_failed.html" %}', source)
					self.assertIn('{% set payment_template = "payment_failed_partner" %}', source)
					source = (TEMPLATES / "payment_failed.html").read_text()
				if name in {"payment_failed", "payment_failed_partner"}:
					self.assertIn('ptr_email_args(payment_template|default("payment_failed"))', source)
				else:
					self.assertIn(f'{{% set checked = ptr_email_args("{name}") %}}', source)
				self.assertEqual(
					sorted(re.findall(r'href="\{\{ ([^|} ]+)', source)),
					sorted("checked." + link for link in links),
				)

	def test_frappe_loads_the_template_method_from_the_jinja_hook(self):
		hooks = runpy.run_path(str(APP_ROOT / "press_tr/hooks.py"))
		self.assertEqual(hooks["jinja"], {"methods": [METHODS]})
		# Frappe exports every plain function that the hook module defines itself.
		exported = [
			name
			for name, member in vars(self.methods).items()
			if isinstance(member, types.FunctionType) and member.__module__ == METHODS
		]
		self.assertEqual(exported, ["ptr_email_args"])

	def test_retry_and_operational_settings_have_no_secret_or_real_domain(self):
		from press_tr.outbound_email.configuration import release_group_defaults

		defaults = release_group_defaults()
		self.assertEqual(defaults["mail_port"], 587)
		self.assertEqual(defaults["use_tls"], 1)
		self.assertEqual(defaults["email_retry_limit"], 3)
		self.assertEqual(defaults["always_use_account_email_id_as_sender"], 1)
		self.assertFalse({"mail_server", "mail_password", "auto_email_id", "mail_login"} & defaults.keys())


if __name__ == "__main__":
	unittest.main()
