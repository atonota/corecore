# SPDX-License-Identifier: MIT
"""Membership limits of a plan and the Press payment notices.

Part of `platform_core.subscription` (CC-P505). Import the names from that module.
"""

# ruff: noqa: F821
# platform_core.subscription runs this file in its own namespace. Names that this file does not
# define or import come from subscription.py or from an earlier part in its _PARTS order.

from dataclasses import dataclass

import frappe


def membership_limit() -> int | None:
	"""The site selects its membership plan with platform_membership_app.

	Unmanaged sites keep their existing behavior. Managed sites require a writable
	plan with a non-negative integer member_limit, including during a trial.
	"""
	app = frappe.conf.get("platform_membership_app")
	if app is None or app == "":
		return None
	if isinstance(app, str) and app:
		current = plan_state(app)
		state = current["state"]
		plan = _settings().get(app, {}).get("plans", {}).get(current["plan"]) or {}
		limit = plan.get("member_limit")
		if (
			state["enabled"]
			and state["subscribed"]
			and not state["suspended"]
			and not state["read_only"]
			and type(limit) is int
			and limit >= 0
		):
			return limit
	frappe.throw(
		frappe._(
			"No active plan with a valid membership limit is available.", context="platform_core.identity"
		),
		frappe.ValidationError,
	)


# CC-39: roles that may choose the company's plan. Both belong to the site of this company only.
PLAN_ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})


def _active_member_count() -> int | None:
	"""Active memberships of this site's company, or None without a company setting.

	Another company's memberships never count.
	"""
	from platform_core.identity import site_membership

	organization = site_membership.site_organization()
	if not organization:
		return None
	return frappe.db.count(
		site_membership.MEMBERSHIP_DOCTYPE,
		{"organization": organization, "status": site_membership.ACTIVE},
	)


def member_limit_check(app: str, plan: str) -> dict:
	"""Compare the target plan's member limit with the company's active members (CC-39).

	`platform_subscriptions.<app>.plans.<plan>.max_members` holds the limit. A plan without it has no
	limit. The check only reads: it never ends a membership. Trusted server code only.
	"""
	plans = (_settings().get(app) or {}).get("plans") or {}
	rules = plans.get(plan) if isinstance(plan, str) else None
	if not isinstance(rules, dict):
		frappe.throw(frappe._("This plan is not available for this app."), frappe.ValidationError)
	limit = rules.get("max_members")
	if limit is not None and (type(limit) is not int or limit < 0):
		# A broken limit must not let a move through.
		frappe.throw(frappe._("This plan's member limit is not valid."), frappe.ValidationError)
	active = _active_member_count()
	if active is None:
		if limit is not None:
			# Without the company setting the members cannot be counted, so a limit cannot be met.
			frappe.throw(
				frappe._("The site has no company setting. Members cannot be counted."),
				frappe.ValidationError,
			)
		active = 0
	to_remove = max(0, active - limit) if limit is not None else 0
	return {
		"accepted": to_remove == 0,
		"plan": plan,
		"member_limit": limit,
		"active_members": active,
		"members_to_remove": to_remove,
	}


class PaymentNoticeRejected(frappe.PermissionError):
	"""Press did not confirm the payment notice. Nothing changes."""

	http_status_code = 401


@dataclass(frozen=True)
class SubscriptionEvent:
	"""One payment notice that Press confirmed for an app this site manages."""

	app: str
	plan: str | None
	enabled: bool


def _fetch_plan(app: str) -> tuple[str | None, bool, bool] | None:
	"""Ask Press for the app's current plan, past the cache: `(plan, subscribed, suspended)` (CC-170)."""
	snapshot = PressSubscriptionProvider()._fetch(app)
	if snapshot is None:
		return None
	return snapshot.plan, snapshot.subscribed, snapshot.suspended


class PressNoticeVerifier:
	"""Check a payment notice with Press, the provider, before anything trusts it (CC-170).

	A notice body proves nothing by itself. Press is asked through its own subscription method,
	with the app key Press placed in this site's configuration. The notice is verified only when
	Press reports the same plan and the same enabled state. Any other answer, or no answer, rejects it.
	"""

	def __init__(self, fetch_plan=None):
		self._fetch_plan = fetch_plan or _fetch_plan

	def verify(self, app, plan, enabled) -> SubscriptionEvent:
		if not isinstance(app, str) or app not in _settings():
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		if app not in frappe.get_installed_apps(_ensure_on_bench=True):
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		if (plan is not None and (not isinstance(plan, str) or not plan)) or enabled not in (0, 1):
			raise PaymentNoticeRejected(frappe._("This payment notice is not valid."))
		confirmed = self._fetch_plan(app)
		# Press answers a rejected key with no plan and a suspended state.
		if confirmed is None or (confirmed[0], confirmed[1]) != (plan, bool(enabled)):
			raise PaymentNoticeRejected(frappe._("The provider did not confirm this payment notice."))
		return SubscriptionEvent(app=app, plan=plan, enabled=bool(enabled))


class PaymentNoticeInbox:
	"""Pass each verified payment notice to the subscription as exactly one event."""

	def __init__(self, verifier: PressNoticeVerifier, apply_event):
		self._verifier = verifier
		self._apply_event = apply_event

	def receive(self, app, plan, enabled) -> SubscriptionEvent:
		event = self._verifier.verify(app, plan, enabled)
		self._apply_event(event)
		return event


def apply_subscription_event(event: SubscriptionEvent) -> None:
	"""Drop the cached plan snapshot and synchronize module workspace visibility."""
	subscription_update_hook()
