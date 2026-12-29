# SPDX-License-Identifier: MIT
# Turkish texts use the dotless letter on purpose.
"""CC-P306: an SMS provider interface and the segment count of an SMS text.

Expected behaviour comes from task CC-P306 and from contracts/locale-and-notifications.md,
section 5:

- CC-P306-A: a 160 character English text fits one GSM-7 segment.
- CC-P306-B: a 71 character text with the letter s-cedilla (U+015F) needs two UCS-2 segments.
- CC-P306-C: the segment count is over the template limit. Sending stops with a reason code.
- The sender name and the template registration number come from the country setting.
- The text is written in the recipient's language.

Each sample runs on its own trial site (`cc-p306-*.test`). The site setting `sms_provider`
names the fake provider. The fake provider never sends a request. All data is synthetic.
"""

import unittest
from types import SimpleNamespace

from platform_core import notification_sms
from platform_core.notification_sms import (
	FAKE_PROVIDER,
	SmsSegments,
	count_segments,
	send_sms_notification,
)

TEMPLATE = {
	"key": "cc_p306_notice",
	"message": "{body}",
	"max_segments": 1,
}
COUNTRY_SETTINGS = {
	"TR": {
		"sender_name": "CCP306TR",
		"template_registrations": {"cc_p306_notice": "TR-REG-0001"},
	},
	"GB": {
		"sender_name": "CCP306GB",
		"template_registrations": {"cc_p306_notice": "GB-REG-0001"},
	},
}
TURKISH_SOURCE = {"Your code is {code}.": "Kodunuz {code}."}


def trial_site(name: str, **conf) -> SimpleNamespace:
	"""One synthetic trial site with the fake provider and its own outbox."""
	site_conf = {"sms_provider": FAKE_PROVIDER, "sms_country_settings": COUNTRY_SETTINGS, **conf}
	return SimpleNamespace(site=f"cc-p306-{name}.test", conf=site_conf, outbox=[])


def send(site, *, body: str, language="en", country="GB", template=None, args=None, event="event"):
	def translate(text, lang=None, context=None):
		return TURKISH_SOURCE.get(text, text) if (lang or "").startswith("tr") else text

	return send_sms_notification(
		recipient=f"trial.user@{site.site}",
		phone="+900000000000",
		country=country,
		template=template or TEMPLATE,
		args=args if args is not None else {"body": body},
		event_key=f"{site.site}:{event}",
		site_config=site.conf,
		locale_resolver=lambda _recipient: language,
		translate=translate,
		outbox=site.outbox,
	)


class TestCCP306SegmentCount(unittest.TestCase):
	def test_cc_p306_a_english_160_characters_is_one_gsm7_segment(self):
		text = ("The quick brown fox jumps over the lazy dog. " * 4)[:160]
		self.assertEqual(len(text), 160)
		self.assertEqual(count_segments(text), SmsSegments(encoding="gsm7", units=160, segments=1))
		site = trial_site("a", sms_country_settings={"GB": {**COUNTRY_SETTINGS["GB"]}})
		delivery = send(site, body=text)
		self.assertEqual(delivery.status, "sent")
		self.assertEqual((delivery.encoding, delivery.segments), ("gsm7", 1))
		self.assertEqual(len(site.outbox), 1)

	def test_cc_p306_b_turkish_letter_71_characters_is_two_ucs2_segments(self):
		text = "ş" + "a" * 70
		self.assertEqual(len(text), 71)
		self.assertEqual(count_segments(text), SmsSegments(encoding="ucs2", units=71, segments=2))
		site = trial_site("b")
		template = {**TEMPLATE, "max_segments": 2}
		delivery = send(site, body=text, language="tr", country="TR", template=template)
		self.assertEqual(delivery.status, "sent")
		self.assertEqual((delivery.encoding, delivery.segments), ("ucs2", 2))

	def test_segment_boundaries(self):
		cases = (
			("a" * 161, "gsm7", 2),
			("a" * 306, "gsm7", 2),
			("a" * 307, "gsm7", 3),
			("€" * 80, "gsm7", 1),  # The euro sign is an escape character and counts twice.
			("€" * 81, "gsm7", 2),
			("ş" * 70, "ucs2", 1),
			("ş" * 134, "ucs2", 2),
			("ş" * 135, "ucs2", 3),
			("😀" * 35, "ucs2", 1),  # One emoji takes two UCS-2 units.
			("", "gsm7", 0),
		)
		for text, encoding, segments in cases:
			with self.subTest(text=text[:3], length=len(text)):
				counted = count_segments(text)
				self.assertEqual((counted.encoding, counted.segments), (encoding, segments))

	def test_turkish_letters_inside_gsm7_stay_gsm7(self):
		# C-cedilla, u-umlaut and o-umlaut are in the GSM-7 basic alphabet. s-cedilla, g-breve,
		# the dotless i and the dotted capital I are not.
		self.assertEqual(count_segments("Çüö ÜÖ").encoding, "gsm7")
		for letter in "şğıİŞĞç":
			with self.subTest(letter=letter):
				expected = "gsm7" if letter == "Ç" else "ucs2"
				self.assertEqual(count_segments(letter).encoding, expected)


