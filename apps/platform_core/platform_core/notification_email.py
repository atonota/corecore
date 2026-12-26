# ruff: noqa: RUF001, RUF002
# Turkish month names and texts use the dotless letter on purpose.
"""Notification email in the recipient's language (AJA-1783, parent AJA-1733).

The rule is in contracts/locale-and-notifications.md, section 3 (AJA-1776):

1. The recipient's own language (`User.language`).
2. The tenant language (`System Settings.language`) when the recipient has none.
3. en-GB when both are empty (Decision 44).

A value counts only when its language is open. For example `de` is skipped.
The sender's language never chooses the email language.

One event sends one email. The caller names the event with `event_key`. The event key and the
recipient give a fixed Message-Id. When the Email Queue already holds that Message-Id, nothing is sent.

CC-P278: the recipient's domain is converted to Punycode with IDNA2008 before it is queued. A local
part with a letter outside ASCII needs SMTPUTF8 (RFC 6531). Frappe's Email Queue never asks the
server for SMTPUTF8, so such an address goes through `SmtpUtf8Mailer`. That mailer uses the outgoing
Email Account of the site. When the server does not offer SMTPUTF8, sending stops with
`SmtpUtf8Unsupported` and nothing is sent.
"""

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from email.policy import SMTPUTF8 as SMTPUTF8_POLICY

import frappe

from platform_core.sdk import idn
from platform_core.text_direction import with_root_direction

# Copy of contracts/locales.json. The app is installed without that folder.
# contracts/tests/test_notification_locale_copy.py fails when the copy differs.
OPEN_LANGUAGES = ("en", "tr")
DEFAULT_LOCALE = "en-GB"
LOCALE_ORDER = ("recipient", "tenant", "default")

MONTHS = {
	"en": (
		"January", "February", "March", "April", "May", "June",
		"July", "August", "September", "October", "November", "December",
	),
	"tr": (
		"Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
		"Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
	),
}  # fmt: skip
# Regions that write the month before the day. Every other region writes the day first.
MONTH_FIRST_REGIONS = frozenset({"US"})
TRANSLATION_CONTEXT = "platform_core.notification"

# English source texts. The Turkish texts are in translations/tr.csv.
TASK_ASSIGNED = {
	"subject": "New task: {title}",
	"message": "You have a new task: {title}. Due date: {due_date}.",
}

IN_APP_CHANNEL = "in_app"
EMAIL_CHANNEL = "email"
CHANNELS = (IN_APP_CHANNEL, EMAIL_CHANNEL)

SHORT_QUEUE = "short"
DEFAULT_QUEUE = "default"
LONG_QUEUE = "long"
VALID_QUEUES = frozenset({SHORT_QUEUE, DEFAULT_QUEUE, LONG_QUEUE})

EVENT_QUEUES = {
	"alert": SHORT_QUEUE,
	"approval": SHORT_QUEUE,
	"assignment": SHORT_QUEUE,
	"mention": SHORT_QUEUE,
	"security": SHORT_QUEUE,
	"share": SHORT_QUEUE,
	"comment": DEFAULT_QUEUE,
	"default": DEFAULT_QUEUE,
	"event_reminder": DEFAULT_QUEUE,
	"reminder": DEFAULT_QUEUE,
	"status_change": DEFAULT_QUEUE,
	"task_assigned": DEFAULT_QUEUE,
	"thread": DEFAULT_QUEUE,
	"bulk": LONG_QUEUE,
	"digest": LONG_QUEUE,
	"report": LONG_QUEUE,
	"summary": LONG_QUEUE,
}

EMAIL_FEATURE_FIELDS = {
	"assignment": "enable_email_assignment",
	"task_assigned": "enable_email_assignment",
	"mention": "enable_email_mention",
	"share": "enable_email_share",
	"event_reminder": "enable_email_event_reminders",
	"reminder": "enable_email_event_reminders",
	"thread": "enable_email_threads_on_assigned_document",
}


