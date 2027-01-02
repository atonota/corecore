# SPDX-License-Identifier: MIT
"""CC-P710 (Utopia HYB-MKT02): Frappe Email Campaign adapter, CC-P640 hook binding and mkt02 profile."""

from __future__ import annotations

import json

from platform_core.sdk import SDK_VERSION
from platform_core.sdk import frappe_repository as profile_check
from platform_core.sdk.campaign_transition import (
	CampaignTransitionPermissionError,
	ConversionSignal,
	JourneySnapshot,
	TenantScopeError,
	TransitionOutcome,
	TransitionRule,
	apply_conversion_transition,
	suggest_next_campaign,
)

TRIAL_ID = "mkt02"
PERMITTED_ROLE = "MKT02 Campaign Manager"
UNPERMITTED_ROLE = "MKT02 Campaign Viewer"
UPSTREAM_LICENSES = frozenset(
	{"mit", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later", "gnu general public license (v3)", "apache-2.0", "bsd-3-clause"}
)
SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["next_campaign", "reason"],
	"properties": {"next_campaign": {"type": "string", "maxLength": 140}, "reason": {"type": "string", "maxLength": 500}},
}


class IncompatibleTrialProfileError(ValueError):
	"""Installed app version or licence is outside the supported mkt02 trial range."""


class ProductionTrialRefusedError(RuntimeError):
	"""The mkt02 trial profile is refused on production sites."""


def verify_mkt02_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict[str, object]:
	"""Verify installed Frappe, optional ERPNext and SDK versions, ranges and open-source licences."""
	runtime = profile_check._frappe(frappe_module)
	frappe_version = getattr(runtime, "__version__", None)
	installed = tuple(runtime.get_installed_apps() or ()) if hasattr(runtime, "get_installed_apps") else ("frappe", "platform_core")
	core_ok = all(
		isinstance((lic := profile_check._declared_license(runtime, app)), str) and lic.lower() in profile_check.ACCEPTED_LICENSES
		for app in ("frappe", "platform_core")
	)
	erpnext_version, erpnext_license, erpnext_ok = None, None, True
	if "erpnext" in installed:
		try:
			erpnext_version = runtime.get_attr("erpnext.__version__")
		except Exception:
			erpnext_version = None
		erpnext_license = profile_check._declared_license(runtime, "erpnext")
		erpnext_ok = (
			profile_check._version_in_range(erpnext_version, profile_check.FRAPPE_RANGE)
			and isinstance(erpnext_license, str)
			and erpnext_license.lower() in UPSTREAM_LICENSES
		)
	compatible = (
		profile_check._version_in_range(frappe_version, profile_check.FRAPPE_RANGE)
		and profile_check._version_in_range(SDK_VERSION, profile_check.SDK_RANGE)
		and core_ok
		and erpnext_ok
	)
	report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_version,
		"frappe_range": profile_check.FRAPPE_RANGE,
		"erpnext_version": erpnext_version,
		"erpnext_range": profile_check.FRAPPE_RANGE,
		"erpnext_license": erpnext_license,
		"sdk_version": SDK_VERSION,
		"sdk_range": profile_check.SDK_RANGE,
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError("mkt02 trial profile requires compatible v16 packages and open licences.")
	return report


def ensure_mkt02_trial_profile(frappe_module=None) -> dict[str, object]:
	"""Refuse production sites and verify version, range and licence compatibility for mkt02."""
	runtime = profile_check._frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("mkt02 trial profile cannot be installed on a production site.")
	return verify_mkt02_trial_profile(runtime, ensure_compatible=True)