class TestCCP306SendingRules(unittest.TestCase):
	def test_cc_p306_c_over_template_limit_stops_with_reason_code(self):
		site = trial_site("c")
		delivery = send(site, body="a" * 161)
		self.assertEqual(delivery.status, "blocked")
		self.assertEqual(delivery.reason_code, "SMS_SEGMENT_LIMIT_EXCEEDED")
		self.assertEqual((delivery.segments, delivery.max_segments), (2, 1))
		self.assertEqual(site.outbox, [])

	def test_sender_and_registration_come_from_the_country_setting(self):
		site = trial_site("country")
		send(site, body="Hello", country="TR", event="tr")
		send(site, body="Hello", country="GB", event="gb")
		self.assertEqual(
			[(message.sender_name, message.template_registration_id) for message in site.outbox],
			[("CCP306TR", "TR-REG-0001"), ("CCP306GB", "GB-REG-0001")],
		)

	def test_text_is_in_the_recipient_language(self):
		site = trial_site("locale")
		template = {"key": "cc_p306_notice", "message": "Your code is {code}.", "max_segments": 1}
		tr = send(
			site, body="", language="tr", country="TR", template=template, args={"code": "1234"}, event="tr"
		)
		en = send(
			site,
			body="",
			language="en-GB",
			country="TR",
			template=template,
			args={"code": "1234"},
			event="en",
		)
		self.assertEqual([message.text for message in site.outbox], ["Kodunuz 1234.", "Your code is 1234."])
		self.assertEqual((tr.locale, en.locale), ("tr", "en-GB"))

	def test_missing_settings_stop_sending(self):
		cases = (
			({"sms_provider": None}, "GB", "SMS_PROVIDER_MISSING"),
			({"sms_provider": "real-but-unknown"}, "GB", "SMS_PROVIDER_MISSING"),
			({}, "DE", "SMS_COUNTRY_SETTINGS_MISSING"),
			(
				{"sms_country_settings": {"GB": {"sender_name": "X", "template_registrations": {}}}},
				"GB",
				"SMS_TEMPLATE_REGISTRATION_MISSING",
			),
			(
				{"sms_country_settings": {"GB": {"template_registrations": {"cc_p306_notice": "R"}}}},
				"GB",
				"SMS_SENDER_NAME_MISSING",
			),
		)
		for conf, country, reason in cases:
			with self.subTest(reason=reason):
				site = trial_site("missing", **conf)
				delivery = send(site, body="Hello", country=country)
				self.assertEqual((delivery.status, delivery.reason_code), ("blocked", reason))
				self.assertEqual(site.outbox, [])

	def test_same_event_is_sent_once(self):
		site = trial_site("repeat")
		first = send(site, body="Hello")
		second = send(site, body="Hello")
		self.assertEqual((first.status, second.status), ("sent", "duplicate"))
		self.assertEqual(len(site.outbox), 1)

	def test_missing_phone_stops_sending(self):
		site = trial_site("phone")
		delivery = send_sms_notification(
			recipient="trial.user@cc-p306-phone.test",
			phone="  ",
			country="GB",
			template=TEMPLATE,
			args={"body": "Hello"},
			event_key="cc-p306-phone:event",
			site_config=site.conf,
			locale_resolver=lambda _recipient: "en",
			translate=lambda text, **_kwargs: text,
			outbox=site.outbox,
		)
		self.assertEqual(delivery.reason_code, "SMS_PHONE_MISSING")
		self.assertEqual(site.outbox, [])

	def test_fake_provider_sends_no_request(self):
		self.assertFalse(hasattr(notification_sms.FakeSmsProvider, "_http"))
		provider = notification_sms.FakeSmsProvider()
		self.assertIsInstance(provider, notification_sms.SmsProvider)


if __name__ == "__main__":
	unittest.main()
