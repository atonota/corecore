# SPDX-License-Identifier: MIT
"""Open SDK contract linking a party to another app's record reference (PARTY-12, CC-P600)."""

from __future__ import annotations

import re
from dataclasses import dataclass

SURROGATE_ID_PATTERN = re.compile(r"rid_[a-p]{32}")


@dataclass(frozen=True, slots=True)
class PartyRecordReference:
	"""A Contact's Dynamic Link reference to another app's record, paired with its surrogate ID."""

	contact: str
	surrogate_id: str
	link_doctype: str
	link_name: str

	def __post_init__(self) -> None:
		if not isinstance(self.surrogate_id, str) or not SURROGATE_ID_PATTERN.fullmatch(self.surrogate_id):
			raise ValueError("Invalid surrogate ID.")
		for field, raw in (
			("contact", self.contact),
			("link_doctype", self.link_doctype),
			("link_name", self.link_name),
		):
			cleaned = raw.strip() if isinstance(raw, str) else ""
			if not cleaned or len(cleaned) > 140:
				raise ValueError(f"Invalid {field}.")
			object.__setattr__(self, field, cleaned)


def link_party_reference(party: str, link_doctype: str, link_name: str) -> PartyRecordReference:
	"""Link a party (Contact name or surrogate ID) to an external app record via Dynamic Link."""
	from platform_core import party_reference

	return party_reference.link_party_reference(party, link_doctype, link_name)


def party_references(party: str, *, link_doctype: str | None = None) -> tuple[PartyRecordReference, ...]:
	"""List active, readable external app record references of a party."""
	from platform_core import party_reference

	return party_reference.party_references(party, link_doctype=link_doctype)


def parties_for_reference(link_doctype: str, link_name: str) -> tuple[PartyRecordReference, ...]:
	"""List readable parties linked to an external app record, each with its surrogate ID."""
	from platform_core import party_reference

	return party_reference.parties_for_reference(link_doctype, link_name)
