# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish names and texts use the dotless letter on purpose.
"""CC-P259: server messages pick plural, ordinal, gender and list forms.

Expected results come from task CC-P259:

- CC-P259-A: an Arabic plural message called with 3 picks the `few` form.
- CC-P259-B: "{count, plural, one {# record} other {# records}}" in English with 5 gives "5 records".
- CC-P259-C: a Turkish list of three given names is joined with commas and the Turkish "and".
- CC-P259-D: a select message for a person of unknown gender gives the `other` form.

The SDK function `platform_core.sdk.message_format.format_message` is called directly. The
notification dispatcher in `platform_core.notification_email` is the product caller: it turns a
notification into the subject and body of the in-app message and the email.

Each test builds its own cc-p259 trial site: its own site name, users, language, settings and
message sinks. Translations come from the app's real tr.csv. No message leaves the test.
"""

from __future__ import annotations

import csv
import html
import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

APP_ROOT = Path(__file__).resolve().parents[2]
TRANSLATION_CSV = APP_ROOT / "platform_core" / "translations" / "tr.csv"


def _install_frappe_boundary_if_missing() -> None:
	if "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None:
		return
	frappe_module = types.ModuleType("frappe")
	frappe_module._ = lambda text, **_options: text
	frappe_module.conf = {}

	def raise_validation(message, *_args, **_kwargs):
		raise ValueError(message)

	frappe_module.throw = raise_validation
	frappe_module.utils = SimpleNamespace(escape_html=html.escape)
	frappe_module.db = SimpleNamespace(
		get_value=lambda *_a, **_k: None, get_single_value=lambda *_a, **_k: None
	)
	sys.modules["frappe"] = frappe_module


if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))
_install_frappe_boundary_if_missing()
notification_email = importlib.import_module("platform_core.notification_email")
message_format = importlib.import_module("platform_core.sdk.message_format")


def _turkish_catalog() -> dict[tuple[str, str], str]:
	with TRANSLATION_CSV.open(encoding="utf-8-sig", newline="") as handle:
		return {(row[0], row[2]): row[1] for row in csv.reader(handle) if len(row) >= 3}


class CCP259TrialSite:
	"""One cc-p259 trial site: users, their languages, the site setting and what was delivered."""

	def __init__(self, site_name: str, *, gender_neutral: bool = False):
		self.site_name = site_name
		self.site_config = {notification_email.GENDER_NEUTRAL_KEY: gender_neutral}
		self.languages: dict[str, str] = {}
		self.delivered: list[dict[str, object]] = []
		self.catalog = _turkish_catalog()

	def add_user(self, user: str, language: str) -> str:
		self.languages[user] = language
		return user

	def get_value(self, doctype: str, name: str, field: str):
		if doctype == "User" and field == "enabled":
			return 1 if name in self.languages else None
		if doctype == "Notification Settings":
			return 1 if name in self.languages else 0
		return None

	def translate(self, text: str, lang: str | None = None, context: str | None = None) -> str:
		if (lang or "").startswith("tr"):
			return self.catalog.get((text, context), text)
		return text

	def deliver(self, **delivery) -> bool:
		self.delivered.append(delivery)
		return True

	def dispatcher(self):
		return notification_email.NotificationDispatcher(
			preferences=notification_email.ChannelPreferences(self),
			queue_selector=notification_email.EventQueueSelector(),
			in_app_channel=self,
			email_channel=self,
			locale_resolver=lambda user: notification_email.choose_locale(self.languages[user], "tr"),
			translate=self.translate,
			escape_html=html.escape,
			id_builder=lambda event_key, user: f"{event_key}@{self.site_name}",
			gender_neutral=lambda: self.site_config[notification_email.GENDER_NEUTRAL_KEY] is True,
		)

	def notify(self, user: str, notification: dict, args: dict) -> dict[str, object]:
		self.dispatcher().deliver(
			recipient=user,
			event_key=f"{self.site_name}:{user}:tasks",
			notification=notification,
			args=args,
			event_type="task_assigned",
			channels=(notification_email.EMAIL_CHANNEL,),
		)
		return self.delivered[-1]


