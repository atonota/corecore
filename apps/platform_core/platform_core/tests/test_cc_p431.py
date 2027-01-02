# SPDX-License-Identifier: MIT
"""CC-P431: the chosen SMS provider is connected from its own app.

Expected behaviour comes from task CC-P431 and `contracts/locale-and-notifications.md`, section 6:
- CC-P431-A: an SMS goes to a test number. The provider returns a tracking number.
- CC-P431-B: the provider gives no answer. The delivery is "Unknown" and the SMS is not sent again.
- CC-P431-C: the company limit is full. No new SMS leaves and the administrator sees the reason.

The tests go through `send_sms_notification` and the endpoint `list_notification_deliveries`. The
site setting names the provider of `tr_localization` through the `sms_providers` hook. Each case has
its own trial site `cc-p431-*.test`. The HTTP answer is a stand-in. Numbers and companies are fictional.
"""

import importlib
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tr_localization"))
p433 = importlib.import_module("platform_core.tests.test_cc_p433")  # frappe stand-in and trial site
notification_sms = importlib.import_module("platform_core.notification_sms")
sms_gateway = importlib.import_module("tr_localization.sms_gateway")
HOOKS_FILE = Path(sms_gateway.__file__).with_name("hooks.py")

TEST_KEY = "fake-fake-fake-fake"  # Fictional; low entropy so secret scanners stay quiet.
TEST_NUMBER = "+900000000431"
COMPANY = "Trial Company A"


def site_hooks() -> dict:
	"""The `sms_providers` hook as Frappe merges it: each name gets the list of its class paths."""
	spec = importlib.util.spec_from_file_location("cc_p431_hooks", HOOKS_FILE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return {name: [path] for name, path in module.sms_providers.items()}


def load_class(path: str):
	module_name, attribute = path.rsplit(".", 1)
	return getattr(importlib.import_module(module_name), attribute)


class TrialSite(p433.TrialSite):
	def __init__(self, name):
		super().__init__(name)
		self.site = f"cc-p431-{name}.test"
		self.http = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"id": "TRK-431-0001"}))
		self.admin = self.member(f"admin@{self.site}", {"Tenant Admin"}, [COMPANY])

	def sent_today(self, company):
		rows = self.store.rows.values()
		return sum(row["company"] == company and row["status"] != "Failed" for row in rows)

	def send_sms(self, *, event, **conf):
		frappe_module = sys.modules["frappe"]
		site_config = {
			"sms_provider": "http_json",
			"sms_gateway": {"url": "https://sms-provider.cc-p431.test/v1/messages"},
			"sms_country_settings": p433.SMS_COUNTRIES,
			**conf,
		}
		with (
			patch.object(
				frappe_module,
				"get_hooks",
				lambda hook: site_hooks() if hook == "sms_providers" else {},
				create=True,
			),
			patch.object(frappe_module, "get_attr", load_class, create=True),
			patch.object(sms_gateway, "_http_post", self.http),
			patch.object(sms_gateway, "_stored_api_key", lambda: TEST_KEY),
		):
			return notification_sms.send_sms_notification(
				recipient=f"member.trial@{self.site}",
				phone=TEST_NUMBER,
				country="TR",
				template=p433.SMS_TEMPLATE,
				args={"code": "431431"},
				event_key=f"{self.site}:{event}",
				company=COMPANY,
				site_config=site_config,
				locale_resolver=lambda _recipient: "en-GB",
				translate=lambda text, **_kwargs: text,
				delivery_log=self.log,
				sent_today=self.sent_today,
			)


class TestCCP431SmsProvider(unittest.TestCase):
	def test_cc_p431_a_test_number_gets_tracking_number(self):
		site = TrialSite("a")
		outcome = site.send_sms(event="code")

		self.assertEqual(outcome.status, "sent")
		self.assertEqual(outcome.tracking_id, "TRK-431-0001")
		(call,) = site.http.call_args_list
		self.assertEqual(call.args, ("https://sms-provider.cc-p431.test/v1/messages",))
		self.assertEqual(call.kwargs["json"]["to"], TEST_NUMBER)
		self.assertEqual(call.kwargs["json"]["text"], "Secret code 431431.")
		self.assertEqual(call.kwargs["json"]["template_id"], "TR-REG-433")
		self.assertEqual(call.kwargs["headers"]["Authorization"], f"Bearer {TEST_KEY}")
		self.assertFalse(call.kwargs["allow_redirects"])
		(row,) = site.ask(site.admin)["deliveries"]
		self.assertEqual((row["channel"], row["status"]), ("sms", "Sent"))
		# The key and the text never go into the delivery record.
		self.assertNotIn(TEST_KEY, repr(site.store.rows))
		self.assertNotIn("431431", repr(site.store.rows))

	def test_cc_p431_b_no_answer_is_unknown_and_not_repeated(self):
		site = TrialSite("b")
		site.http.side_effect = TimeoutError("read timed out")
		outcome = site.send_sms(event="code")

		self.assertEqual((outcome.status, outcome.reason_code), ("unknown", "CHANNEL_NO_ANSWER"))
		self.assertEqual(site.http.call_count, 1)
		(row,) = site.ask(site.admin)["deliveries"]
		self.assertEqual((row["status"], row["reason_code"]), ("Unknown", "CHANNEL_NO_ANSWER"))
		self.assertNotIn(TEST_KEY, repr(site.store.rows))

	def test_cc_p431_c_full_company_limit_stops_the_sms(self):
		site = TrialSite("c")
		for event in ("first", "second"):
			self.assertEqual(site.send_sms(event=event, sms_daily_limit_per_company=2).status, "sent")
		outcome = site.send_sms(event="third", sms_daily_limit_per_company=2)

		self.assertEqual((outcome.status, outcome.reason_code), ("blocked", "SMS_COMPANY_LIMIT_REACHED"))
		self.assertEqual(site.http.call_count, 2)
		page = site.ask(site.admin, event_key="cc-p431-c.test:third")
		(row,) = page["deliveries"]
		self.assertEqual((row["status"], row["reason_code"]), ("Failed", "SMS_COMPANY_LIMIT_REACHED"))


if __name__ == "__main__":
	unittest.main()
