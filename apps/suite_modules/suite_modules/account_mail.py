# SPDX-License-Identifier: AGPL-3.0
"""Account mails are always English and carry the product name. Every mail loses the infrastructure header.

Each mail picks its language in a different place, so each one is switched where its subject is built.
`REWORDED` turns the English of Frappe and Suite into the words of the product."""

import contextlib
import functools
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.translate import print_language
from frappe.utils.jinja import get_email_from_template

LANGUAGE = "en"
PRODUCT = "corecore"
LOGIN_LINK_JOB = "frappe.www.login._send_login_link"


@contextlib.contextmanager
def english():
	"""The first translation of a job resets the language to the one of its user. Skip that step meanwhile."""
	job = getattr(frappe.local, "job", None)
	before = job.get("lang_resolved") if job else None
	if job:
		job.lang_resolved = True
	try:
		with print_language(LANGUAGE):
			yield
	finally:
		if job:
			job.lang_resolved = before


@contextlib.contextmanager
def _next_plain_mail(template):
	"""Marks the sender. The subject alone could also belong to a mail that a person wrote."""
	frappe.flags.corecore_plain_mail = template
	try:
		yield
	finally:
		frappe.flags.pop("corecore_plain_mail", None)


class EnglishAccountMail(Document):
	"""Extends User. The subject is translated before the template runs, so the whole step is switched."""

	def password_reset_mail(self, link):
		with english():
			return super().password_reset_mail(link)

	def send_welcome_mail_to_user(self):
		with english():
			return super().send_welcome_mail_to_user()

	def send_login_mail(self, subject, template, add_args, **options):
		if template == "new_user":
			seconds = frappe.utils.cint(frappe.get_system_settings("reset_password_link_expiry_duration"))
			add_args = {**add_args, "expiry_minutes": seconds // 60}
		return super().send_login_mail(subject, template, add_args, **options)

	def set_new_password(self, new_password=None):
		with english(), _next_plain_mail("corecore_password_changed"):
			return super().set_new_password(new_password)


class EnglishInvitation(Document):
	"""Extends User Invitation. The mails name the product, not the app that owns the invitation."""

	def _get_email_title(self):
		return PRODUCT

	def send_invitation_mail(self):
		with english():
			return super().send_invitation_mail()

	@frappe.whitelist(methods=["POST"])
	def cancel_invite(self):
		self.check_permission("write")
		with english():
			return super().cancel_invite()

	@frappe.whitelist(methods=["POST"])
	def expire(self):
		self.check_permission("write")
		with english():
			return super().expire()


class EnglishAccountRequest(Document):
	"""Extends Mail Account Request, the sign-up of Suite."""

	def _send_otp_email(self):
		with english():
			return super()._send_otp_email()

	def _send_invite_email(self):
		frappe.flags.corecore_invite_expiry = self.expires_at
		try:
			with english():
				return super()._send_invite_email()
		finally:
			frappe.flags.pop("corecore_invite_expiry", None)


class EnglishExportNotice(Document):
	"""Extends the exports of Suite. Their texts are translated before the mail starts."""

	def _notify_user(self, success):
		with english():
			return super()._notify_user(success)


@frappe.whitelist(methods=["POST"])
def reset_otp_secret(user: str):
	"""Keep self-service; operators must be able to edit the requested account."""
	from frappe.twofactor import reset_otp_secret as original

	if user != frappe.session.user:
		frappe.only_for("System Manager")
		if not frappe.has_permission("User", "write", doc=user):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
	with english():
		return original(user)


def welcome_subject():
	return f"Welcome to {PRODUCT}"


def set_job_language(method=None, kwargs=None, **ignored):
	"""The login link job takes the language of the visitor as an argument."""
	if method == LOGIN_LINK_JOB and kwargs:
		kwargs["lang"] = LANGUAGE
		# The first translation of a job resets the language to the one of its user. Mark that step as done.
		frappe.local.job.lang_resolved = True


def _wrap(module, name, build):
	"""Replaces a function once per process. Its callers look it up in the module on every call.

	A new Frappe or Suite version may drop the function. The site must keep working then.
	"""
	original = getattr(module, name, None)
	if original is None:
		_report_once(f"Account mail function is missing: {name}")
		return
	if getattr(original, "corecore_mail", False):
		return
	wrapped = functools.wraps(original)(build(original))
	wrapped.corecore_mail = True
	# A queued job stores the function by its address. The address must lead back to this function.
	wrapped.__module__, wrapped.__qualname__ = module.__name__, name
	setattr(module, name, wrapped)


def _in_product_words(original):
	def wrapped(*args, **kwargs):
		with english():
			return _reword(original(*args, **kwargs))

	return wrapped


def _in_english(original):
	def wrapped(*args, **kwargs):
		with english():
			return original(*args, **kwargs)

	return wrapped


def install_mails(login_manager=None, **ignored):
	"""Frappe and Suite have no hook for these mails, so their senders are wrapped.

	Runs before each request and job. A sign-in runs before `before_request`, so `before_login` calls it too.
	"""
	try:
		_install_mails()
	except Exception:
		_report_once("Account mails kept their first design")


def _install_mails():
	from frappe import twofactor
	from frappe.core.doctype.user import user

	_wrap(frappe, "sendmail", _with_corecore_shell)
	_wrap(twofactor, "enqueue", _with_named_sendmail)
	_wrap(user, "notify_admin_access_to_system_manager", _in_english)
	for name in ("send_token_via_email", "get_email_body_for_qr_code"):
		_wrap(twofactor, name, _in_english)
	for name in ("get_email_subject_for_2fa", "get_email_subject_for_qr_code"):
		_wrap(twofactor, name, _in_product_words)
	try:
		from suite.suite_core.security import notifications
	except ImportError:
		_report_once("Security notices are not in English")
	else:
		for name in [n for n in vars(notifications) if n.startswith("notify_")]:
			_wrap(notifications, name, _in_english)
	hide_mailer_name()


def _with_named_sendmail(original):
	"""A worker loads a queued function before `before_job` runs, so it would get the unwrapped `sendmail`."""

	def enqueue(method=None, *args, **kwargs):
		if method is frappe.sendmail:
			method = "suite_modules.account_mail.send_queued_mail"
		return original(method, *args, **kwargs)

	return enqueue


def send_queued_mail(**kwargs):
	"""Only the reset of an authenticator app queues `sendmail` in `frappe.twofactor`."""
	with _next_plain_mail("corecore_authenticator_reset"):
		return frappe.sendmail(**kwargs)


SHELL = "templates/emails/auth_email.html"
# The templates of Suite carry another brand and load a picture from outside.
SUITE_TEMPLATES = {
	"security_notice": "corecore_security_notice",
	"reset_password": "corecore_suite_reset_password",
	"account_invitation": "corecore_account_invitation",
	"generic": "corecore_notice",
}


REWORDED_TEMPLATES = ("login_with_email_link", "administrator_logged_in")
REWORDED = (
	(r"Administrator Logged In", "New login to the Administrator account"),
	(r"Login To (.+)", r"Log in to \1"),
	(r"Login Verification Code from (.+)", r"Your \1 verification code"),
	(r"Security Alert: Your password has been changed\.", f"Your {PRODUCT} password was changed"),
	(r"OTP Secret Reset - .+", f"Your {PRODUCT} authenticator app was reset"),
	(r"One Time Password \(OTP\) Registration Code from (.+)", r"Set up your \1 authenticator app"),
	(r"(.+) invited you to join (.+) on Suite", rf"\1 invited you to join \2 on {PRODUCT}"),
	(r"(.+) invited you to join Suite", rf"\1 invited you to join {PRODUCT}"),
	(r"You are invited to join (.+) on Suite", rf"You're invited to join \1 on {PRODUCT}"),
	(r"You are invited to join Suite", f"You're invited to join {PRODUCT}"),
	(r"(The backup email address for your )Suite( account was changed\. .+)", rf"\1{PRODUCT}\2"),
	(
		r"If you did not make this change, tell your admin right away and change your password\.",
		"Tell your admin right away and change your password.",
	),
)


# The personal data mails of Frappe: subject, text, button, last line.
PERSONAL_DATA = {
	"download_data": (
		f"Your {PRODUCT} data is ready to download",
		f"You asked for a copy of the data in your {PRODUCT} account: {{user}}",
		"Download data",
		"If you didn't request this, contact your administrator.",
	),
	"delete_data_confirmation": (
		f"Confirm the deletion of your {PRODUCT} account",
		f"We received a request to delete your {PRODUCT} account {{email}}. This removes your data for good. "
		"The link expires in 7 days.",
		"Confirm deletion",
		"If you didn't request this, don't open the link. Your account stays as it is.",
	),
	"data_deletion_approval": (
		"An account deletion needs your approval",
		f"{{user}} asked to delete their {PRODUCT} account. Review the request before you approve it.",
		"Review request",
		None,
	),
	"account_deletion_notification": (
		f"Your {PRODUCT} account is closed",
		"We closed your account {email}, as you requested. We're now removing your personal data.",
		None,
		None,
	),
}
# Redirects in hooks.py lead back to the long addresses.
SHORT_LINKS = {
	"/api/method/frappe.utils.file_manager.download_file": "/download-data",
	"/api/method/frappe.website.doctype.personal_data_deletion_request"
	".personal_data_deletion_request.confirm_deletion": "/confirm-deletion",
}
EXPORT = re.compile(r"(Mail|Contacts|Calendar) Data Export (Completed|Failed)")


def _personal_data(kwargs, args):
	title, text, button, note = PERSONAL_DATA[kwargs["template"]]
	new = {"title": title, "description": text.format(**args), "button": button, "note": note}
	link = args.get("link") or args.get("url") or ""
	for long, short in SHORT_LINKS.items():
		link = link.replace(long, short)
	new["link"] = link
	rest = {name: option for name, option in kwargs.items() if name != "header"}
	return {**rest, "subject": title, "template": "corecore_notice", "args": new, "wrapper": SHELL}


def _export_notice(args, what, outcome):
	new = {**args, "title": f"Your {what} export is ready", "button": "Open export page"}
	new["description"] = "Open the export page to download your file."
	if outcome == "Failed":
		new["title"] = f"We couldn't export your {what}"
		new["description"] = "Open the export page to see what went wrong, then try again."
	return new


def _reword(mail_text):
	if not isinstance(mail_text, str):
		return mail_text
	for pattern, words in REWORDED:
		if found := re.fullmatch(pattern, mail_text):
			return found.expand(words)
	return mail_text


def _with_corecore_shell(original):
	def sendmail(*args, **kwargs):
		try:
			ours = _corecore_mail(kwargs)
			if ours is not kwargs and ours.get("template"):
				# Try the template before the mail is queued, so a broken one cannot stop or double it.
				with english():
					get_email_from_template(ours["template"], ours.get("args"))
		except Exception:
			frappe.log_error(title=_("Account mail kept its first design"))
			ours = kwargs
		with english() if ours.get("wrapper") == SHELL else contextlib.nullcontext():
			return original(*args, **ours)

	return sendmail


def _corecore_mail(kwargs):
	"""Returns the mail with the corecore template. Any other mail comes back unchanged."""
	template, args = kwargs.get("template"), kwargs.get("args") or {}
	if template in REWORDED_TEMPLATES:
		return {**kwargs, "subject": _reword(kwargs.get("subject"))}
	if template in PERSONAL_DATA:
		return _personal_data(kwargs, args)
	if template in SUITE_TEMPLATES:
		args = {name: _reword(item_text) for name, item_text in args.items()}
		new = {"template": SUITE_TEMPLATES[template], "wrapper": SHELL, "args": args}
		new["subject"] = _reword(kwargs.get("subject"))
		if template == "security_notice":
			new["subject"] = args["heading"]
		if template == "reset_password":
			seconds = frappe.utils.cint(frappe.get_system_settings("reset_password_link_expiry_duration"))
			new["subject"] = "Reset your corecore password"
			new["args"] = {**args, "expiry_minutes": seconds // 60}
		if template == "account_invitation" and (expiry := frappe.flags.get("corecore_invite_expiry")):
			new["args"] = {**args, "expires_on": f"{frappe.utils.getdate(expiry):%-d %B %Y}"}
		if template == "generic" and (export := EXPORT.fullmatch(str(args.get("title")))):
			new["args"] = _export_notice(args, export[1].lower(), export[2])
			new["subject"] = new["args"]["title"]
		if template == "generic" and (code := re.search(r"code is (\w+)\.$", str(args.get("title")))):
			new["subject"] = f"Your {PRODUCT} verification code"
			new["args"] = {**args, "title": "Your verification code", "code": code[1]}
		return {**kwargs, **new}
	plain = frappe.flags.get("corecore_plain_mail")
	if plain and not template:
		rest = {k: v for k, v in kwargs.items() if k not in ("content", "message")}
		subject = _reword(kwargs.get("subject"))
		return {**rest, "subject": subject, "template": plain, "args": {}, "wrapper": SHELL}
	return kwargs


def hide_mailer_name():
	"""Suite writes its own name into the mails and reactions of a person and has no setting for it."""
	try:
		from suite.mail.api import mail
		from suite.mail.doctype.mail_queue import mail_queue

		_wrap(mail_queue, "build_email_draft", _without_mailer_name)
		_wrap(mail, "reaction_bodies", _with_product_name)
	except ImportError, AttributeError:
		_report_once("Mailer name is not hidden")


def _with_product_name(original):
	def reaction_bodies(emoji, caption):
		return original(emoji, caption.replace("Frappe Mail", PRODUCT))

	return reaction_bodies


def _without_mailer_name(original):
	def build_email_draft(*args, **kwargs):
		draft = original(*args, **kwargs)
		try:
			for header in ("header:User-Agent", "header:X-Mailer"):
				if str(draft.get(header, "")).startswith("Frappe"):
					del draft[header]
		except Exception:
			_report_once("Mailer name is not hidden")
		return draft

	return build_email_draft


@functools.cache
def _report_once(title):
	frappe.log_error(title=title)


def clean_message(mail):
	"""Runs on every outgoing mail just before it becomes text. It never stops the mail."""
	try:
		_clean(mail)
	except Exception:
		frappe.log_error(title=_("Account mail check failed"))


def _clean(mail):
	del mail.msg_root["X-Frappe-Site"]
	for part in mail.msg_root.walk():
		if part.get_content_type() != "text/html":
			continue
		html = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
		if re.search(r'<img(?![^>]*\ssrc=)[^>]*alt="corecore"', html):
			frappe.log_error(title=_("Account mail without its logo"), message="corecore-logo.png not found")