class CCP259MessageFormat(unittest.TestCase):
	def test_cc_p259_a_arabic_plural_with_three_picks_few(self):
		message = "{count, plural, zero {zero} one {one} two {two} few {few} many {many} other {other}}"
		self.assertEqual(message_format.format_message(message, {"count": 3}, "ar"), "few")
		self.assertEqual(message_format.plural_category(3, "ar"), "few")

	def test_cc_p259_a_all_six_cldr_classes_are_reachable(self):
		message = "{n, plural, zero {zero} one {one} two {two} few {few} many {many} other {other}}"
		written = [message_format.format_message(message, {"n": n}, "ar") for n in (0, 1, 2, 3, 11, 100)]
		self.assertEqual(written, list(message_format.PLURAL_CATEGORIES))

	def test_cc_p259_b_english_plural_with_five_gives_five_records(self):
		message = "{count, plural, one {# record} other {# records}}"
		self.assertEqual(message_format.format_message(message, {"count": 5}, "en"), "5 records")
		self.assertEqual(message_format.format_message(message, {"count": 1}, "en-GB"), "1 record")

	def test_cc_p259_b_product_notification_writes_the_english_plural(self):
		site = CCP259TrialSite("cc-p259-b.localhost")
		user = site.add_user("reader-b@example.test", "en")
		sent = site.notify(
			user,
			notification_email.TASKS_ASSIGNED,
			{
				"count": 5,
				"assigner": "Sample Lead",
				"assigner_gender": "",
				"titles": ["A1", "A2", "A3", "A4", "A5"],
			},
		)
		self.assertEqual(sent["subject"], "5 new tasks")
		self.assertEqual(
			sent["message"],
			"Sample Lead gave you 5 tasks: A1, A2, A3, A4, and A5. They wait for your answer.",
		)

	def test_cc_p259_c_turkish_list_of_three_names(self):
		self.assertEqual(message_format.format_list(["Ali", "Ayşe", "Can"], "tr"), "Ali, Ayşe ve Can")
		self.assertEqual(
			message_format.format_message("{names}", {"names": ("Ali", "Ayşe", "Can")}, "tr"),
			"Ali, Ayşe ve Can",
		)

	def test_cc_p259_c_product_notification_writes_the_turkish_list(self):
		site = CCP259TrialSite("cc-p259-c.localhost")
		user = site.add_user("reader-c@example.test", "tr")
		sent = site.notify(
			user,
			notification_email.TASKS_ASSIGNED,
			{
				"count": 3,
				"assigner": "Örnek Yönetici",
				"assigner_gender": "female",
				"titles": ["Ali", "Ayşe", "Can"],
			},
		)
		self.assertEqual(sent["subject"], "3 yeni iş")
		self.assertEqual(
			sent["message"], "Örnek Yönetici size 3 iş verdi: Ali, Ayşe ve Can. Yanıtınızı bekliyor."
		)
		self.assertEqual(sent["locale"], "tr")

	def test_cc_p259_d_unknown_gender_picks_other(self):
		message = "{gender, select, female {She replied.} male {He replied.} other {They replied.}}"
		for unknown in ({}, {"gender": None}, {"gender": ""}, {"gender": "unknown"}):
			with self.subTest(values=unknown):
				self.assertEqual(message_format.format_message(message, unknown, "en"), "They replied.")
		self.assertEqual(message_format.format_message(message, {"gender": "female"}, "en"), "She replied.")

	def test_cc_p259_d_product_notification_uses_other_for_unknown_gender(self):
		site = CCP259TrialSite("cc-p259-d.localhost")
		user = site.add_user("reader-d@example.test", "en")
		args = {"count": 1, "assigner": "Sample Lead", "titles": ["Budget"]}
		sent = site.notify(user, notification_email.TASKS_ASSIGNED, args)
		self.assertEqual(sent["subject"], "1 new task")
		self.assertEqual(sent["message"], "Sample Lead gave you 1 task: Budget. They wait for your answer.")

	def test_gender_neutral_site_always_uses_other(self):
		site = CCP259TrialSite("cc-p259-neutral.localhost", gender_neutral=True)
		user = site.add_user("reader-n@example.test", "en")
		args = {"count": 2, "assigner": "Sample Lead", "assigner_gender": "male", "titles": ["A", "B"]}
		sent = site.notify(user, notification_email.TASKS_ASSIGNED, args)
		self.assertEqual(sent["message"], "Sample Lead gave you 2 tasks: A and B. They wait for your answer.")
		other_site = CCP259TrialSite("cc-p259-gendered.localhost")
		other_user = other_site.add_user("reader-g@example.test", "en")
		sent = other_site.notify(other_user, notification_email.TASKS_ASSIGNED, args)
		self.assertTrue(sent["message"].endswith("He waits for your answer."))

	def test_select_and_plural_without_other_are_rejected(self):
		for message in (
			"{gender, select, female {She} male {He}}",
			"{count, plural, one {# item}}",
			"{place, selectordinal, one {#st}}",
		):
			with self.subTest(message=message), self.assertRaises(message_format.MessageFormatError):
				message_format.format_message(message, {"gender": "female", "count": 1, "place": 1}, "en")

	def test_selectordinal_exact_offset_and_quotes(self):
		ordinal = "{place, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}"
		self.assertEqual(
			[message_format.format_message(ordinal, {"place": n}, "en") for n in (1, 2, 3, 4, 11, 22)],
			["1st", "2nd", "3rd", "4th", "11th", "22nd"],
		)
		exact = "{count, plural, offset:1 =0 {Nobody} =1 {Only you} one {You and # other} other {You and # others}}"
		self.assertEqual(
			[message_format.format_message(exact, {"count": n}, "en") for n in (0, 1, 2, 4)],
			["Nobody", "Only you", "You and 1 other", "You and 3 others"],
		)
		self.assertEqual(
			message_format.format_message("Don't write '{name}' or ''{name}''.", {"name": "x"}, "en"),
			"Don't write {name} or 'x'.",
		)
		self.assertEqual(
			message_format.format_message("{count, plural, other {# '#' {count}}}", {"count": 1200}, "tr"),
			"1.200 # 1200",
		)

	def test_existing_notification_text_still_works(self):
		site = CCP259TrialSite("cc-p259-old.localhost")
		user = site.add_user("reader-o@example.test", "tr")
		sent = site.notify(
			user, notification_email.TASK_ASSIGNED, {"title": "Kontrol", "due_date": "1 Ocak 2027"}
		)
		self.assertEqual(sent["subject"], "Yeni iş: Kontrol")

	def test_every_new_turkish_message_parses_and_keeps_other(self):
		catalog = _turkish_catalog()
		for key in ("subject", "message"):
			source = notification_email.TASKS_ASSIGNED[key]
			translated = catalog[(source, notification_email.TRANSLATION_CONTEXT)]
			with self.subTest(key=key):
				message_format.parse_message(source)
				message_format.parse_message(translated)


if __name__ == "__main__":
	unittest.main()
