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
				"frappe.rate_limiter": SimpleNamespace(
					rate_limit=lambda **options: lambda function: function
				),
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
			# CC-P196: no request id outside a request, so the header table is empty.
			headers={},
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

	def test_renew_subscription_guest_denied(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionDeniedError):
			self.gate.renew_subscription("example", "period")
		self.post.assert_not_called()

	def test_renew_subscription_foreign_data_denied(self):
		self.frappe.only_for = Mock()
		self.frappe.has_permission.return_value = False
		self.config["platform_subscriptions"]["example"]["period_ends_at"] = self.clock
		with self.assertRaises(PermissionDeniedError):
			self.gate.renew_subscription("example", "period")
		self.frappe.has_permission.assert_called_once_with("Example Record", ptype="write", print_logs=False)
		self.post.assert_not_called()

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

	def test_doctype_rename_invalidates_after_commit(self):
		self.frappe.db = SimpleNamespace(after_commit=Mock())
		self.gate.meta_changed(Mock(), "after_rename", "Old", "New", False)
		self.frappe.db.after_commit.add.assert_called_once_with(self.gate.subscription_update_hook)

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

	# CC-39: the plan choice is refused before any membership of the company is counted.

	def test_select_plan_guest_denied(self):
		self.frappe.session.user = "Guest"
		self.frappe.get_roles = Mock(return_value=["Guest"])
		self.frappe.db = SimpleNamespace(count=Mock())
		with self.assertRaises(PermissionDeniedError):
			self.gate.select_plan("example", "basic")
		self.frappe.db.count.assert_not_called()

	def test_select_plan_foreign_data_denied(self):
		# A member without the company administrator role must not read the company's member count.
		self.frappe.get_roles = Mock(return_value=["Website User"])
		self.frappe.db = SimpleNamespace(count=Mock(return_value=3))
		with self.assertRaises(PermissionDeniedError):
			self.gate.select_plan("example", "basic")
		self.frappe.get_roles.assert_called_once_with("account@example.test")
		self.frappe.db.count.assert_not_called()

	def test_payment_notice_guest_denied(self):
		# A guest sends a notice that Press does not confirm. The cached plan stays.
		self.frappe.session.user = "Guest"
		self.assertEqual(self.gate.plan_state("example")["plan"], "pro")
		with self.assertRaises(self.gate.PaymentNoticeRejected) as rejected:
			self.gate.payment_notice(app="example", plan="basic", enabled=1)
		self.assertEqual(rejected.exception.http_status_code, 401)
		self.response["plan"] = "basic"
		self.assertEqual(self.gate.plan_state("example")["plan"], "pro")

	def test_payment_notice_foreign_data_denied(self):
		# Press answers for another site. That answer cannot confirm a notice on this site.
		self.response["site"] = "another.example.test"
		with self.assertRaises(self.gate.PaymentNoticeRejected):
			self.gate.payment_notice(app="example", plan="pro", enabled=1)
		# An app this site does not manage never sends a key to Press.
		self.post.reset_mock()
		with self.assertRaises(self.gate.PaymentNoticeRejected):
			self.gate.payment_notice(app="different-app", plan="pro", enabled=1)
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