def normalize_locale(raw_locale) -> str | None:
	"""Return the locale in the form tr or en-GB when its language is open, else None."""
	if not isinstance(raw_locale, str) or not raw_locale.strip():
		return None
	language, _separator, region = raw_locale.strip().replace("_", "-").partition("-")
	language = language.lower()
	if language not in OPEN_LANGUAGES:
		return None
	return f"{language}-{region.upper()}" if region else language


def choose_locale(recipient_language, tenant_language) -> str:
	"""Recipient language, then tenant language, then en-GB. Closed and empty values are skipped."""
	return normalize_locale(recipient_language) or normalize_locale(tenant_language) or DEFAULT_LOCALE


def format_date(day: date, locale: str) -> str:
	"""Write a calendar day the way the locale's language writes it. Example: 27 Kasım 2026."""
	language, _separator, region = locale.partition("-")
	month = MONTHS.get(language, MONTHS["en"])[day.month - 1]
	if region.upper() in MONTH_FIRST_REGIONS:
		return f"{month} {day.day}, {day.year}"
	return f"{day.day} {month} {day.year}"


def recipient_locale(recipient: str) -> str:
	"""The email language of a user, chosen by the contract order."""
	return choose_locale(
		frappe.db.get_value("User", recipient, "language"),
		frappe.db.get_single_value("System Settings", "language"),
	)


def message_id(event_key: str, recipient: str) -> str:
	"""Fixed Message-Id of one event for one recipient, without angle brackets.

	frappe.sendmail adds the brackets to the header. The Email Queue keeps the value without them.
	"""
	digest = hashlib.sha256(f"{event_key}\n{recipient}".encode()).hexdigest()[:32]
	return f"notification-{digest}@{frappe.local.site}"


def normalize_event_type(raw_event_type) -> str:
	"""Return a lowercase underscore event key, or an empty string when unset."""
	if not isinstance(raw_event_type, str) or not raw_event_type.strip():
		return ""
	return raw_event_type.strip().lower().replace("-", "_").replace(" ", "_")


def _is_flag_open(raw_flag) -> bool:
	"""Treat unset Notification Settings flags as enabled, matching Frappe defaults."""
	if raw_flag is None:
		return True
	if isinstance(raw_flag, str):
		lowered = raw_flag.strip().lower()
		if lowered in {"0", "false", "no", "off"}:
			return False
		if lowered in {"1", "true", "yes", "on"}:
			return True
	return bool(raw_flag)


def _require_event_key(event_key: str) -> str:
	if not isinstance(event_key, str) or not event_key.strip():
		frappe.throw(frappe._("An event key is required.", context=TRANSLATION_CONTEXT))
	return event_key.strip()


@dataclass(frozen=True, slots=True)
class NotificationDelivery:
	"""Outcome of evaluating and delivering one notification event for one recipient."""

	recipient: str
	event_key: str
	event_type: str
	queue: str
	allowed_channels: tuple[str, ...]
	delivered_channels: tuple[str, ...]
	locale: str


class ChannelPreferences:
	"""Read the channels a recipient enabled in Notification Settings."""

	def __init__(self, db):
		self._db = db

	def allowed_channels(self, recipient: str, event_type: str | None = None) -> tuple[str, ...]:
		if not isinstance(recipient, str) or not recipient.strip() or recipient == "Guest":
			return ()
		user = recipient.strip()
		user_enabled = self._db.get_value("User", user, "enabled")
		if user_enabled is not None and not _is_flag_open(user_enabled):
			return ()
		permitted: list[str] = []
		if _is_flag_open(self._db.get_value("Notification Settings", user, "enabled")):
			permitted.append(IN_APP_CHANNEL)
		if self._allows_email(user, event_type):
			permitted.append(EMAIL_CHANNEL)
		return tuple(permitted)

	def allows(self, recipient: str, channel: str, event_type: str | None = None) -> bool:
		return channel in self.allowed_channels(recipient, event_type)

	def _allows_email(self, user: str, event_type: str | None) -> bool:
		if not _is_flag_open(self._db.get_value("Notification Settings", user, "enable_email_notifications")):
			return False
		feature_field = EMAIL_FEATURE_FIELDS.get(normalize_event_type(event_type))
		if feature_field is not None and not _is_flag_open(
			self._db.get_value("Notification Settings", user, feature_field)
		):
			return False
		return True


