# SPDX-License-Identifier: MIT
"""subscription.py is split by responsibility and keeps its names and behaviour (CC-P505).

`platform_core.subscription` stays the only import path. Its parts live in `subscription_parts/`
and run in the module's own namespace. So a test that loads `subscription.py` by path, or patches
`frappe` on the module, reaches the moved code as before. Each site below has its own settings.
"""

import ast
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]
SOURCE = PACKAGE / "subscription.py"
PARTS = PACKAGE / "subscription_parts"
LINE_LIMIT = 999
ENDPOINTS = ("renew_subscription", "feature_decision", "select_plan", "payment_notice")
# hooks.py names these by the module path, and dev/tests reads them from subscription.py itself.
HOOK_HANDLERS = ("guard_document", "meta_changed", "assign_free_plan", "subscription_update_hook")
PUBLIC_NAMES = """
CACHE_SECONDS DEFAULT_TIMEZONE DEFAULT_TIME_ZONE QUOTA_KEY_SECONDS ASSIGNMENTS_KEY NOTICE_RATE_LIMIT
PlanSnapshot SubscriptionGateClock MissingServiceError Clock SystemClock UsageStore CacheUsageStore
DatabaseUsageStore BillingPeriod BillingCalendar usage_key UsageEvent QuotaSnapshot in_rollout
subscription_update_hook apply_plan_event applied_plan_version meta_changed renew_subscription
assign_free_plan PressSubscriptionProvider GracePeriodPolicy SubscriptionGate subscription_gate
QuotaUsageService quota_service quota_status record_usage_event consume_module_action
record_module_event has_feature require_feature rollout guard_document require_export
feature_decision plan_state QuotaExceededError normalize_site_identifier ContractDateRange
ContractLimitException SubscriptionClock SubscriptionRuntime ContractExceptionSource QuotaUsageStore
SystemSubscriptionClock InMemoryQuotaUsageStore FrappeQuotaUsageStore FrappeSubscriptionRuntime
FrappeContractExceptionSource ContractLimitService contract_limit_service effective_limits
effective_quota consume_quota require_quota UnknownPaymentError RefundExceedsRemainingError
SUBSCRIPTION_REFUND_DOCTYPE SubscriptionRefundStore InMemorySubscriptionRefundStore
DatabaseSubscriptionRefundStore SubscriptionRefunds membership_limit PLAN_ADMIN_ROLES
member_limit_check select_plan PaymentNoticeRejected SubscriptionEvent PressNoticeVerifier
PaymentNoticeInbox apply_subscription_event payment_notice WorkspaceRecord WorkspaceVisibilityStore
FrappeWorkspaceVisibilityStore ModuleWorkspaceVisibilityService workspace_visibility_service
sync_module_workspaces managed_subscription_apps module_workspace_visible module_endpoints_open
""".split()


class PermissionDeniedError(Exception):
	http_status_code = 403


class ValidationFailedError(Exception):
	http_status_code = 417


def settings() -> dict:
	return {
		"enabled": True,
		"permission_doctype": "Example Record",
		"plans": {
			"free": {"features": ["overview"]},
			"pro": {"features": ["overview", "export_report"]},
		},
	}


class CompanySite:
	"""One company site with its own configuration, cache, user and roles."""

	def __init__(self, plan: str, user: str = "admin@example.test", roles=("Tenant Admin",)):
		self.entries = {}
		self.config = {
			"platform_subscriptions": {"example": settings()},
			"platform_plan_assignments": {"example": plan},
		}
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=f"{uuid4().hex}.example.test", response_headers={}),
			session=SimpleNamespace(user=user),
			cache=SimpleNamespace(
				get_value=lambda key, **options: self.entries.get(key),
				set_value=lambda key, cached, **options: self.entries.__setitem__(key, cached),
				delete_value=lambda key: self.entries.pop(key, None),
			),
			get_installed_apps=Mock(return_value=["frappe", "platform_core", "example"]),
			get_roles=Mock(return_value=list(roles)),
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			has_permission=Mock(return_value=True),
			throw=self.throw,
			_=lambda message, **options: message,
			whitelist=lambda **options: lambda function: function,
		)
		spec = importlib.util.spec_from_file_location(f"subscription_cc_p505_{uuid4().hex}", SOURCE)
		self.module = importlib.util.module_from_spec(spec)
		with self.modules():
			spec.loader.exec_module(self.module)

	@staticmethod
	def throw(message, error=ValidationFailedError):
		raise error(message)

	def modules(self):
		return patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"frappe.rate_limiter": SimpleNamespace(
					rate_limit=lambda **options: lambda function: function
				),
				"requests": SimpleNamespace(post=Mock(side_effect=OSError), RequestException=OSError),
			},
		)

	def export_allowed(self) -> bool:
		with self.modules():
			return self.module.feature_decision("example", "export_report")["allowed"]


