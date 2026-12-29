# SPDX-License-Identifier: AGPL-3.0
"""The rules that keep mails going, checked without a site."""

import contextlib
import importlib
import pickle
import sys
import types
import unittest
from unittest import mock


class Flags(dict):
	__setattr__ = dict.__setitem__


def fake_frappe(sent: list, logged: list):
	frappe = types.ModuleType("frappe")
	frappe.sendmail = lambda **mail: sent.append(mail)
	frappe.whitelist = lambda: lambda function: function
	frappe.log_error = lambda title=None, message=None: logged.append(title)
	frappe.utils = types.SimpleNamespace(cint=int)
	frappe.get_system_settings = lambda name: 900
	frappe._ = lambda text: text
	frappe.flags, frappe.local = Flags(), types.SimpleNamespace(job=None)
	document, translate = types.ModuleType("frappe.model.document"), types.ModuleType("frappe.translate")
	jinja = types.ModuleType("frappe.utils.jinja")
	jinja.get_email_from_template = lambda template, args: ("", "")
	document.Document = object
	translate.print_language = lambda language: contextlib.nullcontext()
	return {
		"frappe": frappe,
		"frappe.model": types.ModuleType("frappe.model"),
		"frappe.model.document": document,
		"frappe.translate": translate,
		"frappe.utils": types.ModuleType("frappe.utils"),
		"frappe.utils.jinja": jinja,
	}


class TestAccountMail(unittest.TestCase):
	def setUp(self):
		self.sent, self.logged = [], []
		modules = fake_frappe(self.sent, self.logged)
		patch = mock.patch.dict(sys.modules, modules)
		patch.start()
		self.addCleanup(patch.stop)
		sys.modules.pop("suite_modules.account_mail", None)
		self.frappe, self.mail = modules["frappe"], importlib.import_module("suite_modules.account_mail")
		self.addCleanup(sys.modules.pop, "suite_modules.account_mail", None)

	def test_a_wrapped_function_can_go_into_the_queue(self):
		self.mail._wrap(self.frappe, "sendmail", self.mail._with_corecore_shell)
		self.assertIs(pickle.loads(pickle.dumps(self.frappe.sendmail)), self.frappe.sendmail)

	def test_a_missing_function_does_not_stop_the_site(self):
		self.mail._wrap(self.frappe, "gone_in_the_next_version", self.mail._in_english)
		self.assertEqual(len(self.logged), 1)

	def test_a_function_is_wrapped_once(self):
		self.mail._wrap(self.frappe, "sendmail", self.mail._with_corecore_shell)
		first = self.frappe.sendmail
		self.mail._wrap(self.frappe, "sendmail", self.mail._with_corecore_shell)
		self.assertIs(self.frappe.sendmail, first)

	def test_a_broken_template_falls_back_to_the_first_design(self):
		self.mail.get_email_from_template = mock.Mock(side_effect=ValueError)
		self.mail._with_corecore_shell(self.frappe.sendmail)(template="generic", args={"title": "x"})
		self.assertEqual([mail["template"] for mail in self.sent], ["generic"])

	def test_another_mail_stays_the_same(self):
		for subject in ("Invoice", "Security Alert: Your password has been changed.", "Login To the bank"):
			with self.subTest(subject=subject):
				mail = {"subject": subject, "message": "Written by a person"}
				self.assertIs(self.mail._corecore_mail(mail), mail)

	def test_the_password_alert_is_known_by_its_sender(self):
		alert = {"subject": "Security Alert: Your password has been changed.", "content": "x"}
		with self.mail._next_plain_mail("corecore_password_changed"):
			new = self.mail._corecore_mail(alert)
		self.assertEqual(new["subject"], "Your corecore password was changed")
		self.assertEqual(new["template"], "corecore_password_changed")
		self.assertNotIn("content", new)

	def test_the_words_of_the_product_replace_the_other_brand(self):
		for before, after in (
			("Login To corecore", "Log in to corecore"),
			("OTP Secret Reset - Frappe Framework", "Your corecore authenticator app was reset"),
			("Ayşe invited you to join Acme on Suite", "Ayşe invited you to join Acme on corecore"),
		):
			with self.subTest(before=before):
				self.assertEqual(self.mail._reword(before), after)

	def test_a_personal_data_mail_does_not_name_the_site(self):
		args = {"user": "ayse@example.test", "user_name": "Ayşe", "link": "/x", "host_name": "site.internal"}
		new = self.mail._corecore_mail({"template": "download_data", "args": args, "header": ["x", "green"]})
		self.assertNotIn("site.internal", str(new))
		self.assertNotIn("header", new)
		self.assertIn("ayse@example.test", new["args"]["description"])

	def test_a_failed_export_says_what_to_do_next(self):
		args = {"title": "Contacts Data Export Failed", "link": "/x"}
		new = self.mail._corecore_mail({"template": "generic", "args": args})
		self.assertEqual(new["subject"], "We couldn't export your contacts")
		self.assertIn("try again", new["args"]["description"])

	def test_an_invitation_names_the_product(self):
		mail = {"template": "account_invitation", "subject": "You are invited to join Suite", "args": {}}
		self.assertEqual(self.mail._corecore_mail(mail)["subject"], "You're invited to join corecore")

	def test_the_sign_up_code_is_shown_apart(self):
		args = {"title": "Your verification code is 482913."}
		new = self.mail._corecore_mail({"template": "generic", "args": args})["args"]
		self.assertEqual((new["title"], new["code"]), ("Your verification code", "482913"))


if __name__ == "__main__":
	unittest.main()
