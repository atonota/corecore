# SPDX-License-Identifier: MIT
"""CC-P433: the delivery result of each notification on each channel.

Expected behaviour comes from task CC-P433 and `contracts/platform_core-notification-deliveries.openapi.yaml`:
- CC-P433-A: one notification goes to two channels. The result of each channel shows on its own.
- CC-P433-B: the provider accepts an SMS but sends no delivery receipt. The status is "Sent", not "Delivered".
- CC-P433-C: the administrator of another company asks for the list. The record does not show.

The tests go through `NotificationDispatcher.deliver`, `send_sms_notification` and the endpoint
`list_notification_deliveries`. Each case has its own trial site `cc-p433-*.test` and an in-memory
store. The SMS provider is the fake provider or a stand-in. All people and companies are fictional.
"""

import datetime
import html
import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

API_FILE = Path(__file__).resolve().parents[1] / "api" / "notification_deliveries.py"
TODAY = datetime.datetime(2026, 12, 28, 9, 30, 0)
RULES = {
	"status": "example",
	"platform_default": {"notification_delivery": {"days": 90, "legal_basis": "PLATFORM-DEFAULT"}},
	"countries": {"TR": {"notification_delivery": {"days": 180, "legal_basis": "KVKK-7"}}},
}
NOTICE = {"subject": "Invoice {number} is ready", "message": "Secret body text {number}."}
SMS_TEMPLATE = {"key": "cc_p433_notice", "message": "Secret code {code}.", "max_segments": 1}
SMS_COUNTRIES = {"TR": {"sender_name": "CCP433", "template_registrations": {"cc_p433_notice": "TR-REG-433"}}}


def _install_frappe_stand_in() -> None:
	"""A minimal `frappe` module for a machine without a bench. A real bench keeps its own."""
	if "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None:
		return
	frappe_module = types.ModuleType("frappe")
	frappe_module.ValidationError = type("ValidationError", (ValueError,), {})
	frappe_module.PermissionError = type("PermissionError", (PermissionError,), {})
	frappe_module._ = lambda text, **_options: text
	frappe_module.local = SimpleNamespace(site="cc-p433.test")
	frappe_module.conf = {}
	frappe_module._dict = dict
	frappe_module.utils = SimpleNamespace(escape_html=html.escape)

	def throw(message, exc=None):
		raise (exc or frappe_module.ValidationError)(message)

	frappe_module.throw = throw
	frappe_module.whitelist = lambda **_options: (lambda function: function)
	sys.modules["frappe"] = frappe_module


_install_frappe_stand_in()
notification_email = importlib.import_module("platform_core.notification_email")
notification_sms = importlib.import_module("platform_core.notification_sms")
deliveries = importlib.import_module("platform_core.notification_deliveries")
retention_rules = importlib.import_module("platform_core.privacy.retention_rules")


class MemoryDeliveryStore:
	"""The delivery records of one trial site. It has the methods of `FrappeDeliveryStore`."""

	def __init__(self):
		self.rows: dict[str, dict] = {}

	def find(self, delivery_id, channel):
		for name, row in self.rows.items():
			if row["delivery_id"] == delivery_id and row["channel"] == channel:
				return name
		return None

	def insert(self, values):
		name = f"delivery-{len(self.rows) + 1}"
		self.rows[name] = {"name": name, **values}
		return name

	def update(self, name, values):
		self.rows[name].update(values)

	def fetch(self, filters, companies, today, start, limit):
		def matches(row):
			if any(row.get(field) != wanted for field, wanted in filters.items()) or row["expires_on"] < today:
				return False
			return companies is None or not row["company"] or row["company"] in companies

		rows = sorted(filter(matches, self.rows.values()), key=lambda row: (row["sent_at"], row["name"]))
		return [dict(row) for row in reversed(rows)][start : start + limit]

	def delete_expired(self, today):
		expired = [name for name, row in self.rows.items() if row["expires_on"] < today]
		for name in expired:
			del self.rows[name]
		return len(expired)