class EventQueueSelector:
	"""Choose the Frappe worker queue suited to a notification event type."""

	def __init__(
		self,
		event_queues: Mapping[str, str] | None = None,
		default_queue: str = DEFAULT_QUEUE,
	):
		if default_queue not in VALID_QUEUES:
			raise ValueError(f"Unsupported queue: {default_queue}")
		configured = dict(EVENT_QUEUES if event_queues is None else event_queues)
		normalized_map: dict[str, str] = {}
		for raw_kind, queue_name in configured.items():
			if queue_name not in VALID_QUEUES:
				raise ValueError(f"Unsupported queue: {queue_name}")
			event_kind = normalize_event_type(raw_kind)
			if event_kind:
				normalized_map[event_kind] = queue_name
		self._event_queues = normalized_map
		self._default_queue = default_queue

	def select(self, event_type: str | None = None) -> str:
		event_kind = normalize_event_type(event_type)
		return self._event_queues.get(event_kind, self._default_queue)


class NotificationAccessPolicy:
	"""Verify site company membership and target record read permission on the server."""

	def __init__(self, db, site_config: Mapping[str, object], has_permission):
		self._db = db
		self._site_config = site_config
		self._has_permission = has_permission

	def allows(self, recipient: str, record: tuple[str, str] | None = None) -> bool:
		if not isinstance(recipient, str) or not recipient.strip() or recipient == "Guest":
			return False
		user = recipient.strip()
		organization = self._site_organization()
		# Company sites require a record. Keep unscoped mail for sites without a company (CC-190).
		if record is None:
			return not organization
		if not organization:
			return False
		if user != "Administrator":
			if not self._db.exists(
				"PLT Organization Membership",
				{"user": user, "organization": organization, "status": "active"},
			):
				return False
		doctype, docname = record
		if (
			not isinstance(doctype, str)
			or not doctype.strip()
			or not isinstance(docname, str)
			or not docname.strip()
		):
			return False
		try:
			return bool(self._has_permission(doctype.strip(), "read", doc=docname.strip(), user=user))
		except frappe.DoesNotExistError:
			if hasattr(frappe, "clear_last_message"):
				frappe.clear_last_message()
			return False

	def _site_organization(self) -> str:
		configured = self._site_config.get("keycloak_organization_id")
		return configured.strip() if isinstance(configured, str) else ""


class FrappeInAppChannel:
	"""Deliver an in-app notification row to Frappe's Notification Log."""

	def __init__(self, db, create_logs=None):
		self._db = db
		self._create_logs = create_logs

	def deliver(
		self,
		*,
		recipient: str,
		delivery_id: str,
		subject: str,
		message: str,
		locale: str,
		record: tuple[str, str] | None = None,
	) -> bool:
		if self._db.exists("Notification Log", {"for_user": recipient, "email_header": delivery_id}):
			return False
		create_logs = self._create_logs
		if create_logs is None:
			from frappe.desk.doctype.notification_log.notification_log import make_notification_logs

			create_logs = make_notification_logs
		entry: dict[str, object] = {
			"type": "Alert",
			"title": subject,
			"subject": subject,
			"description": message,
			"email_content": message,
			"email_header": delivery_id,
			"dedupe_on": ["email_header"],
		}
		if record is not None:
			entry["document_type"] = record[0].strip()
			entry["document_name"] = record[1].strip()
		payload = frappe._dict(entry) if hasattr(frappe, "_dict") else entry
		create_logs(payload, [recipient])
		return True


class SmtpUtf8Unsupported(frappe.ValidationError):
	"""The recipient needs SMTPUTF8 and the outgoing mail server does not offer it."""


# One SMTPUTF8 delivery is sent once. The key lives as long as a notification can be retried.
SMTPUTF8_SENT_KEY = "platform_core:smtputf8_sent:"
SMTPUTF8_SENT_TTL = 7 * 24 * 60 * 60


