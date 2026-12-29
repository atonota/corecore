# SPDX-License-Identifier: MIT
"""CC-P664: choose the provider of an application capability from the module manifest.

A provider app declares its modules in the existing `sdk_modules` hook with a version and the
actions it offers. A feature asks for one action and a version range, for example
`provider_for("sign_document", ">=1.2.0,<2.0.0")`. The choice reads only `Registry.current()`,
so only apps that are installed and enabled on this site count. No other registry store exists
and the core needs no provider app.

When two or more providers qualify, the company's site setting decides:

	"sdk_providers": {"sign_document": "acme_sign.signer"}

When no provider can be chosen the feature stays closed. The choice carries a machine reason and
never falls back to another provider silently.
"""

import re
from dataclasses import dataclass

from platform_core.sdk import Extension, Registry

SETTING = "sdk_providers"

NO_PROVIDER = "no_provider"
NO_COMPATIBLE_VERSION = "no_compatible_version"
PROVIDER_NOT_CHOSEN = "provider_not_chosen"
CHOSEN_PROVIDER_UNAVAILABLE = "chosen_provider_unavailable"

_VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"
_CLAUSE = re.compile(rf"\s*(>=|<=|==|!=|>|<)\s*({_VERSION})\s*")
_COMPARE = {
	">=": lambda left, right: left >= right,
	"<=": lambda left, right: left <= right,
	"==": lambda left, right: left == right,
	"!=": lambda left, right: left != right,
	">": lambda left, right: left > right,
	"<": lambda left, right: left < right,
}


class ProviderUnavailableError(LookupError):
	"""The feature is closed because no provider of its action can be chosen."""

	def __init__(self, action: str, reason: str) -> None:
		super().__init__(f"{action}: {reason}")
		self.action = action
		self.reason = reason


@dataclass(frozen=True, slots=True)
class ProviderChoice:
	action: str
	provider: Extension | None
	reason: str | None = None

	@property
	def available(self) -> bool:
		return self.provider is not None

	@property
	def module(self) -> str | None:
		"""Registry key of the chosen module, for `Registry.check_permission`."""
		return f"{self.provider.app}.{self.provider.name}" if self.provider else None

	def require(self) -> Extension:
		"""Return the provider or raise ProviderUnavailableError with the reason."""
		if self.provider is None:
			raise ProviderUnavailableError(self.action, self.reason or NO_PROVIDER)
		return self.provider


def _parts(version: str) -> tuple[int, ...]:
	return tuple(int(part) for part in version.split("."))


def parse_range(version_range: str) -> tuple[tuple[str, tuple[int, ...]], ...]:
	"""Parse a range such as `>=1.2.0,<2.0.0`. An empty or unknown range raises ValueError."""
	if not isinstance(version_range, str) or not version_range.strip():
		raise ValueError("A provider version range is required.")
	clauses = []
	for clause in version_range.split(","):
		matched = _CLAUSE.fullmatch(clause)
		if not matched:
			raise ValueError(f"Invalid provider version range: {version_range}")
		clauses.append((matched.group(1), _parts(matched.group(2))))
	return tuple(clauses)


def _in_range(version: str, clauses) -> bool:
	current = _parts(version)
	return all(_COMPARE[operator](current, bound) for operator, bound in clauses)


def choose_provider(registry: Registry, action: str, version_range: str, setting: object = None) -> ProviderChoice:
	"""Choose one provider of `action` in `version_range` from the registry catalogue."""
	clauses = parse_range(version_range)
	offering = [entry for entry in registry.catalog() if action in entry.actions]
	compatible = [entry for entry in offering if _in_range(entry.version, clauses)]
	if not compatible:
		return ProviderChoice(action, None, NO_COMPATIBLE_VERSION if offering else NO_PROVIDER)
	if setting is not None:
		for entry in compatible:
			if f"{entry.app}.{entry.name}" == setting:
				return ProviderChoice(action, entry)
		return ProviderChoice(action, None, CHOSEN_PROVIDER_UNAVAILABLE)
	if len(compatible) > 1:
		return ProviderChoice(action, None, PROVIDER_NOT_CHOSEN)
	return ProviderChoice(action, compatible[0])


def provider_for(action: str, version_range: str) -> ProviderChoice:
	"""Choose the provider of `action` on the current site from its manifest and company setting."""
	import frappe

	parse_range(version_range)
	settings = frappe.conf.get(SETTING)
	setting = settings.get(action) if isinstance(settings, dict) else None
	return choose_provider(Registry.current(), action, version_range, setting)