class TrialSite:
	"""One fictional company site with its delivery records and its members."""

	def __init__(self, name, country="TR"):
		self.site = f"cc-p433-{name}.test"
		self.store = MemoryDeliveryStore()
		self.now = TODAY
		self.policy = retention_rules.TenantRetentionPolicy(billing_country=lambda: country, rules=lambda: RULES)
		self.log = deliveries.NotificationDeliveryLog(
			store=self.store, retention=self.policy, clock=lambda: self.now
		)
		# User -> (roles, companies). Companies come from the "Company" user permissions.
		self.members: dict[str, tuple[set, list]] = {}
		self.inbox = []
		self.outbox = []

	def member(self, user, roles, companies):
		self.members[user] = (set(roles), list(companies))
		return user

	def dispatcher(self, record_companies):
		def channel(box):
			return SimpleNamespace(deliver=lambda **kwargs: box.append(kwargs) is None)

		return notification_email.NotificationDispatcher(
			preferences=SimpleNamespace(allowed_channels=lambda _recipient, _event: ("in_app", "email")),
			queue_selector=SimpleNamespace(select=lambda _event: "default"),
			in_app_channel=channel(self.inbox),
			email_channel=channel(self.outbox),
			locale_resolver=lambda _recipient: "en-GB",
			translate=lambda text, **_kwargs: text,
			escape_html=html.escape,
			gender_neutral=lambda: False,
			delivery_log=self.log,
			company_resolver=lambda record: record_companies.get(record),
		)

	def send_sms(self, *, event, provider=None, **conf):
		site_config = {"sms_provider": "fake", "sms_country_settings": SMS_COUNTRIES, **conf}
		replaced = patch.object(notification_sms, "sms_provider_from_settings", lambda *_args: provider)
		with replaced if provider else nullcontext():
			return notification_sms.send_sms_notification(
				recipient=f"member.trial@{self.site}",
				phone="+900000000433",
				country="TR",
				template=SMS_TEMPLATE,
				args={"code": "433433"},
				event_key=f"{self.site}:{event}",
				company="Trial Company A",
				site_config=site_config,
				locale_resolver=lambda _recipient: "en-GB",
				translate=lambda text, **_kwargs: text,
				outbox=self.outbox,
				delivery_log=self.log,
			)

	def ask(self, user, **query):
		"""Call the endpoint as the signed-in `user` of this site."""
		roles, companies = self.members.get(user, (set(), []))
		frappe_module = sys.modules["frappe"]
		with patch.object(frappe_module, "whitelist", lambda **_options: (lambda function: function), create=True):
			endpoints = load_endpoints()
		with (
			patch.object(frappe_module, "session", SimpleNamespace(user=user), create=True),
			patch.object(frappe_module, "get_roles", lambda *_args: sorted(roles), create=True),
			patch.object(endpoints, "_user_companies", lambda _user: companies),
			patch.object(endpoints.notification_deliveries, "FrappeDeliveryStore", lambda: self.store),
			patch.object(endpoints, "_today", lambda: self.now.date()),
		):
			return endpoints.list_notification_deliveries(**query)