class SmtpUtf8Mailer:
	"""Sends one e-mail with the SMTPUTF8 option over the session of a Frappe SMTP server.

	`server` has the `session` of `frappe.email.smtp.SMTPServer`: an smtplib session after EHLO.
	`sent` keeps the delivery ids already sent, like `frappe.cache`.
	"""

	def __init__(self, *, server, sender: str, sent, from_header: str | None = None):
		self._server = server
		self._sender = sender
		self._from_header = from_header or sender
		self._sent = sent

	@classmethod
	def for_outgoing_account(cls) -> "SmtpUtf8Mailer":
		from frappe.email.doctype.email_account.email_account import EmailAccount

		account = EmailAccount.find_outgoing(_raise_error=True)
		return cls(
			server=account.get_smtp_server(),
			sender=account.email_id,
			from_header=account.default_sender,
			sent=frappe.cache,
		)

	def deliver(
		self, *, recipient: idn.EmailAddress, delivery_id: str, subject: str, html: str, locale: str
	) -> bool:
		key = SMTPUTF8_SENT_KEY + delivery_id
		if self._sent.get_value(key):
			return False
		session = self._server.session
		try:
			options = idn.smtp_mail_options([recipient, idn.parse_email(self._sender)], session)
		except idn.SmtpUtf8NotSupportedError:
			frappe.throw(
				frappe._(
					"The mail server does not support SMTPUTF8. The e-mail to {0} was not sent.",
					context=TRANSLATION_CONTEXT,
				).format(recipient.display),
				SmtpUtf8Unsupported,
			)
		message = EmailMessage(policy=SMTPUTF8_POLICY)
		message["From"] = self._from_header
		message["To"] = recipient.address
		message["Subject"] = subject
		message["Message-ID"] = f"<{delivery_id}>"
		message["Content-Language"] = locale
		message.set_content(html, subtype="html")
		session.sendmail(self._sender, [recipient.address], message.as_bytes(), mail_options=options)
		self._sent.set_value(key, 1, expires_in_sec=SMTPUTF8_SENT_TTL)
		return True


class FrappeEmailChannel:
	"""Queue a localized notification email in Frappe's Email Queue."""

	def __init__(self, db, sendmail, utf8_mailer: SmtpUtf8Mailer | None = None):
		self._db = db
		self._sendmail = sendmail
		self._utf8_mailer = utf8_mailer

	def deliver(
		self,
		*,
		recipient: str,
		delivery_id: str,
		subject: str,
		message: str,
		locale: str,
		record: tuple[str, str] | None = None,
	) -> bool:
		if self._db.exists("Email Queue", {"message_id": delivery_id}):
			return False
		# CC-P278-A: a recipient domain goes to the mail server in Punycode.
		address = _email_address(recipient)
		body = with_root_direction(message, locale)
		if address is not None and address.smtputf8:
			mailer = self._utf8_mailer or SmtpUtf8Mailer.for_outgoing_account()
			return mailer.deliver(
				recipient=address, delivery_id=delivery_id, subject=subject, html=body, locale=locale
			)
		self._sendmail(
			recipients=[address.address if address is not None else recipient],
			subject=subject,
			# CC-P275: the root of the body carries the direction of the email language.
			message=body,
			message_id=delivery_id,
			email_headers={"Content-Language": locale},
		)
		return True


def _email_address(recipient: str) -> idn.EmailAddress | None:
	"""The parsed address, or None for a value that is not an address. Frappe then checks it."""
	try:
		return idn.parse_email(recipient)
	except idn.InvalidEmailError:
		return None


class FrappeJobQueue:
	"""Submit notification delivery jobs to the Frappe worker queue chosen for the event."""

	def __init__(self, enqueue):
		self._enqueue = enqueue

	def submit(self, method, *, queue: str, job_id: str, enqueue_after_commit: bool = True, **kwargs):
		return self._enqueue(
			method,
			queue=queue,
			job_id=job_id,
			deduplicate=True,
			enqueue_after_commit=enqueue_after_commit,
			**kwargs,
		)


