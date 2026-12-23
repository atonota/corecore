import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4


# The five states of an app that is installed, subscribed and switched on, with nothing held back.
ALL_OPEN = {
	"installed": True,
	"subscribed": True,
	"enabled": True,
	"suspended": False,
	"read_only": False,
}


class PermissionDeniedError(Exception):
	http_status_code = 403


class SubscriptionTest(unittest.TestCase):
	def setUp(self):
		self.clock = 1000
		self.press_key = uuid4().hex
		self.entries = {}
		self.config = {
			"press_subscription_url": "https://press.example.test",
			"sk_example": self.press_key,
			"platform_subscriptions": {
				"example": {
					"enabled": True,
					"permission_doctype": "Example Record",
					"trial_ends_at": 1060,
					"trial_plan": "pro",
					"plans": {
						"pro": {"features": ["export_report"]},
						"basic": {"features": ["overview"], "read_only": True},
					},
				}
			},
		}
		self.cache = SimpleNamespace(
			get_value=self.cache_get,
			set_value=self.cache_set,
			delete_value=lambda key: self.entries.pop((self.frappe.local.site, key), None),
		)
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site="tenant.example.test", response_headers={}),
			session=SimpleNamespace(user="account@example.test"),
			cache=self.cache,
			get_installed_apps=Mock(return_value=["example"]),
			PermissionError=PermissionDeniedError,
			has_permission=Mock(return_value=True),
			throw=self.raise_permission,
			_=str,
			whitelist=lambda **options: lambda function: function,
		)
		source = Path(__file__).with_name("subscription.py")
		spec = importlib.util.spec_from_file_location("subscription_under_test", source)
		self.gate = importlib.util.module_from_spec(spec)
		self.response = {
			"site": "tenant.example.test",
			"document_name": "example",
			"plan": "pro",
			"enabled": 1,
		}
		self.post = Mock(
			return_value=SimpleNamespace(status_code=200, json=lambda: {"message": self.response})
		)
		with patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"requests": SimpleNamespace(post=self.post, RequestException=OSError),
			},
		):
			spec.loader.exec_module(self.gate)
		self.gate.time = lambda: self.clock

	def raise_permission(self, message, exception):
		raise exception(message)

	def cache_get(self, key, **options):
		snapshot, expires = self.entries.get((self.frappe.local.site, key), (None, 0))
		return snapshot if self.clock < expires else None

	def cache_set(self, key, snapshot, expires_in_sec=None):
		self.entries[self.frappe.local.site, key] = (snapshot, self.clock + (expires_in_sec or 10000))

	def test_press_plan_is_site_bound_and_refetched_after_expiry(self):
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.assertEqual(self.gate.feature_decision("example", "export_report")["plan"], "pro")
		self.post.assert_called_once_with(
			"https://press.example.test/api/method/press.api.developer.marketplace.get_subscription_info",
			json={"secret_key": self.press_key},
			timeout=3,
			allow_redirects=False,
		)
		self.frappe.local.site = "another.example.test"
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.frappe.local.site = "tenant.example.test"
		self.response["plan"] = "basic"
		self.clock += self.gate.CACHE_SECONDS
		self.assertEqual(self.gate.feature_decision("example", "export_report")["plan"], "basic")
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.assertEqual(self.post.call_count, 3)
		self.assertTrue(self.gate.has_feature("example", "overview", operation="read"))
		self.assertFalse(self.gate.has_feature("example", "overview"))

	def test_ui_and_server_agree_after_trial_ends(self):
		self.assertTrue(self.gate.feature_decision("example", "export_report")["allowed"])
		self.clock = 1060
		decision = self.gate.feature_decision("example", "export_report")
		self.assertFalse(decision["allowed"])
		self.assertTrue(decision["state"]["read_only"])
		self.assertTrue(self.gate.has_feature("example", "export_report", operation="read"))
		self.assertTrue(self.gate.feature_decision("example", "export_report", "read")["allowed"])
		self.assertEqual(decision["allowed"], self.gate.has_feature("example", "export_report"))

	def test_suspension_invalidates_plan_and_keeps_export_open(self):
		@self.gate.require_feature("example", "export_report")
		def save():
			return "saved"

		@self.gate.require_feature("example", "export_report", operation="export")
		def export():
			return "data"

		self.assertEqual(save(), "saved")
		self.post.return_value.status_code = 401
		self.gate.subscription_update_hook()
		with self.assertRaises(PermissionDeniedError) as denied:
			save()
		self.assertEqual(denied.exception.http_status_code, 403)
		self.assertTrue(self.gate.feature_decision("example", "export_report")["state"]["suspended"])
		self.assertEqual(export(), "data")
		self.assertEqual(self.post.call_count, 2)

	def test_local_disable_and_uninstalled_app(self):
		settings = self.config["platform_subscriptions"]["example"]
		settings["enabled"] = False
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.frappe.get_installed_apps.return_value = []
		self.assertFalse(self.gate.has_feature("example", "export_report", operation="export"))
		self.frappe.get_installed_apps.assert_called_with(_ensure_on_bench=True)

	def test_plan_state_reports_plan_and_states_without_a_feature(self):
		# G-92: the AI quota reads the plan from the same snapshot as the feature gate.
		self.assertEqual(self.gate.plan_state("example"), {"plan": "pro", "state": ALL_OPEN})
		self.clock = 1060
		self.assertTrue(self.gate.plan_state("example")["state"]["read_only"])
		self.frappe.get_installed_apps.return_value = []
		self.assertEqual(self.gate.plan_state("example")["plan"], None)
		self.assertFalse(self.gate.plan_state("example")["state"]["installed"])

	def test_feature_decision_guest_denied(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionDeniedError):
			self.gate.feature_decision("example", "export_report")
		self.post.assert_not_called()

	def test_native_press_expiry_belongs_to_trial_subscription(self):
		settings = self.config["platform_subscriptions"]["example"]
		del settings["trial_ends_at"]
		self.response.pop("site")
		self.config["subscription"] = {"secret_key": uuid4().hex, "expiry": "1970-01-01T00:00:00Z"}
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.config["subscription"]["secret_key"] = self.config["sk_example"]
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		settings["plans"]["paid"] = {"features": ["export_report"]}
		self.response["plan"] = "paid"
		self.gate.subscription_update_hook()
		self.assertTrue(self.gate.has_feature("example", "export_report"))

	def test_metadata_invalidates_after_commit_and_removes_old_plan(self):
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		previous_key = next(iter(self.entries))
		self.frappe.db = SimpleNamespace(after_commit=Mock())
		self.gate.meta_changed()
		self.response["plan"] = "basic"
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.frappe.db.after_commit.add.call_args.args[0]()
		self.assertNotIn(previous_key, self.entries)
		self.assertFalse(self.gate.has_feature("example", "export_report"))

	def test_feature_decision_foreign_data_denied(self):
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionDeniedError):
			self.gate.feature_decision("example", "export_report")
		self.frappe.has_permission.assert_called_once_with("Example Record", ptype="read", print_logs=False)
		self.post.assert_not_called()

	def test_press_reply_for_another_app_is_denied(self):
		self.response["document_name"] = "different-app"
		self.assertFalse(self.gate.has_feature("example", "export_report"))

	def test_in_flight_press_read_cannot_restore_invalidated_plan(self):
		previous_response = self.post.return_value

		def cross_update(*args, **kwargs):
			self.gate.subscription_update_hook()
			return previous_response

		self.post.side_effect = cross_update
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.post.side_effect = None
		self.response["plan"] = "basic"
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.assertEqual(self.post.call_count, 2)


