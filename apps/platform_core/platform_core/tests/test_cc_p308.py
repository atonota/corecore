# SPDX-License-Identifier: MIT
"""CC-P308: a commercial message is not sent in the recipient's local quiet hours.

Expected behaviour comes from task CC-P308:

- One settings file holds a quiet hours rule for each country. The rule keeps its start and end
  as local wall times.
- A commercial message is refused when the send falls inside the quiet hours in the recipient's
  time zone. The refusal carries the first allowed instant in UTC. The caller retries later.
  Nothing is scheduled.
- A transactional message is not affected by the rule.
- CC-P308-A: the rule closes 21:00 to 08:00 and the recipient's local time is 23:30. The send is
  refused and the refusal carries 08:00 as a UTC instant.
- CC-P308-B: the recipient's time zone is empty. The tenant's time zone is used.
- CC-P308-C: the send happens on the night of a daylight saving change. The first allowed
  instant is still right.

Each test builds its own `cc-p308` trial site with a synthetic recipient and a fake quiet hours
rule file. The samples run through the product entry points `send_commercial_notification` and
`send_notification` of `platform_core.notification_email`. Only the Frappe framework boundary is
stood in. The email channel records the message in memory. No message reaches a real recipient.
"""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


class StandInValidationError(Exception):
	pass


def _framework_stand_in() -> types.ModuleType:
	frappe = types.ModuleType("frappe")
	frappe.ValidationError = StandInValidationError
	frappe.DoesNotExistError = LookupError
	frappe._ = lambda text, *args, **kwargs: text
	frappe.utils = types.ModuleType("frappe.utils")
	frappe.whitelist = lambda *args, **kwargs: lambda function: function
	return frappe