class NotificationDispatcher:
	"""Deliver or enqueue localized notifications according to recipient channel preferences."""

	def __init__(
		self,
		*,
		preferences: ChannelPreferences,
		queue_selector: EventQueueSelector,
		in_app_channel,
		email_channel,
		access_policy: NotificationAccessPolicy | None = None,
		job_queue: FrappeJobQueue | None = None,
		locale_resolver=None,
		translate=None,
		escape_html=None,
		id_builder=None,
	):
		self._preferences = preferences
		self._queue_selector = queue_selector
		self._in_app_channel = in_app_channel
		self._email_channel = email_channel
		self._access_policy = access_policy
		self._job_queue = job_queue
		self._locale_resolver = locale_resolver or recipient_locale
		self._translate = translate or frappe._
		self._escape_html = escape_html or frappe.utils.escape_html
		self._id_builder = id_builder or message_id

	def deliver(
		self,
		*,
		recipient: str,
		event_key: str,
		notification: Mapping[str, str],
		args: Mapping[str, object],
		event_type: str | None = None,
		record: tuple[str, str] | None = None,
		channels: Iterable[str] | None = None,
	) -> NotificationDelivery:
		clean_key = _require_event_key(event_key)
		event_kind = normalize_event_type(event_type) or DEFAULT_QUEUE
		selected_queue = self._queue_selector.select(event_kind)
		if self._access_policy is not None and not self._access_policy.allows(recipient, record):
			return NotificationDelivery(
				recipient=recipient,
				event_key=clean_key,
				event_type=event_kind,
				queue=selected_queue,
				allowed_channels=(),
				delivered_channels=(),
				locale=DEFAULT_LOCALE,
			)
		permitted = self._preferences.allowed_channels(recipient, event_kind)
		target_channels = self._filter_channels(permitted, channels)
		if not target_channels:
			return NotificationDelivery(
				recipient=recipient,
				event_key=clean_key,
				event_type=event_kind,
				queue=selected_queue,
				allowed_channels=permitted,
				delivered_channels=(),
				locale=DEFAULT_LOCALE,
			)
		locale = self._locale_resolver(recipient)
		formatted_args = {
			key: format_date(arg, locale) if isinstance(arg, date) else arg for key, arg in args.items()
		}
		subject_template = self._translate(notification["subject"], lang=locale, context=TRANSLATION_CONTEXT)
		message_template = self._translate(notification["message"], lang=locale, context=TRANSLATION_CONTEXT)
		rendered_subject = subject_template.format(**formatted_args)
		rendered_message = self._escape_html(message_template.format(**formatted_args))
		delivery_id = self._id_builder(clean_key, recipient)
		delivered: list[str] = []
		for channel in target_channels:
			sink = self._in_app_channel if channel == IN_APP_CHANNEL else self._email_channel
			if sink.deliver(
				recipient=recipient,
				delivery_id=delivery_id,
				subject=rendered_subject,
				message=rendered_message,
				locale=locale,
				record=record,
			):
				delivered.append(channel)
		return NotificationDelivery(
			recipient=recipient,
			event_key=clean_key,
			event_type=event_kind,
			queue=selected_queue,
			allowed_channels=permitted,
			delivered_channels=tuple(delivered),
			locale=locale,
		)

	def enqueue(
		self,
		*,
		recipient: str,
		event_key: str,
		notification: Mapping[str, str],
		args: Mapping[str, object],
		event_type: str | None = None,
		record: tuple[str, str] | None = None,
		channels: Iterable[str] | None = None,
		enqueue_after_commit: bool = True,
	) -> NotificationDelivery:
		if self._job_queue is None:
			raise RuntimeError("A job queue service is required to enqueue notifications.")
		clean_key = _require_event_key(event_key)
		event_kind = normalize_event_type(event_type) or DEFAULT_QUEUE
		selected_queue = self._queue_selector.select(event_kind)
		if self._access_policy is not None and not self._access_policy.allows(recipient, record):
			return NotificationDelivery(
				recipient=recipient,
				event_key=clean_key,
				event_type=event_kind,
				queue=selected_queue,
				allowed_channels=(),
				delivered_channels=(),
				locale=DEFAULT_LOCALE,
			)
		permitted = self._preferences.allowed_channels(recipient, event_kind)
		target_channels = self._filter_channels(permitted, channels)
		if not target_channels:
			return NotificationDelivery(
				recipient=recipient,
				event_key=clean_key,
				event_type=event_kind,
				queue=selected_queue,
				allowed_channels=permitted,
				delivered_channels=(),
				locale=DEFAULT_LOCALE,
			)
		delivery_id = self._id_builder(clean_key, recipient)
		self._job_queue.submit(
			"platform_core.notification_email.deliver_notification",
			queue=selected_queue,
			job_id=delivery_id,
			enqueue_after_commit=enqueue_after_commit,
			recipient=recipient,
			event_key=clean_key,
			notification=dict(notification),
			args=dict(args),
			event_type=event_kind,
			record=record,
			channels=target_channels,
		)
		return NotificationDelivery(
			recipient=recipient,
			event_key=clean_key,
			event_type=event_kind,
			queue=selected_queue,
			allowed_channels=permitted,
			delivered_channels=(),
			locale=self._locale_resolver(recipient),
		)

	@staticmethod
	def _filter_channels(permitted: tuple[str, ...], requested: Iterable[str] | None) -> tuple[str, ...]:
		if requested is None:
			return permitted
		wanted = set(requested)
		return tuple(channel for channel in permitted if channel in wanted)