class FeatureGateWiringTest(unittest.TestCase):
	"""Acceptance checks for G-106 (AJA-2488): one decision for server actions, record events and UI."""

	raise_permission = SubscriptionTest.raise_permission
	cache_get = SubscriptionTest.cache_get
	cache_set = SubscriptionTest.cache_set

	def setUp(self):
		SubscriptionTest.setUp(self)
		self.settings = self.config["platform_subscriptions"]["example"]
		self.settings["doctypes"] = {"Example Record": "export_report"}
		self.frappe.flags = SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
		self.record = SimpleNamespace(doctype="Example Record")

	def decision(self, feature="export_report"):
		return self.gate.feature_decision("example", feature)

	def end_trial(self):
		self.clock = 1060

	def downgrade_plan(self):
		self.response["plan"] = "basic"
		self.settings["plans"]["basic"]["features"].append("export_report")
		self.gate.subscription_update_hook()

	def suspend(self):
		self.post.return_value.status_code = 401
		self.gate.subscription_update_hook()

	def assert_record_write_forbidden(self, event="before_validate"):
		with self.assertRaises(PermissionDeniedError) as denied:
			self.gate.guard_document(self.record, event)
		self.assertEqual(denied.exception.http_status_code, 403)

	def assert_read_only(self, reason):
		decision = self.decision()
		self.assertEqual(decision["operations"], {"read": True, "write": False, "export": True})
		self.assertEqual(decision["read_only_reason"], reason)
		# The UI flag and both server gates read the same decision.
		self.assertFalse(self.gate.has_feature("example", "export_report"))
		self.assertTrue(self.gate.has_feature("example", "export_report", operation="read"))
		self.assert_record_write_forbidden()

	# One response tells the UI what the server allows.

	def test_active_app_reports_every_operation_and_no_reason(self):
		decision = self.decision()
		self.assertEqual(decision["operations"], {"read": True, "write": True, "export": True})
		self.assertIsNone(decision["read_only_reason"])
		self.assertIsNone(self.gate.guard_document(self.record, "before_validate"))

	def test_feature_outside_the_plan_is_closed_without_a_read_only_reason(self):
		decision = self.decision("overview")
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertIsNone(decision["read_only_reason"])

	# An enabled subscription can be read-only. Suspension closes the feature.

	def test_trial_end_makes_the_app_read_only(self):
		self.end_trial()
		self.assert_read_only("trial_ended")

	def test_plan_downgrade_makes_the_app_read_only(self):
		self.decision()
		self.downgrade_plan()
		self.assert_read_only("plan")

	def test_suspension_cannot_restore_access_from_the_last_plan(self):
		self.decision()
		self.suspend()
		decision = self.decision()
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertEqual(decision["read_only_reason"], "suspended")
		self.assertFalse(self.gate.has_feature("example", "export_report", operation="read"))
		self.assert_record_write_forbidden()
		self.assertTrue(self.decision()["state"]["suspended"])
		# Suspension does not open a feature the last plan never had.
		self.assertFalse(self.gate.has_feature("example", "overview", operation="read"))

	def test_disabled_subscription_closes_access_even_with_a_plan(self):
		self.response["enabled"] = 0
		decision = self.decision()
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertEqual(decision["read_only_reason"], "suspended")
		self.assertFalse(self.gate.has_feature("example", "export_report", operation="read"))
		self.assert_record_write_forbidden()

	def test_suspension_without_a_known_plan_keeps_reading_closed(self):
		self.suspend()
		decision = self.decision()
		self.assertEqual(decision["operations"], {"read": False, "write": False, "export": True})
		self.assertEqual(decision["read_only_reason"], "suspended")
		self.assert_record_write_forbidden()

	def test_previous_site_plan_cannot_enable_access(self):
		self.decision()
		self.frappe.local.site = "another.example.test"
		self.post.return_value.status_code = 401
		self.assertFalse(self.gate.has_feature("example", "export_report", operation="read"))

	def test_reactivated_app_is_writable_again(self):
		self.decision()
		self.suspend()
		self.assert_record_write_forbidden()
		self.post.return_value.status_code = 200
		self.gate.subscription_update_hook()
		self.assertIsNone(self.gate.guard_document(self.record, "before_validate"))
		self.assertIsNone(self.decision()["read_only_reason"])

	# Record events use the same gate.

	def test_record_gate_covers_every_write_event(self):
		self.end_trial()
		for event in ("before_validate", "before_cancel", "before_update_after_submit"):
			with self.subTest(event=event):
				self.assert_record_write_forbidden(event)
		with self.assertRaises(PermissionDeniedError):
			self.gate.guard_document(self.record, "before_rename", "old", "new", False)

	def test_record_gate_ignores_other_record_types(self):
		self.end_trial()
		other = SimpleNamespace(doctype="Unrelated Record")
		self.assertIsNone(self.gate.guard_document(other, "before_validate"))
		self.post.assert_not_called()

	def test_record_gate_is_closed_for_a_disabled_app(self):
		self.settings["enabled"] = False
		self.assert_record_write_forbidden()

	def test_record_gate_lets_site_maintenance_through(self):
		self.end_trial()
		for flag in ("in_migrate", "in_install", "in_patch"):
			with self.subTest(flag=flag):
				setattr(self.frappe.flags, flag, True)
				self.assertIsNone(self.gate.guard_document(self.record, "before_validate"))
				setattr(self.frappe.flags, flag, False)
		self.assert_record_write_forbidden()

	def test_hooks_run_the_record_gate_on_every_record_type(self):
		import ast

		tree = ast.parse(Path(__file__).with_name("hooks.py").read_text())
		values = {
			node.targets[0].id: node.value
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}
		every_type = ast.literal_eval(values["doc_events"])["*"]
		# Frappe runs before_validate on insert, save and submit, even with ignore_validate.
		for event in ("before_validate", "before_cancel", "before_update_after_submit", "before_rename"):
			with self.subTest(event=event):
				self.assertIn("platform_core.subscription.guard_document", every_type.get(event, []))
		# Retention and erasure must stay possible in a read-only application.
		self.assertNotIn("platform_core.subscription.guard_document", every_type.get("on_trash", []))
		self.assertNotIn(
			"platform_core:subscription:last_plan:", ast.literal_eval(values["persistent_cache_keys"])
		)
