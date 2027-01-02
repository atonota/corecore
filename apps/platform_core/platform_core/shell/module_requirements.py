# SPDX-License-Identifier: MIT
"""MOD-04 (CC-P465): a module declares the capabilities it needs before it opens.

A module lists the actions it cannot work without in its `app_module_required_capabilities` hook:

	app_module_required_capabilities = {"sign_document": ">=1.2.0,<2.0.0"}

Before a site opens the module, each required action needs a provider chosen by
`platform_core.sdk.capabilities.provider_for`, the only provider selector. Otherwise the module
stays closed and the response names every missing capability with its reason.
An optional capability is not declared here. The module asks `provider_for` when it runs.
Frappe `required_apps` stays an install requirement and is not read here.
"""

import frappe

from platform_core.sdk import Registry
from platform_core.sdk.capabilities import choose_provider, provider_for

HOOK = "app_module_required_capabilities"
INVALID_REQUIREMENT = "invalid_requirement"


class ModuleCapabilityError(frappe.ValidationError):
	"""A required capability of the module has no provider on this site."""

	http_status_code = 422


def required_capabilities(app: str) -> dict[str, object]:
	"""Return the action and version range of each capability the module requires."""
	import frappe  # the site's current framework module, read on each call like `provider_for`

	declared = frappe.get_hooks(HOOK, app_name=app)
	if not isinstance(declared, dict):
		return {}
	# Frappe merges a dict hook value into a list. The last declaration counts.
	return {
		action: (ranges[-1] if ranges else None) if isinstance(ranges, list) else ranges
		for action, ranges in declared.items()
	}


def missing_capabilities(app: str) -> list[dict[str, object]]:
	"""Return each required capability that no provider on this site can serve, with its reason."""
	missing = []
	for action, version_range in required_capabilities(app).items():
		try:
			reason = provider_for(action, version_range).reason
		except ValueError:
			reason = INVALID_REQUIREMENT
		if reason is not None:
			version = version_range if isinstance(version_range, str) else None
			missing.append({"capability": action, "version": version, "reason": reason})
	return missing


class _RegistryWithout:
	"""The site's provider catalogue as it would be once `app` closes. Nothing is written."""

	def __init__(self, registry: Registry, app: str) -> None:
		self._registry = registry
		self._app = app

	def catalog(self) -> tuple:
		return tuple(entry for entry in self._registry.catalog() if entry.app != self._app)


def dependent_capabilities(app: str, open_apps: set[str]) -> list[dict[str, object]]:
	"""MOD-07: list what other open modules require from `app` and lose when it closes. Read only."""
	import frappe

	required = {consumer: required_capabilities(consumer) for consumer in sorted(open_apps - {app})}
	if not any(required.values()):
		return []
	registry = Registry.current()
	without = _RegistryWithout(registry, app)
	settings = frappe.conf.get("sdk_providers")  # capabilities.SETTING
	dependents = []
	for consumer, capabilities in required.items():
		for action, version_range in capabilities.items():
			setting = settings.get(action) if isinstance(settings, dict) else None
			try:
				before = choose_provider(registry, action, version_range, setting)
				after = choose_provider(without, action, version_range, setting)
			except ValueError:
				continue
			if before.provider is None or before.provider.app != app or after.provider is not None:
				continue
			dependents.append({"module": consumer, "capability": action, "version": version_range,
				"provider": before.module, "reason": after.reason})
	return dependents


def require_capabilities(app: str) -> None:
	"""Refuse to open a module whose required capability has no provider. Nothing is written."""
	import frappe

	missing = missing_capabilities(app)
	if not missing:
		return
	frappe.local.response["module_capability_error"] = {
		"code": ModuleCapabilityError.__name__,
		"module": app,
		"missing": [row["capability"] for row in missing],
		"details": missing,
	}
	frappe.throw(
		frappe._(
			"This module needs a capability that no open app on this site provides.",
			context="platform_core.module_requirements",
		),
		ModuleCapabilityError,
	)