def _default_dispatcher() -> NotificationDispatcher:
	site_conf = getattr(frappe, "conf", None) or {}
	has_perm = getattr(frappe, "has_permission", lambda *_args, **_kwargs: True)
	enqueue_fn = getattr(frappe, "enqueue", None)
	return NotificationDispatcher(
		preferences=ChannelPreferences(frappe.db),
		queue_selector=EventQueueSelector(),
		in_app_channel=FrappeInAppChannel(frappe.db),
		email_channel=FrappeEmailChannel(frappe.db, frappe.sendmail),
		access_policy=NotificationAccessPolicy(frappe.db, site_conf, has_perm),
		job_queue=FrappeJobQueue(enqueue_fn) if enqueue_fn is not None else None,
	)


def select_event_queue(event_type: str | None = None) -> str:
	"""Return the worker queue name suited to `event_type`."""
	return EventQueueSelector().select(event_type)


def deliver_notification(
	*,
	recipient: str,
	event_key: str,
	notification: Mapping[str, str],
	args: Mapping[str, object],
	event_type: str | None = None,
	record: tuple[str, str] | None = None,
	channels: Iterable[str] | None = None,
) -> NotificationDelivery:
	"""Deliver a localized notification across the channels permitted by the recipient."""
	return _default_dispatcher().deliver(
		recipient=recipient,
		event_key=event_key,
		notification=notification,
		args=args,
		event_type=event_type,
		record=record,
		channels=channels,
	)


def enqueue_notification(
	*,
	recipient: str,
	event_key: str,
	notification: Mapping[str, str],
	args: Mapping[str, object],
	event_type: str | None = None,
	record: tuple[str, str] | None = None,
	channels: Iterable[str] | None = None,
	enqueue_after_commit: bool = True,
) -> NotificationDelivery:
	"""Queue a localized notification onto the worker queue suited to `event_type`."""
	return _default_dispatcher().enqueue(
		recipient=recipient,
		event_key=event_key,
		notification=notification,
		args=args,
		event_type=event_type,
		record=record,
		channels=channels,
		enqueue_after_commit=enqueue_after_commit,
	)


def send_notification(
	*,
	recipient: str,
	event_key: str,
	notification: dict,
	args: dict,
	event_type: str | None = None,
	record: tuple[str, str] | None = None,
) -> bool:
	"""Queue the notification email when the recipient allows email and it was not already sent."""
	delivery = deliver_notification(
		recipient=recipient,
		event_key=event_key,
		notification=notification,
		args=args,
		event_type=event_type,
		record=record,
		channels=(EMAIL_CHANNEL,),
	)
	return EMAIL_CHANNEL in delivery.delivered_channels


def send_event_notifications(
	*, candidates: Iterable[str], doctype: str, name: str, event_key: str, notification: dict, args: dict
) -> int:
	"""Queue one message per eligible user in the event's audience."""
	return sum(
		send_notification(
			recipient=user, event_key=event_key, notification=notification, args=args, record=(doctype, name)
		)
		for user in dict.fromkeys(candidates)
	)
