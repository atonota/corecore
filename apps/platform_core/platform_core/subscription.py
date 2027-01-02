"""Site-local Marketplace plan, billing-period quota and application feature decisions.

The code is split by responsibility into `subscription_parts/` (CC-P505). This module stays the
only import path. It runs each part in its own namespace, in the order of `_PARTS`, so every name,
every patch on this module and every load of this file by path behave as in the former single file.
The HTTP endpoints and the hook handlers stay in this file.
"""

# ruff: noqa: F821
# The endpoints below call names that the parts define in this module's namespace.

import re
import threading
from decimal import Decimal
from importlib.machinery import SourceFileLoader
from pathlib import Path

import frappe
from frappe.rate_limiter import rate_limit

_CENT = Decimal("0.01")

CACHE_SECONDS = 60
DEFAULT_TIMEZONE = "Europe/Istanbul"
DEFAULT_TIME_ZONE = DEFAULT_TIMEZONE
QUOTA_KEY_SECONDS = 95 * 24 * 60 * 60
_CACHE_PREFIX = "platform_core:subscription"
_GENERATION_KEY = f"{_CACHE_PREFIX}:generation"
_APPLIED_EVENT_PREFIX = f"{_CACHE_PREFIX}:applied_event"
_QUOTA_PREFIX = f"{_CACHE_PREFIX}:quota"
_QUOTA_EVENT_PREFIX = f"{_CACHE_PREFIX}:quota_event"
_CORE_MODULE_APPS = frozenset({"frappe", "platform_core"})
_SHELL_PERMISSION_VERSION_KEY = "platform_core:shell:permission_version"
_WORKSPACE_SYNC_STATE = threading.local()
_KEY_PART = re.compile(r"[^\s:]+")
# Frappe skips validation hooks for these site maintenance steps only.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"
# CC-170: same limit as the other provider notices on this site. It is not a Press figure.
NOTICE_RATE_LIMIT = 300
_START_KEYS = ("starts_at", "starts_on", "valid_from")
_END_KEYS = ("ends_at", "ends_on", "valid_until")
_CALENDAR_DAY_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
# CC-165: the site-local plan of an app that Press does not bill, keyed by app name.
ASSIGNMENTS_KEY = "platform_plan_assignments"


_PARTS = (
	"usage_records",
	"plan_source",
	"gate",
	"contract_limits",
	"refunds",
	"membership_notices",
	"workspaces",
)


class _ModuleNamespace:
	"""Give the standard source loader this module's globals as the namespace of a part."""

	def __init__(self, namespace: dict) -> None:
		self.__dict__ = namespace


def _load_parts() -> None:
	"""Run every part file of `subscription_parts/` in this module's namespace.

	A part is not imported on its own. Its classes and functions belong to this module, so their
	`__module__`, the hooks and the endpoint paths stay `platform_core.subscription`.
	"""
	folder = Path(__file__).with_name("subscription_parts")
	namespace = _ModuleNamespace(globals())
	for part in _PARTS:
		SourceFileLoader(__name__, str(folder / f"{part}.py")).exec_module(namespace)


_load_parts()


# Hook handlers stay here: hooks.py names them by this module path.
def subscription_update_hook() -> None:
	"""Invalidate the site snapshot and refresh module workspace visibility after a plan change.

	Press writes a plan change to `platform_plan_events.<app>` and clears the site cache. A newer
	event refreshes the capability snapshot at once, so an upgrade opens in the same session.
	"""
	previous = _generation()
	frappe.cache.set_value(_GENERATION_KEY, uuid4().hex)
	for app in _settings():
		frappe.cache.delete_value(_cache_key(app, previous))
	events = frappe.conf.get("platform_plan_events") or {}
	if isinstance(events, dict):
		for app, event in events.items():
			_record_plan_event(app, event)
	_sync_managed_workspaces()


