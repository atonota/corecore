"""Site-local Marketplace plan and application feature decisions."""

import threading
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from hashlib import sha256
from time import time
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
import requests

_CENT = Decimal("0.01")

CACHE_SECONDS = 60
_CACHE_PREFIX = "platform_core:subscription"
_GENERATION_KEY = f"{_CACHE_PREFIX}:generation"
_APPLIED_EVENT_PREFIX = f"{_CACHE_PREFIX}:applied_event"
# Frappe skips validation hooks for these site maintenance steps only.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_PRESS_METHOD = "/api/method/press.api.developer.marketplace.get_subscription_info"


def _settings() -> dict:
	return frappe.conf.get("platform_subscriptions", {})


def _generation() -> str:
	return frappe.cache.get_value(_GENERATION_KEY, use_local_cache=False) or "initial"


def _cache_key(app: str, generation: str) -> str:
	return f"{_CACHE_PREFIX}:{generation}:{app}"


def subscription_update_hook() -> None:
	"""Invalidate the site snapshot after a trusted subscription/configuration change.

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
			apply_plan_event(app, event)


def _event_version(event) -> tuple[str, int] | None:
	if not isinstance(event, dict):
		return None
	plan = event.get("plan")
	version = event.get("version")
	if not isinstance(plan, str) or not plan or type(version) is not int or version < 1:
		return None
	return plan, version


def apply_plan_event(app: str, event) -> bool:
	"""Apply a trusted Press plan event when its version is newer than the applied one.

	An older or repeated event changes nothing, so a delayed event cannot roll the plan back.
	Trusted server code only. Press is still read again when the snapshot expires.
	"""
	parsed = _event_version(event)
	if parsed is None or app not in _settings():
		return False
	plan, version = parsed
	key = f"{_APPLIED_EVENT_PREFIX}:{app}"
	applied = frappe.cache.get_value(key, use_local_cache=False)
	if isinstance(applied, dict) and type(applied.get("version")) is int and version <= applied["version"]:
		return False
	frappe.cache.set_value(key, {"plan": plan, "version": version})
	frappe.cache.set_value(_cache_key(app, _generation()), (plan, True, False), expires_in_sec=CACHE_SECONDS)
	return True


def applied_plan_version(app: str) -> int | None:
	"""Return the version of the last plan event applied for this site and app."""
	applied = frappe.cache.get_value(f"{_APPLIED_EVENT_PREFIX}:{app}", use_local_cache=False)
	return applied.get("version") if isinstance(applied, dict) else None


def meta_changed(doc=None, method=None, *event_args, **event_kwargs) -> None:
	frappe.db.after_commit.add(subscription_update_hook)


def _press_info(app: str) -> dict | None:
	base = frappe.conf.get("press_subscription_url")
	secret = frappe.conf.get(f"sk_{app}")
	if not base or not secret:
		return None

	try:
		url = urlsplit(base)
		if url.scheme != "https" or not url.hostname or url.username or url.password:
			return None
		if url.query or url.fragment or url.path not in {"", "/"}:
			return None
		response = requests.post(
			base.rstrip("/") + _PRESS_METHOD,
			json={"secret_key": secret},
			timeout=3,
			allow_redirects=False,
		)
		if response.status_code == 401:
			# Press accepts the subscription key only while its Subscription is enabled.
			return {"enabled": 0, "plan": None}
		if response.status_code != 200:
			return None
		payload = response.json()
	except (requests.RequestException, ValueError):
		return None

	subscription_info = payload.get("message") if isinstance(payload, dict) else None
	if not isinstance(subscription_info, dict):
		return None
	# Marketplace subscriptions may omit site. In that case Press identifies the
	# tenant through the app-specific key it placed in this site's configuration.
	if (
		subscription_info.get("site") not in (None, "", frappe.local.site)
		or subscription_info.get("document_name") != app
	):
		return None
	plan = subscription_info.get("plan")
	enabled = subscription_info.get("enabled")
	if not isinstance(plan, str) or not plan or enabled not in (0, 1):
		return None
	return subscription_info


def _fetch_plan(app: str) -> tuple[str | None, bool, bool] | None:
	subscription_info = _press_info(app)
	if subscription_info is None:
		return None
	return subscription_info["plan"], bool(subscription_info["enabled"]), not subscription_info["enabled"]


_PERIOD = "PLT Subscription Period"


class _SubscriptionPeriods:
	"""Store immutable Press periods in this site's database. Times are Unix seconds."""

	def __init__(self, app, settings, db, get_doc, provider):
		self.app = app
		self.initial_end = settings["period_ends_at"]
		self.db = db
		self.get_doc = get_doc
		self.provider = provider
		self.key = sha256(f"{app}:{self.initial_end}".encode()).hexdigest()

	def end(self):
		if type(self.initial_end) is not int or self.initial_end <= 0:
			return 0
		return (
			self.db.get_value(
				_PERIOD, {"subscription_key": self.key}, "period_end", order_by="period_end desc"
			)
			or self.initial_end
		)

	def renew(self, period_id):
		if not isinstance(period_id, str) or not period_id.strip() or len(period_id) > 140:
			return
		subscription_info = self.provider(self.app)
		if (
			not subscription_info
			or not subscription_info["enabled"]
			or subscription_info.get("period_id") != period_id
		):
			return
		start, end = subscription_info.get("period_start"), subscription_info.get("period_end")
		if type(start) is not int or type(end) is not int or not 0 < start < end <= 253402300799:
			return
		if start != self.end():
			return
		name = sha256(f"{self.key}:{period_id}".encode()).hexdigest()
		if self.db.get_value(_PERIOD, name, "name"):
			return
		# The primary key also handles two deliveries racing past the read.
		self.get_doc(
			{
				"doctype": _PERIOD,
				"name": name,
				"subscription_key": self.key,
				"period_id": period_id,
				"period_end": end,
			}
		).db_insert(ignore_if_duplicate=True)


