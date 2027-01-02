# SPDX-License-Identifier: MIT
"""SMS notifications: a provider interface, a fake provider and the segment count (CC-P306).

The rule is in contracts/locale-and-notifications.md, section 6:

1. The text is written in the recipient's language, in the same order as email (section 3).
2. A text that fits the GSM-7 alphabet is counted in GSM-7. Any other text is counted in UCS-2.
3. One GSM-7 segment holds 160 units, one UCS-2 segment holds 70 units. Longer texts are
   split into segments of 153 GSM-7 or 67 UCS-2 units, because each segment carries a header.
4. When the segment count is over the template limit, sending stops with a reason code.
5. The sender name and the template registration number come from the country setting
   `sms_country_settings` of the site.

The site setting `sms_provider` names the provider. The fake provider never sends a request. Any
other name comes from an app's `sms_providers` hook, so the real provider lives outside the core
(CC-P431). An unknown or empty name stops sending, so no message leaves silently.

CC-P431: a provider that gives no answer makes the delivery "Unknown". The SMS is not sent again.
The site setting `sms_daily_limit_per_company` stops new SMS of a company once the day's count is full.
"""

import hashlib
import math
from collections.abc import Callable, Mapping, MutableSequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from platform_core import notification_deliveries

PROVIDER_SETTING = "sms_provider"
PROVIDERS_HOOK = "sms_providers"
DAILY_LIMIT_SETTING = "sms_daily_limit_per_company"
COUNTRY_SETTINGS_KEY = "sms_country_settings"
FAKE_PROVIDER = "fake"
SMS_CHANNEL = notification_deliveries.SMS
# CC-P430: the user default that turns SMS notifications off. "0" closes it, unset stays open.
SMS_SETTING = "notification_sms"
TRANSLATION_CONTEXT = "platform_core.notification"

GSM7_ENCODING = "gsm7"
UCS2_ENCODING = "ucs2"
SINGLE_SEGMENT_UNITS = {GSM7_ENCODING: 160, UCS2_ENCODING: 70}
MULTI_SEGMENT_UNITS = {GSM7_ENCODING: 153, UCS2_ENCODING: 67}

