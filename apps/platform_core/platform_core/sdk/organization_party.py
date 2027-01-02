# SPDX-License-Identifier: MIT
"""Open SDK contract for a business counterparty organization without a tenant (PARTY-02, CC-P590)."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from platform_core.sdk.homoglyph import invisible_characters, mixed_script_words

PROVIDER_DOCTYPES = ("CRM Organization", "Customer", "Supplier")
ORGANIZATION_ID_PREFIX = "org_"
ORGANIZATION_ID_PATTERN = re.compile(r"org_[a-p]{32}")
MAX_COMMERCIAL_NAME_LENGTH = 140
_HEX_LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


class OrganizationProviderUnavailableError(LookupError):
	"""No open corporate counterparty provider is available on the current site."""

	http_status_code = 503

	def __init__(self, target: str, reason: str = "no_provider") -> None:
		super().__init__(f"{target}: {reason}")
		self.target = target
		self.reason = reason


def new_organization_id() -> str:
	"""Return a persistent 128-bit surrogate organization ID using digit-free letters."""
	return ORGANIZATION_ID_PREFIX + secrets.token_bytes(16).hex().translate(_HEX_LETTERS)


def clean_commercial_name(commercial_name: str) -> str:
	"""Keep the exact trimmed commercial name while refusing invisible or mixed-script text."""
	cleaned = commercial_name.strip() if isinstance(commercial_name, str) else ""
	if not cleaned or len(cleaned) > MAX_COMMERCIAL_NAME_LENGTH:
		raise ValueError("Enter the commercial name of the organization.")
	if invisible_characters(cleaned) or mixed_script_words(cleaned):
		raise ValueError("Commercial name fails SDK script or invisible-character rules.")
	return cleaned


@dataclass(frozen=True, slots=True)
class OrganizationParty:
	"""A counterparty organization mapped from CRM Organization, corporate Customer or Supplier."""

	organization_id: str
	commercial_name: str
	provider_doctype: str
	provider_name: str

	def __post_init__(self) -> None:
		if not isinstance(self.organization_id, str) or not ORGANIZATION_ID_PATTERN.fullmatch(
			self.organization_id
		):
			raise ValueError("Invalid organization ID.")
		if self.provider_doctype not in PROVIDER_DOCTYPES:
			raise ValueError("Only corporate counterparty providers are allowed.")
		if not isinstance(self.provider_name, str) or not self.provider_name.strip():
			raise ValueError("Enter the provider record name.")
		object.__setattr__(self, "commercial_name", clean_commercial_name(self.commercial_name))
		object.__setattr__(self, "provider_name", self.provider_name.strip())


def record_organization(
	commercial_name: str, *, provider_doctype: str | None = None, organization_id: str | None = None
) -> OrganizationParty:
	"""Record a counterparty organization in the site's corporate provider without opening a tenant."""
	from platform_core import party

	return party.record_organization(
		commercial_name, provider_doctype=provider_doctype, organization_id=organization_id
	)


def map_organization(
	provider_doctype: str, provider_name: str, *, organization_id: str | None = None
) -> OrganizationParty:
	"""Map an existing corporate provider record to a persistent common organization ID."""
	from platform_core import party

	return party.map_organization(provider_doctype, provider_name, organization_id=organization_id)


def get_organization(organization_id: str, *, provider_doctype: str | None = None) -> OrganizationParty:
	"""Resolve a counterparty organization on this site by its persistent organization ID."""
	from platform_core import party

	return party.get_organization(organization_id, provider_doctype=provider_doctype)


def organization_party(doc) -> OrganizationParty:
	"""Read a saved corporate provider document and its persistent common ID into OrganizationParty."""
	from platform_core import party

	return party.organization_party(doc)