class AppStateModelTest(unittest.TestCase):
	"""Acceptance checks for G-35 and G-127 (AJA-2487)."""

	setUp = SubscriptionTest.setUp
	raise_permission = SubscriptionTest.raise_permission
	cache_get = SubscriptionTest.cache_get
	cache_set = SubscriptionTest.cache_set

	def guarded(self, operation):
		@self.gate.require_feature("example", "export_report", operation=operation)
		def action():
			return operation

		return action

	def assert_operations(self, read, write, export):
		self.assertEqual(self.gate.has_feature("example", "export_report", operation="read"), read)
		self.assertEqual(self.gate.has_feature("example", "export_report", operation="write"), write)
		self.assertEqual(self.gate.has_feature("example", "export_report", operation="export"), export)

	def assert_write_forbidden(self):
		write = Mock()
		guarded_write = self.gate.require_feature("example", "export_report", operation="write")(write)
		with self.assertRaises(PermissionDeniedError) as denied:
			guarded_write()
		self.assertEqual(denied.exception.http_status_code, 403)
		write.assert_not_called()

	def state(self):
		return self.gate.feature_decision("example", "export_report")["state"]

	def read_is_open(self):
		return self.gate.has_feature("example", "export_report", operation="read")

	def let_basic_plan_read(self):
		basic = self.config["platform_subscriptions"]["example"]["plans"]["basic"]
		basic["features"].append("export_report")

	# G-35: subscription information

	def test_press_result_is_cached_on_the_tenant(self):
		for _attempt in range(3):
			self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.post.assert_called_once()
		self.clock += self.gate.CACHE_SECONDS - 1
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.post.assert_called_once()

	def test_missing_key_denies_feature_without_calling_press(self):
		del self.config["sk_example"]
		self.assert_operations(read=False, write=False, export=True)
		self.assertFalse(self.state()["subscribed"])
		self.post.assert_not_called()

	def test_unreachable_press_denies_feature_and_retries_shortly(self):
		self.post.side_effect = OSError("connection refused")
		self.assert_operations(read=False, write=False, export=True)
		self.assertEqual(self.post.call_count, 1)
		self.post.side_effect = None
		self.clock += 5
		self.assert_operations(read=True, write=True, export=True)
		self.assertEqual(self.post.call_count, 2)

	def test_press_server_error_denies_feature(self):
		self.post.return_value.status_code = 502
		self.assert_operations(read=False, write=False, export=True)
		self.assertFalse(self.state()["subscribed"])

	# G-127: five separate states and the server gate

	def test_five_states_are_reported_separately(self):
		self.assertEqual(
			self.state(),
			{
				"installed": True,
				"subscribed": True,
				"enabled": True,
				"suspended": False,
				"read_only": False,
			},
		)

	def test_suspended_app_rejects_api_write_with_403_and_keeps_export(self):
		self.post.return_value.status_code = 401
		self.assertTrue(self.state()["suspended"])
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")

	def test_read_only_app_rejects_write_and_keeps_read_and_export(self):
		self.response["plan"] = "basic"
		self.config["platform_subscriptions"]["example"]["plans"]["basic"]["features"].append("export_report")
		self.assertTrue(self.state()["read_only"])
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("read")(), "read")
		self.assertEqual(self.guarded("export")(), "export")

	def test_app_that_is_suspended_after_its_trial_ended_is_read_only_too(self):
		self.post.return_value.status_code = 401
		self.clock = self.config["platform_subscriptions"]["example"]["trial_ends_at"]
		suspended_after_trial = {**ALL_OPEN, "subscribed": False, "suspended": True, "read_only": True}
		self.assertEqual(self.state(), suspended_after_trial)
		self.assertFalse(self.read_is_open())
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")

	# G-127: every transition drops the cached G-35 result

	def test_transition_subscribed_to_suspended_drops_cache(self):
		self.assertEqual(self.guarded("write")(), "write")
		self.post.return_value.status_code = 401
		self.assertEqual(self.guarded("write")(), "write")
		self.gate.subscription_update_hook()
		self.assert_write_forbidden()
		self.assertTrue(self.state()["suspended"])

	def test_transition_suspended_to_subscribed_drops_cache(self):
		self.post.return_value.status_code = 401
		self.assert_write_forbidden()
		self.post.return_value.status_code = 200
		self.assert_write_forbidden()
		self.gate.subscription_update_hook()
		self.assertEqual(self.guarded("write")(), "write")
		self.assertFalse(self.state()["suspended"])

	def test_transition_subscribed_to_read_only_drops_cache(self):
		self.assertFalse(self.gate.has_feature("example", "overview", operation="read"))
		self.response["plan"] = "basic"
		self.assertEqual(self.guarded("write")(), "write")
		self.gate.subscription_update_hook()
		self.assertTrue(self.state()["read_only"])
		self.assertTrue(self.gate.has_feature("example", "overview", operation="read"))
		self.assertFalse(self.gate.has_feature("example", "overview", operation="write"))

	def test_transition_read_only_to_subscribed_drops_cache(self):
		self.response["plan"] = "basic"
		self.assertTrue(self.state()["read_only"])
		self.response["plan"] = "pro"
		self.assertTrue(self.state()["read_only"])
		self.gate.subscription_update_hook()
		self.assertFalse(self.state()["read_only"])
		self.assertEqual(self.guarded("write")(), "write")

	def test_transition_suspended_to_read_only_drops_cache(self):
		self.let_basic_plan_read()
		self.post.return_value.status_code = 401
		self.assertEqual(self.state(), {**ALL_OPEN, "subscribed": False, "suspended": True})
		self.assertFalse(self.read_is_open())
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")
		self.post.return_value.status_code = 200
		self.response["plan"] = "basic"
		self.assertEqual(self.state(), {**ALL_OPEN, "subscribed": False, "suspended": True})
		self.assertFalse(self.read_is_open())
		self.gate.subscription_update_hook()
		self.assertEqual(self.state(), {**ALL_OPEN, "read_only": True})
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("read")(), "read")
		self.assertEqual(self.guarded("export")(), "export")

	def test_transition_read_only_to_suspended_drops_cache(self):
		self.let_basic_plan_read()
		self.response["plan"] = "basic"
		self.assertEqual(self.state(), {**ALL_OPEN, "read_only": True})
		self.assertEqual(self.guarded("read")(), "read")
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")
		self.post.return_value.status_code = 401
		self.assertEqual(self.state(), {**ALL_OPEN, "read_only": True})
		self.assertEqual(self.guarded("read")(), "read")
		self.gate.subscription_update_hook()
		self.assertEqual(self.state(), {**ALL_OPEN, "subscribed": False, "suspended": True})
		self.assertFalse(self.read_is_open())
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")

	def test_subscription_that_press_switches_off_suspends_a_read_only_app_and_back(self):
		self.let_basic_plan_read()
		self.response["plan"] = "basic"
		self.assertEqual(self.guarded("read")(), "read")
		self.response["enabled"] = 0
		self.assertEqual(self.state(), {**ALL_OPEN, "read_only": True})
		self.gate.subscription_update_hook()
		switched_off = {**ALL_OPEN, "subscribed": False, "suspended": True, "read_only": True}
		self.assertEqual(self.state(), switched_off)
		self.assertFalse(self.read_is_open())
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")
		self.response["enabled"] = 1
		self.assertEqual(self.state(), switched_off)
		self.assertFalse(self.read_is_open())
		self.gate.subscription_update_hook()
		self.assertEqual(self.state(), {**ALL_OPEN, "read_only": True})
		self.assertEqual(self.guarded("read")(), "read")
		self.assert_write_forbidden()

	def test_subscription_that_press_switches_off_closes_a_paid_app(self):
		settings = self.config["platform_subscriptions"]["example"]
		settings["plans"]["paid"] = {"features": ["export_report"]}
		self.response["plan"] = "paid"
		self.clock = settings["trial_ends_at"]
		self.assertEqual(self.guarded("write")(), "write")
		self.response["enabled"] = 0
		self.assertEqual(self.state(), ALL_OPEN)
		self.gate.subscription_update_hook()
		self.assertEqual(self.state(), {**ALL_OPEN, "subscribed": False, "suspended": True})
		self.assertFalse(self.read_is_open())
		self.assert_write_forbidden()
		self.assertEqual(self.guarded("export")(), "export")

	def test_transition_enabled_and_disabled_applies_immediately(self):
		settings = self.config["platform_subscriptions"]["example"]
		self.assertEqual(self.guarded("write")(), "write")
		settings["enabled"] = False
		self.assert_write_forbidden()
		self.assertFalse(self.state()["enabled"])
		settings["enabled"] = True
		self.assertEqual(self.guarded("write")(), "write")
		self.post.assert_called_once()

	def test_transition_installed_and_uninstalled_applies_immediately(self):
		self.assertEqual(self.guarded("write")(), "write")
		self.frappe.get_installed_apps.return_value = []
		self.assert_operations(read=False, write=False, export=False)
		self.assertFalse(self.state()["installed"])
		self.frappe.get_installed_apps.return_value = ["example"]
		self.assertEqual(self.guarded("write")(), "write")

	def test_clear_cache_hook_drops_subscription_cache(self):
		hooks = (Path(__file__).with_name("hooks.py")).read_text(encoding="utf-8")
		self.assertIn('"platform_core.subscription.subscription_update_hook"', hooks)
		self.assertTrue(self.gate.has_feature("example", "export_report"))
		self.response["plan"] = "basic"
		self.gate.subscription_update_hook()
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.assertEqual(self.post.call_count, 2)