# 3GPP TS 23.038, GSM 7 bit default alphabet. The escape character itself is left out.
GSM7_BASIC = frozenset(
	"@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
	"¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
# The extension table. Each of these characters takes two units: the escape and the character.
GSM7_EXTENSION = frozenset("\f^{}\\[~]|€")

SENT = "sent"
BLOCKED = "blocked"
DUPLICATE = "duplicate"
UNKNOWN = "unknown"

REASON_PHONE_MISSING = "SMS_PHONE_MISSING"
REASON_PROVIDER_MISSING = "SMS_PROVIDER_MISSING"
REASON_COUNTRY_SETTINGS_MISSING = "SMS_COUNTRY_SETTINGS_MISSING"
REASON_SENDER_NAME_MISSING = "SMS_SENDER_NAME_MISSING"
REASON_TEMPLATE_REGISTRATION_MISSING = "SMS_TEMPLATE_REGISTRATION_MISSING"
REASON_SEGMENT_LIMIT_EXCEEDED = "SMS_SEGMENT_LIMIT_EXCEEDED"
REASON_COMPANY_LIMIT_REACHED = "SMS_COMPANY_LIMIT_REACHED"


class SmsProviderNoAnswerError(TimeoutError):
	"""The provider gave no answer. Nobody knows whether the SMS left, so it is not sent again."""


@dataclass(frozen=True, slots=True)
class SmsReceipt:
	"""The answer of a provider: accepted or a repeat, and the provider's tracking number."""

	accepted: bool
	tracking_id: str | None = None


@dataclass(frozen=True, slots=True)
class SmsSegments:
	"""The encoding of a text, its length in encoding units and its segment count."""

	encoding: str
	units: int
	segments: int


def _gsm7_units(text: str) -> int | None:
	"""Units of the text in GSM-7, or None when a character is outside the alphabet."""
	units = 0
	for character in text:
		if character in GSM7_BASIC:
			units += 1
		elif character in GSM7_EXTENSION:
			units += 2
		else:
			return None
	return units


def count_segments(text: str) -> SmsSegments:
	"""Count the SMS segments of a text. GSM-7 when every character fits, otherwise UCS-2."""
	units = _gsm7_units(text)
	encoding = GSM7_ENCODING
	if units is None:
		encoding = UCS2_ENCODING
		# UCS-2 counts 16 bit units. A character outside the basic plane, such as an emoji, takes two.
		units = len(text.encode("utf-16-le")) // 2
	if units == 0:
		segments = 0
	elif units <= SINGLE_SEGMENT_UNITS[encoding]:
		segments = 1
	else:
		segments = math.ceil(units / MULTI_SEGMENT_UNITS[encoding])
	return SmsSegments(encoding=encoding, units=units, segments=segments)


@dataclass(frozen=True, slots=True)
class SmsMessage:
	"""One SMS ready for a provider."""

	delivery_id: str
	recipient: str
	phone: str
	country: str
	sender_name: str
	template_key: str
	template_registration_id: str
	locale: str
	text: str
	encoding: str
	segments: int


@runtime_checkable
class SmsProvider(Protocol):
	"""An SMS provider. A real provider sends the message. It returns False for a repeat."""

	def send(self, message: SmsMessage) -> bool | SmsReceipt:
		"""Send the message once. Return an accepted receipt, or False when it was a repeat."""


class FakeSmsProvider:
	"""An SMS provider stand in. It never sends a request. It keeps messages in an outbox."""

	def __init__(self, outbox: MutableSequence[SmsMessage] | None = None) -> None:
		self.outbox: MutableSequence[SmsMessage] = [] if outbox is None else outbox

	def send(self, message: SmsMessage) -> bool:
		if any(sent.delivery_id == message.delivery_id for sent in self.outbox):
			return False
		self.outbox.append(message)
		return True


def sms_provider_from_settings(
	site_config: Mapping[str, object], outbox: MutableSequence[SmsMessage] | None = None
) -> SmsProvider | None:
	"""The provider the site setting names. No setting or an unknown name gives None."""
	name = site_config.get(PROVIDER_SETTING)
	if name == FAKE_PROVIDER:
		return FakeSmsProvider(outbox)
	if not isinstance(name, str) or not name:
		return None
	import frappe

	get_hooks = getattr(frappe, "get_hooks", lambda _hook: {})  # A stand-in frappe may have no hooks.
	paths = (get_hooks(PROVIDERS_HOOK) or {}).get(name)
	return frappe.get_attr(paths[-1])(site_config) if paths else None


@dataclass(frozen=True, slots=True)
class CountrySmsSettings:
	"""The sender name and the template registration numbers of one country."""

	sender_name: str
	template_registrations: Mapping[str, str]


def country_settings(site_config: Mapping[str, object], country: str) -> CountrySmsSettings | None:
	"""Read the SMS setting of a country from the site setting. A missing country gives None."""
	configured = site_config.get(COUNTRY_SETTINGS_KEY)
	if not isinstance(configured, Mapping) or not isinstance(country, str):
		return None
	entry = configured.get(country.strip().upper())
	if not isinstance(entry, Mapping):
		return None
	sender_name = entry.get("sender_name")
	registrations = entry.get("template_registrations")
	return CountrySmsSettings(
		sender_name=sender_name.strip() if isinstance(sender_name, str) else "",
		template_registrations=registrations if isinstance(registrations, Mapping) else {},
	)


@dataclass(frozen=True, slots=True)
class SmsDelivery:
	"""The outcome of one SMS event for one recipient."""

	status: str
	reason_code: str | None
	locale: str | None = None
	encoding: str | None = None
	segments: int | None = None
	max_segments: int | None = None
	sender_name: str | None = None
	template_registration_id: str | None = None
	tracking_id: str | None = None


def sms_delivery_id(event_key: str, recipient: str) -> str:
	"""A fixed id of one event for one recipient. A provider uses it to skip a repeat."""
	digest = hashlib.sha256(f"sms\n{event_key}\n{recipient}".encode()).hexdigest()[:32]
	return f"sms-{digest}"


class SmsDispatcher:
	"""Prepare an SMS in the recipient's language, check its segments and hand it to a provider."""

	def __init__(
		self,
		*,
		provider: SmsProvider | None,
		site_config: Mapping[str, object],
		locale_resolver: Callable[[str], str],
		translate: Callable[..., str],
		delivery_log=None,
		sent_today: Callable[[str], int] | None = None,
	) -> None:
		# CC-P431: the count of today's SMS of a company, for the company limit.
		self._sent_today = sent_today or _site_sent_today
		# CC-P433: the result of each SMS goes to the delivery log. The text never goes there.
		self._delivery_log = delivery_log
		self._provider = provider
		self._site_config = site_config
		self._locale_resolver = locale_resolver
		self._translate = translate

	def send(
		self,
		*,
		recipient: str,
		phone: str,
		country: str,
		template: Mapping[str, object],
		args: Mapping[str, object],
		event_key: str,
		company: str | None = None,
	) -> SmsDelivery:
		delivery_id = sms_delivery_id(event_key, recipient)

		def record_result(status: str, reason_code: str | None = None) -> None:
			if self._delivery_log is not None:
				self._delivery_log.record(
					event_key=event_key, delivery_id=delivery_id, channel=notification_deliveries.SMS,
					recipient=recipient, company=company, status=status, reason_code=reason_code,
				)  # fmt: skip

		try:
			delivery = self._send(recipient, phone, country, template, args, delivery_id, company)
		except SmsProviderNoAnswerError:
			record_result(notification_deliveries.UNKNOWN, notification_deliveries.REASON_NO_ANSWER)
			return SmsDelivery(UNKNOWN, notification_deliveries.REASON_NO_ANSWER)
		except Exception:
			record_result(notification_deliveries.UNKNOWN, notification_deliveries.REASON_NO_ANSWER)
			raise
		if delivery.status == SENT:
			# The provider accepted the SMS. Only its delivery receipt makes the record "Delivered".
			record_result(notification_deliveries.SENT)
		elif delivery.status == BLOCKED:
			record_result(notification_deliveries.FAILED, delivery.reason_code)
		return delivery

	def _send(
		self, recipient, phone, country, template: Mapping, args: Mapping, delivery_id: str, company=None
	) -> SmsDelivery:
		if not isinstance(phone, str) or not phone.strip():
			return SmsDelivery(BLOCKED, REASON_PHONE_MISSING)
		if self._provider is None:
			return SmsDelivery(BLOCKED, REASON_PROVIDER_MISSING)
		limit = self._site_config.get(DAILY_LIMIT_SETTING)
		if company and isinstance(limit, int) and self._sent_today(company) >= limit:
			return SmsDelivery(BLOCKED, REASON_COMPANY_LIMIT_REACHED)
		settings = country_settings(self._site_config, country)
		if settings is None:
			return SmsDelivery(BLOCKED, REASON_COUNTRY_SETTINGS_MISSING)
		if not settings.sender_name:
			return SmsDelivery(BLOCKED, REASON_SENDER_NAME_MISSING)
		template_key = str(template["key"])
		registration = settings.template_registrations.get(template_key)
		if not isinstance(registration, str) or not registration.strip():
			return SmsDelivery(
				BLOCKED, REASON_TEMPLATE_REGISTRATION_MISSING, sender_name=settings.sender_name
			)
		locale = self._locale_resolver(recipient)
		source = str(template["message"])
		text = self._translate(source, lang=locale, context=TRANSLATION_CONTEXT).format(**args)
		counted = count_segments(text)
		max_segments = int(template["max_segments"])
		outcome = {
			"locale": locale,
			"encoding": counted.encoding,
			"segments": counted.segments,
			"max_segments": max_segments,
			"sender_name": settings.sender_name,
			"template_registration_id": registration.strip(),
		}
		if counted.segments > max_segments:
			return SmsDelivery(BLOCKED, REASON_SEGMENT_LIMIT_EXCEEDED, **outcome)
		receipt = self._provider.send(
			SmsMessage(
				delivery_id=delivery_id,
				recipient=recipient,
				phone=phone.strip(),
				country=country.strip().upper(),
				sender_name=settings.sender_name,
				template_key=template_key,
				template_registration_id=registration.strip(),
				locale=locale,
				text=text,
				encoding=counted.encoding,
				segments=counted.segments,
			)
		)
		if not isinstance(receipt, SmsReceipt):
			receipt = SmsReceipt(bool(receipt))
		status = SENT if receipt.accepted else DUPLICATE
		return SmsDelivery(status, None, tracking_id=receipt.tracking_id, **outcome)


def _site_sent_today(company: str) -> int:
	"""The company's SMS since the start of the site's day that left or may have left."""
	import frappe
	from frappe.utils import today

	filters = {"channel": SMS_CHANNEL, "company": company, "sent_at": [">=", today()]}
	return frappe.db.count(
		notification_deliveries.DOCTYPE, {**filters, "status": ["!=", notification_deliveries.FAILED]}
	)


def _default_locale_resolver(recipient: str) -> str:
	from platform_core.notification_email import recipient_locale

	return recipient_locale(recipient)


def _default_translate(text: str, **kwargs) -> str:
	import frappe

	return frappe._(text, **kwargs)


def _default_outbox() -> MutableSequence[SmsMessage]:
	import frappe

	if not hasattr(frappe.local, "fake_sms_outbox"):
		frappe.local.fake_sms_outbox = []
	return frappe.local.fake_sms_outbox


def send_sms_notification(
	*,
	recipient: str,
	phone: str,
	country: str,
	template: Mapping[str, object],
	args: Mapping[str, object],
	event_key: str,
	site_config: Mapping[str, object] | None = None,
	locale_resolver: Callable[[str], str] | None = None,
	translate: Callable[..., str] | None = None,
	outbox: MutableSequence[SmsMessage] | None = None,
	company: str | None = None,
	delivery_log=None,
	sent_today: Callable[[str], int] | None = None,
) -> SmsDelivery:
	"""Send one SMS event to one recipient through the provider of the site setting.

	Without `site_config` the result goes to the site's delivery log unless `delivery_log` is given.
	"""
	if site_config is None:
		import frappe

		site_config = frappe.conf or {}
		if delivery_log is None:
			delivery_log = notification_deliveries.site_delivery_log()
	if outbox is None and site_config.get(PROVIDER_SETTING) == FAKE_PROVIDER:
		outbox = _default_outbox()
	return SmsDispatcher(
		provider=sms_provider_from_settings(site_config, outbox),
		site_config=site_config,
		locale_resolver=locale_resolver or _default_locale_resolver,
		translate=translate or _default_translate,
		delivery_log=delivery_log,
		sent_today=sent_today,
	).send(
		recipient=recipient,
		phone=phone,
		country=country,
		template=template,
		args=args,
		event_key=event_key,
		company=company,
	)


class SmsNotificationChannel:
	"""The SMS channel of the notification dispatcher (CC-P430). The notification dispatcher
	checks the channels, quiet hours and consent, and keeps the delivery record. No second log here."""

	def __init__(
		self, sms: SmsDispatcher, contact: Callable[[str], tuple[str, str]], company_of=None
	) -> None:
		self._sms = sms
		self._contact = contact
		self._company_of = company_of or (lambda _record: None)

	def deliver(self, *, recipient: str, event_key: str, template, args: Mapping, **rendered) -> bool:
		"""Send the SMS template of the notification. A notification without one sends no SMS."""
		if not isinstance(template, Mapping):
			return False
		phone, country = self._contact(recipient)
		message = {"template": template, "args": args, "event_key": event_key}
		company = self._company_of(rendered.get("record"))
		delivery = self._sms.send(
			recipient=recipient, phone=phone, country=country, company=company, **message
		)
		if delivery.status == UNKNOWN:  # The dispatcher records "Unknown" and does not try again.
			raise SmsProviderNoAnswerError(delivery.reason_code)
		return delivery.status == SENT


def sms_enabled(db, channel: SmsNotificationChannel | None) -> Callable[[str], bool] | None:
	"""The SMS switch of a user: the site channel, the user's own switch and a mobile number."""

	def enabled(user: str) -> bool:
		if str(db.get_default(SMS_SETTING, user)).strip().lower() in {"0", "false", "no", "off"}:
			return False
		mobile = db.get_value("User", user, "mobile_no")
		return isinstance(mobile, str) and bool(mobile.strip())

	return enabled if channel is not None else None


def report_channel_failure(runtime, channel: str, failure: Exception) -> None:
	"""A notification channel failed (CC-P430). Only the channel and the error type go to the Error Log."""
	if hasattr(runtime, "log_error"):
		runtime.log_error(title=f"Notification channel {channel} failed", message=type(failure).__name__)


def _site_contact(recipient: str) -> tuple[str, str]:
	"""The user's mobile number and country code, with the tenant's country as fallback."""
	import frappe

	from platform_core.quiet_hours import RecipientSettings

	phone = frappe.db.get_value("User", recipient, "mobile_no")
	return (phone if isinstance(phone, str) else ""), (RecipientSettings().country(recipient) or "")


def site_sms_channel(runtime) -> SmsNotificationChannel | None:
	"""The SMS channel of the open site. None when the site setting names no SMS provider."""
	site_config = getattr(runtime, "conf", None) or {}
	if not site_config.get(PROVIDER_SETTING):
		return None
	outbox = _default_outbox() if site_config.get(PROVIDER_SETTING) == FAKE_PROVIDER else None
	sms = SmsDispatcher(
		provider=sms_provider_from_settings(site_config, outbox),
		site_config=site_config,
		locale_resolver=_default_locale_resolver,
		translate=_default_translate,
	)
	return SmsNotificationChannel(
		sms, _site_contact, lambda record: notification_deliveries.record_company(record, runtime)
	)
