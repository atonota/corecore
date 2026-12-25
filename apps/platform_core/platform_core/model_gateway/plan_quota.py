# SPDX-License-Identifier: MIT
"""Plan-based monthly AI message and token quota of the tenant site (G-92).

The plan's limits are the project owner's values. The site configuration carries them next to the
plan's features. This module only measures the site's use and applies the limits.

- `platform_ai_quota_app` names the app in `platform_subscriptions` whose plan pays for AI use.
- `platform_subscriptions.<app>.plans.<plan>.ai_quota` holds `monthly_messages` and `monthly_tokens`.

A site without `platform_ai_quota_app` has no plan quota. Once the key is set, AI use needs an
active plan with a valid quota. Credit top-up and Press usage records are not part of this module.
"""

from typing import TypedDict

import frappe
from frappe.utils import now_datetime

from platform_core import subscription
from platform_core.model_gateway import ledger, policy
from platform_core.model_gateway.policy import Denied

CONFIG_KEY = "platform_ai_quota_app"
CONTEXT = "platform_core.model_gateway"
LIMIT_FIELDS = ("monthly_messages", "monthly_tokens")


class Usage(TypedDict):
	messages: int
	tokens: int
	usage_unknown: int


class QuotaStatus(TypedDict):
	applies: bool
	active: bool
	plan: str | None
	period_start: str
	as_of: str
	monthly_messages: int | None
	monthly_tokens: int | None
	used_messages: int
	used_tokens: int
	usage_unknown: int
	remaining_messages: int | None
	remaining_tokens: int | None
	exceeded: bool


def _quota_app() -> tuple[bool, str | None]:
	"""Return whether a plan quota applies and the app that carries it."""
	app = frappe.conf.get(CONFIG_KEY)
	if app is None or app == "":
		return False, None
	# A malformed setting still applies the quota. It then finds no plan and denies AI use.
	return True, app if isinstance(app, str) else None


def applies() -> bool:
	return _quota_app()[0]


def _limits(quota) -> dict | None:
	if not isinstance(quota, dict):
		return None
	limits = {field: quota.get(field) for field in LIMIT_FIELDS}
	if any(type(limit) is not int or limit < 0 for limit in limits.values()):
		return None
	return limits


def _plan(app: str | None) -> tuple[str | None, dict | None]:
	"""Return the plan and its limits. The limits are None while the plan cannot pay for AI use."""
	if app is None:
		return None, None
	snapshot = subscription.plan_state(app)
	plan, state = snapshot["plan"], snapshot["state"]
	if not (state["installed"] and state["subscribed"] and state["enabled"]):
		return plan, None
	if state["suspended"] or state["read_only"]:
		return plan, None
	resolve_quota = getattr(subscription, "effective_quota", None)
	if callable(resolve_quota):
		return plan, _limits(resolve_quota(app, "ai_quota"))
	settings = (frappe.conf.get("platform_subscriptions") or {}).get(app)
	plans = settings.get("plans") if isinstance(settings, dict) else None
	rules = plans.get(plan) if isinstance(plans, dict) and isinstance(plan, str) else None
	return plan, _limits(rules.get("ai_quota")) if isinstance(rules, dict) else None


def _month_start(moment):
	return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_usage(start) -> Usage:
	"""Count this site's model calls since `start` that a provider may have billed.

	Each such call is one message. A settled call adds its reported tokens. An open call adds its
	reserved tokens. A call with neither is counted in `usage_unknown`.
	"""
	usage: Usage = {"messages": 0, "tokens": 0, "usage_unknown": 0}
	records = ledger._usage({"attempted_at": [">=", start], "result": ["in", ledger.POTENTIALLY_BILLED]})
	for attempt in records:
		usage["messages"] += 1
		if attempt.usage_known:
			usage["tokens"] += attempt.input_tokens + attempt.output_tokens
		elif attempt.reserved_tokens:
			usage["tokens"] += attempt.reserved_tokens
		else:
			usage["usage_unknown"] += 1
	return usage


def reserve(tokens: int) -> None:
	"""Deny a model call that the site's plan cannot cover.

	The gateway calls this under the site's plan lock, before it writes the usage record.
	"""
	in_force, app = _quota_app()
	if not in_force:
		return
	_plan_name, limits = _plan(app)
	if limits is None:
		raise frappe.PermissionError(
			frappe._("The plan of this site does not include AI use.", context=CONTEXT)
		)
	used = month_usage(_month_start(now_datetime()))
	if used["messages"] >= limits["monthly_messages"] or used["tokens"] + tokens > limits["monthly_tokens"]:
		raise Denied(429, "quota_exceeded")


def status() -> QuotaStatus:
	"""Return the site's plan quota and its use this month. AI Manager or System Manager only."""
	policy.require_user(managers_only=True)
	in_force, app = _quota_app()
	plan, limits = _plan(app) if in_force else (None, None)
	cutoff = now_datetime()
	start = _month_start(cutoff)
	used = month_usage(start)
	remaining = (
		{field: max(0, limits[f"monthly_{field}"] - used[field]) for field in ("messages", "tokens")}
		if limits
		else None
	)
	return {
		"applies": in_force,
		"active": not in_force or limits is not None,
		"plan": plan,
		"period_start": start.isoformat(),
		"as_of": cutoff.isoformat(),
		"monthly_messages": limits["monthly_messages"] if limits else None,
		"monthly_tokens": limits["monthly_tokens"] if limits else None,
		"used_messages": used["messages"],
		"used_tokens": used["tokens"],
		"usage_unknown": used["usage_unknown"],
		"remaining_messages": remaining["messages"] if remaining else None,
		"remaining_tokens": remaining["tokens"] if remaining else None,
		"exceeded": bool(remaining and 0 in remaining.values()),
	}
