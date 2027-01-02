# SPDX-License-Identifier: MIT
"""Open SDK contract for the customer role (PARTY-06, CC-P594) and portal invitation (PARTY-09, CC-P597)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CustomerRole:
	"""A person (Frappe Contact) with the customer role.

	`provider_doctype` and `provider_name` name the linked ERPNext Customer. They are empty when
	the site has no open sales app; the role is then kept in its `PLT Party Role` row alone.
	"""

	contact: str
	provider_doctype: str | None = None
	provider_name: str | None = None


def mark_as_customer(contact: str) -> CustomerRole:
	"""Give the Contact the customer role. A second call returns the same role and creates no copy."""
	from platform_core import party

	return party.mark_as_customer(contact)


@dataclass(frozen=True, slots=True)
class PortalAccess:
	"""A customer Contact linked to the IDPass user who accepted its portal invitation (PARTY-09)."""

	contact: str
	user: str


def invite_to_portal(contact: str, dry_run: object = True, preview_digest: object = None) -> dict:
	"""Preview or send the IDPass portal invitation of a customer. Access starts at the person's sign-in."""
	from platform_core import party_portal

	return party_portal.invite_to_portal(contact, dry_run, preview_digest)