class SubscriptionSplitTest(unittest.TestCase):
	def test_module_and_each_part_stay_within_the_line_limit(self):
		parts = sorted(PARTS.glob("*.py"))
		self.assertTrue(any(part.name != "__init__.py" for part in parts), "subscription_parts is missing")
		for path in (SOURCE, *parts):
			with self.subTest(path=path.name):
				lines = path.read_text(encoding="utf-8").count("\n")
				self.assertLessEqual(lines, LINE_LIMIT)

	def test_endpoints_stay_in_subscription_py_and_parts_open_none(self):
		def whitelisted(path: Path) -> set[str]:
			tree = ast.parse(path.read_text(encoding="utf-8"))
			return {
				node.name
				for node in tree.body
				if isinstance(node, ast.FunctionDef)
				and any("whitelist" in ast.unparse(decorator) for decorator in node.decorator_list)
			}

		self.assertEqual(whitelisted(SOURCE), set(ENDPOINTS))
		for part in PARTS.glob("*.py"):
			with self.subTest(part=part.name):
				self.assertEqual(whitelisted(part), set())

	def test_hook_handlers_are_defined_in_subscription_py(self):
		hooks = (PACKAGE / "hooks.py").read_text(encoding="utf-8")
		defined = {
			node.name
			for node in ast.parse(SOURCE.read_text(encoding="utf-8")).body
			if isinstance(node, ast.FunctionDef)
		}
		for name in HOOK_HANDLERS:
			with self.subTest(handler=name):
				self.assertIn(f"platform_core.subscription.{name}", hooks)
				self.assertIn(name, defined)

	def test_every_part_carries_the_spdx_header(self):
		for part in PARTS.glob("*.py"):
			with self.subTest(part=part.name):
				self.assertEqual(
					part.read_text(encoding="utf-8").splitlines()[0], "# SPDX-License-Identifier: MIT"
				)

	def test_public_names_keep_their_module(self):
		module = CompanySite("free").module
		missing = [name for name in PUBLIC_NAMES if not hasattr(module, name)]
		self.assertEqual(missing, [])
		for name in PUBLIC_NAMES:
			attribute = getattr(module, name)
			if isinstance(attribute, type) or callable(attribute):
				with self.subTest(name=name):
					self.assertEqual(attribute.__module__, module.__name__)

	def test_two_company_sites_keep_their_own_plan(self):
		pro_company = CompanySite("pro")
		free_company = CompanySite("free")

		self.assertTrue(pro_company.export_allowed())
		self.assertFalse(free_company.export_allowed())
		self.assertTrue(pro_company.export_allowed())

	def test_patched_frappe_on_the_module_reaches_the_moved_gate(self):
		pro_company = CompanySite("pro")
		free_company = CompanySite("free")

		with pro_company.modules(), patch.object(pro_company.module, "frappe", free_company.frappe):
			self.assertFalse(pro_company.module.has_feature("example", "export_report"))
		with pro_company.modules():
			self.assertTrue(pro_company.module.has_feature("example", "export_report"))

	def test_role_without_plan_right_and_guest_cannot_select_a_plan(self):
		member = CompanySite("free", user="member@example.test", roles=("Employee",))
		guest = CompanySite("free", user="Guest", roles=())

		for company in (member, guest):
			with self.subTest(user=company.frappe.session.user), company.modules():
				with self.assertRaises(PermissionDeniedError):
					company.module.select_plan("example", "pro")
		member.frappe.get_roles.assert_called_once_with("member@example.test")


if __name__ == "__main__":
	unittest.main()