def _periods(app, settings):
	return _SubscriptionPeriods(app, settings, frappe.db, frappe.get_doc, _press_info)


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


def _plan_snapshot(app: str) -> tuple[str | None, bool, bool]:
	generation = _generation()
	key = _cache_key(app, generation)
	snapshot = frappe.cache.get_value(key, expires=True, use_local_cache=False)
	if snapshot is None:
		snapshot = _fetch_plan(app)
		if _generation() != generation:
			# A fetch crossing an invalidation cannot grant access.
			return None, False, False
		ttl = CACHE_SECONDS if snapshot is not None else 5
		snapshot = snapshot or (None, False, False)
		frappe.cache.set_value(key, snapshot, expires_in_sec=ttl)
	return snapshot


def _trial_ended(app: str, settings: dict, plan: str | None) -> bool:
	trial_plan = settings.get("trial_plan")
	if trial_plan and plan and plan != trial_plan:
		return False
	deadline = settings.get("trial_ends_at")
	if deadline is not None:
		return type(deadline) not in (int, float) or not time() < deadline

	# Press writes this shared config entry for prepaid trials. Bind it to the app.
	subscription = frappe.conf.get("subscription") or {}
	secret = frappe.conf.get(f"sk_{app}")
	expiry = subscription.get("expiry")
	if not secret or subscription.get("secret_key") != secret or expiry is None:
		return False
	try:
		expiry_time = datetime.fromisoformat(expiry)
		if expiry_time.tzinfo is None:
			expiry_time = expiry_time.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone()))
		return time() >= expiry_time.timestamp()
	except (TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
		return True


def _capabilities(plan_rules) -> frozenset[str]:
	"""Read the plan's capability codes. Only a list of non-empty strings counts.

	A text value would match by substring ("report_export" in "report_export_old"), so any other
	shape grants no capability.
	"""
	features = plan_rules.get("features") if isinstance(plan_rules, dict) else None
	if not isinstance(features, (list, tuple)):
		return frozenset()
	return frozenset(code for code in features if isinstance(code, str) and code)


def _decision(app: str, feature: str, operation: str) -> dict:
	settings = _settings().get(app)
	installed = app in frappe.get_installed_apps(_ensure_on_bench=True)
	managed = settings is not None and installed
	plan, subscribed, suspended = _plan_snapshot(app) if managed else (None, False, False)
	settings = settings or {}
	enabled = managed and settings.get("enabled") is True
	plan_rules = settings.get("plans", {}).get(plan)
	if managed and subscribed and "period_ends_at" in settings and time() >= _periods(app, settings).end():
		subscribed = False
	trial_ended = managed and _trial_ended(app, settings, plan)
	read_only = bool(managed and (trial_ended or (plan_rules and plan_rules.get("read_only"))))
	# A cached plan cannot grant access after suspension or a rejected subscription key.
	entitled = bool(enabled and subscribed and feature in _capabilities(plan_rules))

	# Export still needs the application's ordinary session and record checks.
	operations = {
		"read": entitled,
		"write": entitled and not read_only,
		"export": managed,
	}
	read_only_reason = None
	if managed and suspended:
		read_only_reason = "suspended"
	elif trial_ended:
		read_only_reason = "trial_ended"
	elif read_only:
		read_only_reason = "plan"

	return {
		"allowed": operations.get(operation, False),
		"operations": operations,
		"read_only_reason": read_only_reason,
		"plan": plan,
		"state": {
			"installed": installed,
			"subscribed": subscribed,
			"enabled": enabled,
			"suspended": suspended,
			"read_only": read_only,
		},
	}


def has_feature(app: str, feature: str, *, operation: str = "write") -> bool:
	"""Check the application gate. This is independent of record permissions."""
	return _decision(app, feature, operation)["allowed"]


def require_feature(app: str, feature: str, *, operation: str = "write"):
	"""Apply the gate to a server action before running its existing handler."""

	def decorate(function):
		@wraps(function)
		def guarded(*args, **kwargs):
			if not has_feature(app, feature, operation=operation):
				raise frappe.PermissionError(frappe._("This feature is unavailable for this action."))
			return function(*args, **kwargs)

		return guarded

	return decorate


def guard_document(doc, method=None, *args, **kwargs) -> None:
	"""Refuse a record write while the record type's application is not writable.

	`platform_subscriptions.<app>.doctypes` maps a record type to its feature. Deletion is not
	gated: retention jobs and personal data erasure must work in a read-only application.
	"""
	if any(getattr(frappe.flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	for app, settings in _settings().items():
		feature = (settings.get("doctypes") or {}).get(doc.doctype)
		if feature and not has_feature(app, feature):
			raise frappe.PermissionError(
				frappe._("This application is read-only. Upgrade the plan to change records.")
			)


def require_export(doctype: str) -> None:
	"""Refuse a list export when the plan lacks the export capability of the record type (CC-166).

	`platform_subscriptions.<app>.exports` maps a record type to its capability code. A record type
	without such a rule is not gated here. Record rules stay with the export itself (G-70).
	An export is a read, so a read-only plan that holds the capability may still export.
	"""
	for app, settings in _settings().items():
		exports = settings.get("exports") if isinstance(settings, dict) else None
		capability = exports.get(doctype) if isinstance(exports, dict) else None
		if capability is None:
			continue
		if not isinstance(capability, str) or not has_feature(app, capability, operation="read"):
			raise frappe.PermissionError(frappe._("Your plan does not include this export."))


# Only the current site's plan and application flags are exposed.
@frappe.whitelist(methods=["GET"])
def feature_decision(app: str, feature: str, operation: str = "write") -> dict:
	"""Return the same application decision used by server-side feature guards."""
	if frappe.session.user in (None, "", "Guest"):
		raise frappe.PermissionError(frappe._("Log in to check feature access."))
	doctype = (_settings().get(app) or {}).get("permission_doctype")
	if not doctype:
		raise frappe.PermissionError(frappe._("Feature status is unavailable for this app."))
	if not frappe.has_permission(doctype, ptype="read", print_logs=False):
		frappe.throw(frappe._("You cannot read this app's records."), frappe.PermissionError)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return _decision(app, feature, operation)


def plan_state(app: str) -> dict:
	"""Return the site's plan and the five app states without a feature check (G-92).

	Trusted server code only. It applies no session or record permission.
	"""
	decision = _decision(app, "", "read")
	return {"plan": decision["plan"], "state": decision["state"]}


class UnknownPaymentError(ValueError):
	"""The refund names no original subscription payment of this book (CC-171)."""


class RefundExceedsRemainingError(ValueError):
	"""The refund is larger than what is left of the original payment (CC-171)."""


def _exact_amount(raw, *, allow_zero: bool = False) -> Decimal:
	"""Read an amount as an exact Decimal with at most two fraction digits.

	A float or a bool is refused: 0.1 has no exact binary value, and True is not money.
	"""
	if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
		raise ValueError("an amount must be decimal text, an integer or a Decimal")
	try:
		amount = Decimal(raw.strip() if isinstance(raw, str) else raw)
	except InvalidOperation:
		raise ValueError("an amount must be a decimal number") from None
	if not amount.is_finite():
		raise ValueError("an amount must be a finite number")
	if amount != amount.quantize(_CENT):
		raise ValueError("an amount has at most two fraction digits")
	if amount < 0 or (amount == 0 and not allow_zero):
		raise ValueError("an amount must be positive")
	return amount.quantize(_CENT)


class SubscriptionRefunds:
	"""Refunds of subscription payments, each bound to its original payment number (CC-171).

	`payments` maps an original payment number to its paid amount. The caller loads it from
	the trusted payment source, for example the Press payment record. `refunds` keeps the
	refunded amounts by payment number; it defaults to an in-memory book for one process.
	The book only tracks what is left to refund. Sales and accounting entries stay with the
	accounting add-on. A refund never takes the remaining amount below zero.
	"""

	def __init__(
		self,
		payments: Mapping[str, object],
		refunds: dict[str, list[Decimal]] | None = None,
	) -> None:
		self._paid = {
			str(number): _exact_amount(amount, allow_zero=True) for number, amount in payments.items()
		}
		self._refunds = refunds if refunds is not None else {}
		# The remaining check and the write are one step inside this process.
		self._lock = threading.RLock()

	def _paid_amount(self, payment_number: str) -> Decimal:
		paid = self._paid.get(payment_number) if isinstance(payment_number, str) else None
		if paid is None:
			raise UnknownPaymentError("the refund must name a known original payment number")
		return paid

	def remaining(self, payment_number: str) -> Decimal:
		"""Original amount minus every recorded refund of that payment."""
		paid = self._paid_amount(payment_number)
		with self._lock:
			return paid - sum(self._refunds.get(payment_number, ()), Decimal("0.00"))

	def refund(self, payment_number: str, amount) -> dict[str, str]:
		"""Record a refund on its original payment and return the exact remaining amount."""
		refund_amount = _exact_amount(amount)
		with self._lock:
			left = self.remaining(payment_number)
			if refund_amount > left:
				raise RefundExceedsRemainingError(
					f"the refund is larger than the remaining amount {left:.2f}"
				)
			self._refunds.setdefault(payment_number, []).append(refund_amount)
			return {
				"payment_number": payment_number,
				"refunded": f"{refund_amount:.2f}",
				"remaining": f"{left - refund_amount:.2f}",
			}