def _load():
	names = (
		"platform_core.quiet_hours",
		"platform_core.commercial_consent",
		"platform_core.notification_email",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	stand_in = _framework_stand_in()
	with (
		patch.object(sys, "path", [str(PACKAGE.parent), *sys.path]),
		patch.dict(sys.modules, {"frappe": stand_in, "frappe.utils": stand_in.utils}),
	):
		for name in names:
			sys.modules.pop(name, None)
		return [importlib.import_module(name) for name in names]


quiet_hours, commercial_consent, notification_email = _load()

# Fake rule for the trial site. The legal hours are set by legal counsel, not by this test.
FAKE_RULES = {
	"note": "Fake cc-p308 trial rule.",
	"countries": {
		"TR": {"start": "21:00", "end": "08:00"},
		"DE": {"start": "21:00", "end": "08:00"},
		"US": {"start": "21:00", "end": "08:00"},
		"FR": {"start": "22:00", "end": "02:30"},
	},
}
CAMPAIGN = {"subject": "Spring offer", "message": "Spring offer for you."}


class TrialRegistryCache:
	"""Cache of the fake IYS provider on the trial site. No real registry is called."""

	def __init__(self):
		self.values: dict[tuple[str, str], object] = {}

	def hset(self, key, field, decision):
		self.values[(key, field)] = decision

	def hget(self, key, field):
		return self.values.get((key, field))


class TrialSiteDatabase:
	"""User rows, Frappe defaults and System Settings of one synthetic cc-p308 site."""

	def __init__(self, user: str, time_zone: str | None, country: str | None, tenant_zone: str):
		self.users = {user: {"time_zone": time_zone, "language": "en", "enabled": 1}}
		self.defaults = {(user, "country"): country} if country else {}
		self.system_settings = {"time_zone": tenant_zone, "language": "en", "country": "Turkey"}
		self.countries = {"Turkey": "tr", "Germany": "de"}
		self.email_queue: list[str] = []
		# The recipient approved commercial email locally. CC-P307 checks this before CC-P308.
		self.consent = {user: ("Approved", datetime(2026, 12, 1, 9, 0, tzinfo=UTC))}

	def get_value(self, doctype, name, field):
		if doctype == commercial_consent.DOCTYPE:
			return self.consent.get(name["recipient"]) if name.get("channel") == "Email" else None
		if doctype == "User":
			return self.users.get(name, {}).get(field)
		if doctype == "Country" and field == "code":
			return self.countries.get(name)
		return None

	def get_single_value(self, doctype, field):
		return self.system_settings.get(field) if doctype == "System Settings" else None

	def get_default(self, key, parent="__default"):
		return self.defaults.get((parent, key))

	def exists(self, doctype, filters):
		return doctype == "Email Queue" and filters.get("message_id") in self.email_queue


class CCP308TrialSite:
	"""One isolated cc-p308 trial site. It keeps sent emails in memory."""

	def __init__(self, name: str, *, time_zone: str | None, country: str | None, tenant_zone: str):
		self.site = f"cc-p308-{name}.test"
		self.user = f"trial.{name}@cc-p308-{name}.test"
		self.db = TrialSiteDatabase(self.user, time_zone, country, tenant_zone)
		self.sent: list[dict] = []
		self.registry = TrialRegistryCache()
		self.registry.hset("fake_iys:Email", self.user.lower(), commercial_consent.Decision("Approved"))
		folder = tempfile.TemporaryDirectory()
		self._folder = folder
		self.rules_file = Path(folder.name) / "quiet_hours.json"
		self.rules_file.write_text(json.dumps(FAKE_RULES), encoding="utf-8")
		framework_helpers = SimpleNamespace(
			escape_html=lambda text: text, get_system_timezone=lambda: self.db.system_settings["time_zone"]
		)
		self.frappe = SimpleNamespace(
			db=self.db,
			conf={"iys_provider": "fake"},
			cache=self.registry,
			logger=lambda *args, **kwargs: SimpleNamespace(
				info=lambda *_args: None, warning=lambda *_args: None
			),
			get_attr=lambda path: None,
			get_hooks=lambda name: [],
			local=SimpleNamespace(site=self.site),
			utils=framework_helpers,
			_=lambda text, *args, **kwargs: text,
			throw=self._throw,
			sendmail=lambda **message: self._record(message),
			ValidationError=StandInValidationError,
			DoesNotExistError=LookupError,
		)

	@staticmethod
	def _throw(message, error=StandInValidationError):
		raise error(message)

	def _record(self, message):
		self.sent.append(message)
		self.db.email_queue.append(message["message_id"])

	def call(self, entry_point: str, now: datetime, **kwargs):
		"""Call one product entry point of notification_email at the instant `now`."""
		with (
			patch.object(notification_email, "frappe", self.frappe),
			patch.object(quiet_hours, "frappe", self.frappe),
			patch.object(commercial_consent, "frappe", self.frappe),
			# The dispatcher imports the consent module when it first sends a commercial message.
			patch.dict(sys.modules, {"platform_core.commercial_consent": commercial_consent}),
			patch.object(quiet_hours, "RULES_FILE", self.rules_file),
			patch.object(quiet_hours, "utc_now", lambda: now),
		):
			return getattr(notification_email, entry_point)(recipient=self.user, **kwargs)

	def close(self):
		self._folder.cleanup()


def _site(test: unittest.TestCase, name: str, **settings) -> CCP308TrialSite:
	site = CCP308TrialSite(name, **settings)
	test.addCleanup(site.close)
	return site


def _send_campaign(site: CCP308TrialSite, now: datetime, key: str):
	return site.call("send_commercial_notification", now, event_key=key, notification=CAMPAIGN, args={})


class TestCCP308QuietHoursRefusal(unittest.TestCase):
	def test_cc_p308_a_late_evening_send_is_refused_until_eight_utc(self):
		site = _site(self, "a", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		# 20:30 UTC is 23:30 in Istanbul (+03:00).
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-a")

		self.assertEqual(site.sent, [])
		self.assertEqual(delivery.delivered_channels, ())
		self.assertEqual(delivery.reason_code, "QUIET_HOURS")
		# 08:00 on 15 January 2027 in Istanbul is 05:00 UTC.
		self.assertEqual(delivery.retry_at, "2027-01-15T05:00:00Z")

	def test_refusal_carries_the_rule_and_the_local_time_zone(self):
		site = _site(self, "a-detail", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-a-detail")

		self.assertEqual(delivery.refusal["time_zone"], "Europe/Istanbul")
		self.assertEqual(delivery.refusal["country"], "TR")
		self.assertEqual(delivery.refusal["quiet_start"], "21:00")
		self.assertEqual(delivery.refusal["quiet_end"], "08:00")

	def test_early_morning_send_is_refused_until_the_same_mornings_end(self):
		site = _site(self, "a-early", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		# 03:00 UTC is 06:00 in Istanbul.
		delivery = _send_campaign(site, datetime(2027, 1, 15, 3, 0, tzinfo=UTC), "cc-p308-a-early")
		self.assertEqual(delivery.retry_at, "2027-01-15T05:00:00Z")
		self.assertEqual(site.sent, [])

	def test_send_outside_quiet_hours_is_delivered(self):
		site = _site(self, "a-day", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		# 05:00 UTC is exactly 08:00 in Istanbul. The quiet hours are over.
		delivery = _send_campaign(site, datetime(2027, 1, 15, 5, 0, tzinfo=UTC), "cc-p308-a-day")

		self.assertEqual(delivery.delivered_channels, ("email",))
		self.assertIsNone(delivery.reason_code)
		self.assertIsNone(delivery.retry_at)
		self.assertEqual(len(site.sent), 1)

	def test_start_of_quiet_hours_is_already_closed(self):
		site = _site(self, "a-start", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		# 18:00 UTC is exactly 21:00 in Istanbul.
		delivery = _send_campaign(site, datetime(2027, 1, 14, 18, 0, tzinfo=UTC), "cc-p308-a-start")
		self.assertEqual(delivery.retry_at, "2027-01-15T05:00:00Z")

	def test_transactional_message_is_not_affected(self):
		site = _site(self, "a-tx", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		sent = site.call(
			"send_notification",
			datetime(2027, 1, 14, 20, 30, tzinfo=UTC),
			event_key="cc-p308-a-tx",
			notification=CAMPAIGN,
			args={},
		)
		self.assertTrue(sent)
		self.assertEqual(len(site.sent), 1)

	def test_commercial_event_type_is_also_checked(self):
		site = _site(self, "a-event", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		delivery = site.call(
			"deliver_notification",
			datetime(2027, 1, 14, 20, 30, tzinfo=UTC),
			event_key="cc-p308-a-event",
			notification=CAMPAIGN,
			args={},
			event_type="marketing",
			channels=("email",),
		)
		self.assertEqual(delivery.reason_code, "QUIET_HOURS")
		self.assertEqual(site.sent, [])

	def test_missing_consent_is_refused_before_quiet_hours(self):
		site = _site(self, "a-consent", time_zone="Europe/Istanbul", country="TR", tenant_zone="UTC")
		site.db.consent.clear()
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-a-consent")
		self.assertEqual(delivery.reason_code, "IYS_CONSENT_REQUIRED")
		self.assertIsNone(delivery.retry_at)

	def test_country_without_a_rule_is_not_limited(self):
		site = _site(self, "a-jp", time_zone="Asia/Tokyo", country="JP", tenant_zone="UTC")
		# 14:30 UTC is 23:30 in Tokyo. JP has no rule in the fake file.
		delivery = _send_campaign(site, datetime(2027, 1, 14, 14, 30, tzinfo=UTC), "cc-p308-a-jp")
		self.assertEqual(delivery.delivered_channels, ("email",))


class TestCCP308TenantTimeZone(unittest.TestCase):
	def test_cc_p308_b_empty_recipient_zone_uses_the_tenant_zone(self):
		site = _site(self, "b", time_zone=None, country="TR", tenant_zone="Europe/Istanbul")
		# 20:30 UTC is 20:30 in UTC but 23:30 in the tenant's zone.
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-b")

		self.assertEqual(delivery.refusal["time_zone"], "Europe/Istanbul")
		self.assertEqual(delivery.retry_at, "2027-01-15T05:00:00Z")
		self.assertEqual(site.sent, [])

	def test_blank_recipient_zone_also_uses_the_tenant_zone(self):
		site = _site(self, "b-blank", time_zone="  ", country="TR", tenant_zone="Europe/Istanbul")
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-b-blank")
		self.assertEqual(delivery.refusal["time_zone"], "Europe/Istanbul")

	def test_recipient_zone_wins_over_the_tenant_zone(self):
		site = _site(self, "b-own", time_zone="UTC", country="TR", tenant_zone="Europe/Istanbul")
		# 17:00 UTC is 20:00 in Istanbul but the recipient lives in UTC, so it is 17:00 there.
		delivery = _send_campaign(site, datetime(2027, 1, 14, 17, 0, tzinfo=UTC), "cc-p308-b-own")
		self.assertEqual(delivery.delivered_channels, ("email",))

	def test_empty_recipient_country_uses_the_tenant_country(self):
		site = _site(self, "b-country", time_zone="Europe/Istanbul", country=None, tenant_zone="UTC")
		delivery = _send_campaign(site, datetime(2027, 1, 14, 20, 30, tzinfo=UTC), "cc-p308-b-country")
		self.assertEqual(delivery.refusal["country"], "TR")


class TestCCP308DaylightSavingNight(unittest.TestCase):
	def test_cc_p308_c_spring_forward_night_gives_the_right_first_instant(self):
		site = _site(self, "c", time_zone="Europe/Berlin", country="DE", tenant_zone="UTC")
		# 22:30 UTC on 27 March 2027 is 23:30 CET. The clocks jump from 02:00 to 03:00 that night.
		delivery = _send_campaign(site, datetime(2027, 3, 27, 22, 30, tzinfo=UTC), "cc-p308-c")

		# 08:00 CEST (+02:00) on 28 March 2027 is 06:00 UTC, not 07:00 UTC.
		self.assertEqual(delivery.retry_at, "2027-03-28T06:00:00Z")
		self.assertEqual(site.sent, [])

	def test_fall_back_night_gives_the_right_first_instant(self):
		site = _site(self, "c-fall", time_zone="America/New_York", country="US", tenant_zone="UTC")
		# 03:30 UTC on 7 November 2027 is 23:30 EDT on 6 November. The clocks go back that night.
		delivery = _send_campaign(site, datetime(2027, 11, 7, 3, 30, tzinfo=UTC), "cc-p308-c-fall")

		# 08:00 EST (-05:00) on 7 November 2027 is 13:00 UTC.
		self.assertEqual(delivery.retry_at, "2027-11-07T13:00:00Z")

	def test_end_inside_the_skipped_hour_opens_when_the_clocks_jump(self):
		site = _site(self, "c-gap", time_zone="Europe/Paris", country="FR", tenant_zone="UTC")
		# The fake FR rule ends at 02:30. 02:30 does not happen in Paris on 28 March 2027.
		delivery = _send_campaign(site, datetime(2027, 3, 27, 22, 30, tzinfo=UTC), "cc-p308-c-gap")

		# The clocks jump at 01:00 UTC, from 02:00 CET to 03:00 CEST.
		self.assertEqual(delivery.retry_at, "2027-03-28T01:00:00Z")

	def test_retry_at_the_given_instant_is_delivered(self):
		site = _site(self, "c-retry", time_zone="Europe/Berlin", country="DE", tenant_zone="UTC")
		refused = _send_campaign(site, datetime(2027, 3, 27, 22, 30, tzinfo=UTC), "cc-p308-c-retry")
		retry = datetime.fromisoformat(refused.retry_at)

		delivery = _send_campaign(site, retry, "cc-p308-c-retry")
		self.assertEqual(delivery.delivered_channels, ("email",))


class TestCCP308RuleFile(unittest.TestCase):
	def test_product_rule_file_holds_valid_wall_times(self):
		rules = quiet_hours.load_rules(quiet_hours.RULES_FILE)
		self.assertTrue(rules)
		for country, rule in rules.items():
			with self.subTest(country=country):
				self.assertRegex(country, r"^[A-Z]{2}$")
				self.assertNotEqual(rule.start, rule.end)

	def test_rule_with_equal_start_and_end_is_rejected(self):
		with self.assertRaises(ValueError):
			quiet_hours.parse_rules({"countries": {"TR": {"start": "21:00", "end": "21:00"}}})

	def test_rule_with_a_bad_wall_time_is_rejected(self):
		for bad in ("24:00", "9:00", "21:60", "", None):
			with self.subTest(bad=bad), self.assertRaises(ValueError):
				quiet_hours.parse_rules({"countries": {"TR": {"start": bad, "end": "08:00"}}})

	def test_unknown_message_class_is_rejected(self):
		site = _site(self, "class", time_zone="UTC", country="TR", tenant_zone="UTC")
		with self.assertRaises(ValueError):
			site.call(
				"deliver_notification",
				datetime(2027, 1, 14, 12, 0, tzinfo=UTC),
				event_key="cc-p308-class",
				notification=CAMPAIGN,
				args={},
				message_class="promo",
			)


if __name__ == "__main__":
	unittest.main()