def load_endpoints():
	"""Load the endpoint file as the site does. The `platform_core.api` package loads every endpoint."""
	spec = importlib.util.spec_from_file_location("platform_core.api.notification_deliveries", API_FILE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class TestCCP433DeliveryResults(unittest.TestCase):
	def test_cc_p433_a_two_channels_show_two_results(self):
		site = TrialSite("a")
		admin = site.member("admin@cc-p433-a.test", {"Tenant Admin"}, ["Trial Company A"])
		record = ("Sales Invoice", "SINV-433")
		# The second call is a repeat of the same event. It writes no second history row.
		for _repeat in range(2):
			delivery = site.dispatcher({record: "Trial Company A"}).deliver(
				recipient="member.trial@cc-p433-a.test",
				event_key="invoice-ready:SINV-433",
				notification=NOTICE,
				args={"number": "SINV-433"},
				record=record,
			)
		self.assertEqual(delivery.delivered_channels, ("in_app", "email"))
		self.assertEqual(len(site.store.rows), 2)

		page = site.ask(admin, event_key="invoice-ready:SINV-433")
		by_channel = {row["channel"]: row for row in page["deliveries"]}
		self.assertEqual(set(by_channel), {"in_app", "email"})
		self.assertEqual(by_channel["in_app"]["status"], "Delivered")
		self.assertEqual(by_channel["email"]["status"], "Sent")
		for row in by_channel.values():
			self.assertEqual(row["company"], "Trial Company A")
			self.assertEqual(row["sent_at"], "2026-12-28 09:30:00")
			self.assertIsNone(row["reason_code"])
			# The text of the notification never goes into the record.
			self.assertNotIn("Secret body text", repr(row))
			self.assertNotIn("Invoice SINV-433", repr(row))
		self.assertNotIn("Secret body text", repr(site.store.rows))

	def test_cc_p433_b_accepted_without_receipt_is_sent_not_delivered(self):
		site = TrialSite("b")
		admin = site.member("admin@cc-p433-b.test", {"System Manager"}, ["Trial Company A"])
		outcome = site.send_sms(event="code")
		self.assertEqual(outcome.status, "sent")
		self.assertEqual(len(site.outbox), 1)

		(row,) = site.ask(admin)["deliveries"]
		self.assertEqual((row["channel"], row["status"]), ("sms", "Sent"))
		self.assertNotEqual(row["status"], "Delivered")
		self.assertNotIn("433433", repr(site.store.rows))

		# Only a delivery receipt of the provider turns the record into "Delivered".
		self.assertTrue(site.log.record_receipt(delivery_id=row["delivery_id"], channel="sms", delivered=True))
		(row,) = site.ask(admin)["deliveries"]
		self.assertEqual(row["status"], "Delivered")

	def test_cc_p433_c_other_company_admin_sees_no_record(self):
		site = TrialSite("c")
		own_admin = site.member("admin.a@cc-p433-c.test", {"Tenant Admin"}, ["Trial Company A"])
		other_admin = site.member("admin.b@cc-p433-c.test", {"Tenant Admin"}, ["Trial Company B"])
		site.send_sms(event="code")

		self.assertEqual(len(site.ask(own_admin)["deliveries"]), 1)
		page = site.ask(other_admin)
		self.assertEqual(page["deliveries"], [])
		self.assertFalse(page["has_more"])

		member = site.member("member@cc-p433-c.test", {"Employee"}, ["Trial Company A"])
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			site.ask(member)
		with self.assertRaises(sys.modules["frappe"].PermissionError):
			site.ask("Guest")


class TestCCP433TrialSite(unittest.TestCase):
	"""The trial site of the task: one successful, one failed and one unknown delivery."""

	def test_successful_failed_and_unknown_deliveries(self):
		site = TrialSite("trial")
		admin = site.member("admin@cc-p433-trial.test", {"Tenant Admin"}, ["Trial Company A"])
		self.assertEqual(site.send_sms(event="ok").status, "sent")
		self.assertEqual(site.send_sms(event="no-sender", sms_country_settings={"TR": {}}).status, "blocked")
		with self.assertRaises(TimeoutError):
			# An SMS provider stand-in that gives no answer. Nobody knows whether the SMS left.
			site.send_sms(event="silent", provider=SimpleNamespace(send=Mock(side_effect=TimeoutError)))

		results = {
			row["event_key"].rsplit(":", 1)[1]: (row["status"], row["reason_code"])
			for row in site.ask(admin)["deliveries"]
		}
		expected = {
			"ok": ("Sent", None),
			"no-sender": ("Failed", "SMS_SENDER_NAME_MISSING"),
			"silent": ("Unknown", "CHANNEL_NO_ANSWER"),
		}
		self.assertEqual(results, expected)


class TestCCP433Retention(unittest.TestCase):
	def test_record_follows_the_retention_rule_of_the_country(self):
		for country, last_day, basis in (("TR", "2027-06-26", "KVKK-7"), ("GB", "2027-03-28", "PLATFORM-DEFAULT")):
			site = TrialSite(country.lower(), country=country)
			site.send_sms(event="code")
			(row,) = site.store.rows.values()
			self.assertEqual((row["expires_on"].isoformat(), row["legal_basis"]), (last_day, basis))

	def test_expired_record_is_hidden_and_removed(self):
		site = TrialSite("expired", country="GB")
		admin = site.member("admin@cc-p433-expired.test", {"Tenant Admin"}, ["Trial Company A"])
		site.send_sms(event="code")
		site.now = TODAY + datetime.timedelta(days=91)
		self.assertEqual(site.ask(admin)["deliveries"], [])
		self.assertEqual(deliveries.purge_expired(site.store, today=site.now.date()), 1)
		self.assertEqual(site.store.rows, {})

	def test_rule_file_names_the_record_type(self):
		rule = retention_rules.retention_rule(retention_rules.read_rules_file(), "TR", "notification_delivery")
		self.assertGreaterEqual(rule["days"], 1)


class SiteDatabase:
	"""The database calls of the site store. It keeps the last list query."""

	def __init__(self, company_count):
		self.company_count = company_count
		self.events = []
		self.query = None
		self.db = self
		self.local = SimpleNamespace(message_log=["earlier message"])
		self._ = lambda text, context=None: text

	def exists(self, *_args):
		return True

	def count(self, _doctype):
		return self.company_count

	def get_all(self, _doctype, **query):
		self.query = query
		return []

	def savepoint(self, name):
		self.events.append(("savepoint", name))

	def rollback(self, *, save_point):
		self.events.append(("rollback", save_point))

	def log_error(self, *, title, message):
		self.events.append(("error", message))


class TestCCP433Isolation(unittest.TestCase):
	def companies_query(self, company_count):
		site = SiteDatabase(company_count)
		deliveries.FrappeDeliveryStore(site).fetch({}, ["Trial Company A"], TODAY.date(), 0, 20)
		return site.query["or_filters"]

	def test_record_without_a_company_is_hidden_when_the_site_has_two_companies(self):
		own_only = ["company", "in", ["Trial Company A"]]
		self.assertEqual(self.companies_query(2), [own_only])
		self.assertEqual(self.companies_query(1), [own_only, ["company", "is", "not set"]])

	def test_administrator_without_a_company_runs_no_query_on_a_shared_site(self):
		site = SiteDatabase(2)
		self.assertEqual(deliveries.FrappeDeliveryStore(site).fetch({}, [], TODAY.date(), 0, 20), [])
		self.assertIsNone(site.query)

	def test_no_role_reads_the_records_in_desk(self):
		folder = Path(deliveries.__file__).parent / "sdk" / "doctype" / "plt_notification_delivery"
		doctype = json.loads((folder / "plt_notification_delivery.json").read_text(encoding="utf-8"))
		self.assertEqual(doctype["permissions"], [])

	def test_failed_record_does_not_break_the_sent_notification(self):
		site = SiteDatabase(1)
		broken = Mock()

		def refuse(**_delivery):
			site.local.message_log.append("the event key is too long")
			raise RuntimeError("the event key is too long")

		broken.record.side_effect = refuse
		self.assertIsNone(deliveries.SafeDeliveryLog(broken, site).record(event_key="x" * 200))
		name = deliveries.SafeDeliveryLog.SAVEPOINT
		self.assertEqual(site.events, [("savepoint", name), ("rollback", name), ("error", "RuntimeError")])
		self.assertEqual(site.local.message_log, ["earlier message"])


class TestCCP433Paging(unittest.TestCase):
	def test_pages_and_bad_query(self):
		site = TrialSite("paging")
		admin = site.member("admin@cc-p433-paging.test", {"Tenant Admin"}, ["Trial Company A"])
		for number in range(3):
			site.now = TODAY + datetime.timedelta(minutes=number)
			site.send_sms(event=f"code-{number}")
		for query, count, has_more in (({"page_length": 2}, 2, True), ({"start": 2, "page_length": 2}, 1, False)):
			page = site.ask(admin, **query)
			self.assertEqual((len(page["deliveries"]), page["has_more"]), (count, has_more))
		self.assertEqual(len(site.ask(admin, channel="sms", status="Sent")["deliveries"]), 3)
		for bad_query in ({"channel": "pigeon"}, {"page_length": 1000}, {"start": "first"}):
			with self.assertRaises(sys.modules["frappe"].ValidationError):
				site.ask(admin, **bad_query)


if __name__ == "__main__":
	unittest.main()