def guard_document(doc, method=None, *args, **kwargs) -> None:
	"""Refuse a record write while the record type's application is not writable.

	`platform_subscriptions.<app>.doctypes` maps a record type to its feature. Deletion is not
	gated: retention jobs and personal data erasure must work in a read-only application.
	"""
	# CC-204: audit history records are append-only on every write, cancel and rename event.
	_enforce_audit_immutability(doc, method)
	if any(getattr(frappe.flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	for app, settings in _settings().items():
		if not isinstance(settings, dict):
			continue
		doctypes = settings.get("doctypes")
		feature = doctypes.get(doc.doctype) if isinstance(doctypes, dict) else None
		if not feature:
			continue
		base, plan_rules = _base_decision(app, feature, "write")
		if not base["allowed"]:
			raise frappe.PermissionError(
				frappe._("This application is read-only. Upgrade the plan to change records.")
			)
		if _plan_quota_limit(plan_rules, feature)[0]:
			quota_service().consume(app, feature)


def meta_changed(doc=None, method=None, *event_args, **event_kwargs) -> None:
	frappe.db.after_commit.add(subscription_update_hook)


def assign_free_plan() -> dict:
	"""Give each app without a plan its one free plan when the site opens (CC-165).

	`platform_subscriptions.<app>.free_plan` names the free plan. It must be a key of `plans`.
	A Press subscription key or an existing site-local assignment is never overwritten.
	"""
	assignments = dict(frappe.conf.get(ASSIGNMENTS_KEY) or {})
	added = {}
	for app, settings in _settings().items():
		free_plan = (settings or {}).get("free_plan")
		if not isinstance(free_plan, str) or free_plan not in (settings.get("plans") or {}):
			continue
		if frappe.conf.get(f"sk_{app}") or assignments.get(app):
			continue
		assignments[app] = free_plan
		added[app] = free_plan
	if added:
		from frappe.installer import update_site_config

		update_site_config(ASSIGNMENTS_KEY, assignments, validate=False)
		frappe.conf[ASSIGNMENTS_KEY] = assignments
		subscription_update_hook()
	return added


def _assigned_plan(app: str) -> str | None:
	"""Return the site-local plan only while Press has no subscription key for the app."""
	if frappe.conf.get(f"sk_{app}"):
		return None
	plan = (frappe.conf.get(ASSIGNMENTS_KEY) or {}).get(app)
	return plan if isinstance(plan, str) and plan else None


@frappe.whitelist(methods=["POST"])
def renew_subscription(app: str, period_id: str) -> None:
	"""Apply an operator-reported event. Only Press supplies the period boundaries."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to renew a subscription."))
	frappe.only_for("System Manager")
	settings = _settings().get(app) or {}
	doctype = settings.get("permission_doctype")
	if (
		not doctype
		or "period_ends_at" not in settings
		or app not in frappe.get_installed_apps(_ensure_on_bench=True)
	):
		raise frappe.PermissionError(frappe._("Renewal is unavailable for this app."))
	if not frappe.has_permission(doctype, ptype="write", print_logs=False):
		frappe.throw(frappe._("You cannot change this app's records."), frappe.PermissionError)
	_periods(app, settings).renew(period_id)
	_sync_managed_workspaces(app)


# Only the current site's plan and application flags are exposed.
@frappe.whitelist(methods=["GET"])
def feature_decision(app: str, feature: str, operation: str = "write") -> dict:
	"""Return the same application decision used by server-side feature guards."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to check feature access."))
	app_settings = _settings().get(app)
	doctype = app_settings.get("permission_doctype") if isinstance(app_settings, dict) else None
	if not doctype:
		raise frappe.PermissionError(frappe._("Feature status is unavailable for this app."))
	if not frappe.has_permission(doctype, ptype="read", print_logs=False):
		frappe.throw(frappe._("You cannot read this app's records."), frappe.PermissionError)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return _decision(app, feature, operation)


@frappe.whitelist(methods=["POST"])
def select_plan(app: str, plan: str) -> dict:
	"""Accept the company's move to `plan` only when its active members fit the plan (CC-39).

	Over the limit the call is refused and names how many memberships to end first. Nobody is removed
	automatically. The price difference is not part of this check.
	"""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to change the plan."))
	if not PLAN_ADMIN_ROLES.intersection(frappe.get_roles(frappe.session.user)):
		raise frappe.PermissionError(frappe._("Only the company administrator can change the plan."))
	check = member_limit_check(app, plan)
	if not check["accepted"]:
		frappe.throw(
			frappe._(
				"This plan allows {0} members and the company has {1} active members. "
				"End {2} membership(s) before choosing this plan."
			).format(check["member_limit"], check["active_members"], check["members_to_remove"]),
			frappe.ValidationError,
		)
	return check


# Press calls this without a session. Only a notice that Press itself confirms changes anything.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=NOTICE_RATE_LIMIT, seconds=60)
def payment_notice(app=None, plan=None, enabled=None) -> dict:
	"""Receive one payment notice for an app of this site and check its source with Press."""
	inbox = PaymentNoticeInbox(PressNoticeVerifier(), apply_subscription_event)
	inbox.receive(app, plan, enabled)
	return {"accepted": True}
