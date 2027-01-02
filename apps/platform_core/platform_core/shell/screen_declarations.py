# SPDX-License-Identifier: MIT
"""Checks of one `app_module_screens` declaration.

`ScreenDeclarationError` moved here from `shell/app_modules.py`, an old large file that may only
shrink. The manifest still imports it from there.

MOD-05 (CC-P466): a screen may name one optional capability, for example
`"capability": {"crm_contacts": ">=1.0.0,<2.0.0"}`. The module opens and runs without it. The
manifest lists the screen only while `provider_for`, the only provider selector, chooses a provider
on this site. A required capability belongs to `app_module_required_capabilities` (MOD-04).
"""

from platform_core.sdk.capabilities import provider_for

INVALID_CAPABILITY = "invalid_capability"


class ScreenDeclarationError(ValueError):
	"""A versioned screen declaration is refused. `reason` is a stable machine-readable code."""

	def __init__(self, reason: str) -> None:
		super().__init__(reason)
		self.reason = reason


def optional_capability_open(declaration: dict) -> bool:
	"""Return whether the optional capability of a screen has a provider on this site.

	A screen without `capability` is always open. A malformed capability is refused.
	"""
	capability = declaration.get("capability")
	if capability is None:
		return True
	if not isinstance(capability, dict) or len(capability) != 1:
		raise ScreenDeclarationError(INVALID_CAPABILITY)
	((action, version_range),) = capability.items()
	if not isinstance(action, str):
		raise ScreenDeclarationError(INVALID_CAPABILITY)
	try:
		return provider_for(action, version_range).available
	except ValueError as error:
		raise ScreenDeclarationError(INVALID_CAPABILITY) from error