class FrappeEmailCampaignPort:
	"""Small adapter over ERPNext Email Campaign and Frappe Email Unsubscribe without a new engine."""

	def __init__(self, frappe_module=None) -> None:
		self._runtime = profile_check._frappe(frappe_module)

	def authorize(self, tenant_id: str, *, creates_journey: bool) -> None:
		active_site = getattr(getattr(self._runtime, "local", None), "site", None)
		if not active_site or tenant_id != active_site:
			raise TenantScopeError("Tenant does not match the active Frappe site.")
		checks = [("Email Campaign", "read"), ("Email Campaign", "write"), ("Email Unsubscribe", "create")]
		if creates_journey:
			checks.append(("Email Campaign", "create"))
		if not all(self._runtime.has_permission(doctype, action) for doctype, action in checks):
			raise CampaignTransitionPermissionError("Missing permission for campaign transition.")

	def journeys_for(self, _tenant_id: str, campaign_name: str, recipient_type: str, recipient: str) -> list[JourneySnapshot]:
		rows = self._runtime.get_list(
			"Email Campaign",
			filters={"campaign_name": campaign_name, "email_campaign_for": recipient_type, "recipient": recipient},
			fields=["name", "campaign_name", "email_campaign_for", "recipient", "status"],
		)
		return [
			JourneySnapshot(str(row["name"]), str(row["campaign_name"]), str(row["email_campaign_for"]), str(row["recipient"]), str(row.get("status") or ""))
			for row in rows
		]

	def stop_journey(self, _tenant_id: str, journey_name: str) -> None:
		journey_doc = self._runtime.get_doc("Email Campaign", journey_name)
		journey_doc.check_permission("read")
		recipient_doc = self._runtime.get_doc(str(journey_doc.get("email_campaign_for")), str(journey_doc.get("recipient")))
		recipient_doc.check_permission("read")
		email_address = str(recipient_doc.get("email_id") or "").strip()
		existing = self._runtime.get_list(
			"Email Unsubscribe",
			filters={"email": email_address, "reference_doctype": "Email Campaign", "reference_name": journey_name},
			pluck="name",
		)
		if not existing:
			# Uses ERPNext's built-in `Email Unsubscribe.after_insert` -> `unsubscribe_recipient`.
			self._runtime.get_doc(
				{"doctype": "Email Unsubscribe", "email": email_address, "reference_doctype": "Email Campaign", "reference_name": journey_name}
			).insert()

	def start_journey(self, _tenant_id: str, campaign_name: str, recipient_type: str, recipient: str, start_date: str) -> str:
		created = self._runtime.get_doc(
			{"doctype": "Email Campaign", "campaign_name": campaign_name, "email_campaign_for": recipient_type, "recipient": recipient, "start_date": start_date}
		).insert()
		return str(created.name)


class ModelGatewayCampaignAdvisor:
	"""AI contract adapter calling the shared model gateway without direct provider SDKs."""

	def __init__(self, route: str, runtime) -> None:
		self._route, self._runtime = route, runtime

	def propose_next_campaign(self, source_campaign: str, choices: tuple[str, ...], summary: str) -> dict[str, str]:
		from platform_core.model_gateway import api

		if not self._runtime.has_permission("Campaign", "read"):
			raise CampaignTransitionPermissionError("Missing read permission on Campaign.")
		messages = [
			{"role": "system", "content": "Pick one follow-up campaign from the allowed choices."},
			{"role": "user", "content": json.dumps({"source_campaign": source_campaign, "choices": list(choices), "summary": summary})},
		]
		return json.loads(api.complete(self._route, messages, schema=SUGGESTION_SCHEMA, limit=256)["text"])


def handle_conversion_event(
	event,
	rule: TransitionRule,
	*,
	frappe_module=None,
	start_date: str | None = None,
	seen_events: set[tuple[str, str, str]] | None = None,
) -> TransitionOutcome:
	"""CC-P640 `module_event_listeners` handler stopping further campaign sends on one conversion event."""
	runtime = profile_check._frappe(frappe_module)
	doctype, record_name = str(event.payload["doctype"]), str(event.payload["name"])
	denied_type = getattr(runtime, "PermissionError", PermissionError)
	try:
		conversion_doc = runtime.get_doc(doctype, record_name)
		conversion_doc.check_permission("read")
	except denied_type as denied:
		raise CampaignTransitionPermissionError("Missing read permission on conversion record.") from denied
	converted = bool(conversion_doc.get("converted")) or str(conversion_doc.get("status") or "") == "Converted"
	signal = ConversionSignal(
		tenant_id=str(runtime.local.site),
		event_key=f"{event.key}:{doctype}:{record_name}",
		recipient_type=str(conversion_doc.get("recipient_type") or rule.recipient_type),
		recipient=str(conversion_doc.get("recipient") or ""),
		converted=converted,
		start_date=str(start_date or runtime.utils.today()),
	)
	return apply_conversion_transition(signal, rule, port=FrappeEmailCampaignPort(runtime), seen_events=seen_events)


def suggest_transition_campaign(
	source_campaign: str, choices: list[str], summary: str, *, route: str = "campaign_transition", frappe_module=None
) -> dict[str, object]:
	"""Suggest a follow-up campaign via the model gateway; writes nothing and requires human approval."""
	runtime = profile_check._frappe(frappe_module)
	if not runtime.has_permission("Campaign", "read"):
		raise CampaignTransitionPermissionError("Missing read permission on Campaign.")
	proposal = suggest_next_campaign(source_campaign, choices, summary, advisor=ModelGatewayCampaignAdvisor(route, runtime))
	return {**proposal, "site": str(runtime.local.site)}
