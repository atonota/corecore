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

	def whitelist(*, methods=None, allow_guest=False):
		def register(function):
			function.allowed_methods = methods
			function.allow_guest = allow_guest
			return function

		return register

	frappe.whitelist = whitelist
	frappe.session = types.SimpleNamespace(user="self@example.test")
	frappe.PermissionError = PermissionError
	frappe.throw = mock.Mock(side_effect=PermissionError)
	frappe.only_for = mock.Mock()
	frappe.has_permission = mock.Mock(return_value=True)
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

	def test_account_changes_only_accept_post(self):
		invitation = self.mail.EnglishInvitation
		for method in (invitation.cancel_invite, invitation.expire, self.mail.reset_otp_secret):
			with self.subTest(method=method.__name__):
				self.assertEqual(method.allowed_methods, ["POST"])

	def test_EnglishInvitation_cancel_invite_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.assertFalse(self.mail.EnglishInvitation.cancel_invite.allow_guest)
		self._assert_invitation_requires_write("cancel_invite")

	def test_EnglishInvitation_expire_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.assertFalse(self.mail.EnglishInvitation.expire.allow_guest)
		self._assert_invitation_requires_write("expire")

	def test_reset_otp_secret_guest_denied(self):
		self.assertFalse(self.mail.reset_otp_secret.allow_guest)
		self.frappe.session.user = "Guest"
		self.frappe.only_for.side_effect = PermissionError
		original = mock.Mock()
		with mock.patch.dict(
			sys.modules, {"frappe.twofactor": types.SimpleNamespace(reset_otp_secret=original)}
		):
			with self.assertRaises(PermissionError):
				self.mail.reset_otp_secret("other@example.test")
		original.assert_not_called()

	def test_EnglishInvitation_cancel_invite_foreign_data_denied(self):
		self._assert_invitation_requires_write("cancel_invite")

	def test_EnglishInvitation_expire_foreign_data_denied(self):
		self._assert_invitation_requires_write("expire")

	def _assert_invitation_requires_write(self, method):
		original = mock.Mock(return_value="updated")
		invitation_base = type("InvitationBase", (), {method: original})
		document = type("Invitation", (self.mail.EnglishInvitation, invitation_base), {})()
		document.check_permission = mock.Mock(side_effect=PermissionError)
		with self.assertRaises(PermissionError):
			getattr(document, method)()
		document.check_permission.assert_called_once_with("write")
		original.assert_not_called()
		if self.frappe.session.user == "Guest":
			return
		document.check_permission.side_effect = None
		self.assertEqual(getattr(document, method)(), "updated")
		original.assert_called_once()

	def test_own_reset_does_not_need_manager_access(self):
		original = mock.Mock()
		with mock.patch.dict(
			sys.modules, {"frappe.twofactor": types.SimpleNamespace(reset_otp_secret=original)}
		):
			self.mail.reset_otp_secret(self.frappe.session.user)
		self.frappe.only_for.assert_not_called()
		original.assert_called_once_with(self.frappe.session.user)

	def test_reset_otp_secret_foreign_data_denied(self):
		target = "other@example.test"
		original = mock.Mock()
		with mock.patch.dict(
			sys.modules, {"frappe.twofactor": types.SimpleNamespace(reset_otp_secret=original)}
		):
			self.frappe.only_for.side_effect = PermissionError
			with self.assertRaises(PermissionError):
				self.mail.reset_otp_secret(target)
			self.frappe.only_for.assert_called_once_with("System Manager")
			original.assert_not_called()
			self.frappe.only_for.side_effect = None
			self.frappe.has_permission.return_value = False
			with self.assertRaises(PermissionError):
				self.mail.reset_otp_secret(target)
			self.frappe.has_permission.assert_called_once_with("User", "write", doc=target)
			original.assert_not_called()
			self.frappe.has_permission.return_value = True
			self.mail.reset_otp_secret(target)
			original.assert_called_once_with(target)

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
