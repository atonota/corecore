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

The site setting `sms_provider` names the provider. Only the fake provider exists today. It
never sends a request. An unknown or empty name stops sending, so no message leaves silently.
"""

import hashlib
import math
from collections.abc import Callable, Mapping, MutableSequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from platform_core import notification_deliveries

PROVIDER_SETTING = "sms_provider"
COUNTRY_SETTINGS_KEY = "sms_country_settings"
FAKE_PROVIDER = "fake"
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

REASON_PHONE_MISSING = "SMS_PHONE_MISSING"
REASON_PROVIDER_MISSING = "SMS_PROVIDER_MISSING"
REASON_COUNTRY_SETTINGS_MISSING = "SMS_COUNTRY_SETTINGS_MISSING"
REASON_SENDER_NAME_MISSING = "SMS_SENDER_NAME_MISSING"
REASON_TEMPLATE_REGISTRATION_MISSING = "SMS_TEMPLATE_REGISTRATION_MISSING"
REASON_SEGMENT_LIMIT_EXCEEDED = "SMS_SEGMENT_LIMIT_EXCEEDED"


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

	def send(self, message: SmsMessage) -> bool:
		"""Send the message once. Return True when it was accepted, False when it was a repeat."""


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
	if site_config.get(PROVIDER_SETTING) == FAKE_PROVIDER:
		return FakeSmsProvider(outbox)
	return None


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
	) -> None:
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
			delivery = self._send(recipient, phone, country, template, args, delivery_id)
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
		self, recipient: str, phone: str, country: str, template: Mapping, args: Mapping, delivery_id: str
	) -> SmsDelivery:
		if not isinstance(phone, str) or not phone.strip():
			return SmsDelivery(BLOCKED, REASON_PHONE_MISSING)
		if self._provider is None:
			return SmsDelivery(BLOCKED, REASON_PROVIDER_MISSING)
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
		accepted = self._provider.send(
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
		return SmsDelivery(SENT if accepted else DUPLICATE, None, **outcome)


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
	).send(
		recipient=recipient,
		phone=phone,
		country=country,
		template=template,
		args=args,
		event_key=event_key,
		company=company,
	)
