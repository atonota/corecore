# SPDX-License-Identifier: MIT
"""Open SDK contract for a person's dated link to an organization (PARTY-03, CC-P591)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date


def as_date(raw_date: object) -> date | None:
	"""Read an empty value, a date or an ISO date text. An empty value is an open end."""
	if raw_date in (None, ""):
		return None
	if isinstance(raw_date, date):
		return raw_date
	return date.fromisoformat(str(raw_date))


@dataclass(frozen=True, slots=True)
class PersonAffiliation:
	"""A Contact's link to an organization record with a role and an inclusive date range."""

	link_doctype: str
	link_name: str
	role: str = ""
	valid_from: date | None = None
	valid_to: date | None = None

	def __post_init__(self) -> None:
		if not self.link_doctype or not self.link_name:
			raise ValueError("Enter the organization of the link.")
		object.__setattr__(self, "role", (self.role or "").strip())
		object.__setattr__(self, "valid_from", as_date(self.valid_from))
		object.__setattr__(self, "valid_to", as_date(self.valid_to))
		if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
			raise ValueError("The end date of the link is before its start date.")

	def active_on(self, day: date) -> bool:
		return (self.valid_from is None or self.valid_from <= day) and (
			self.valid_to is None or day <= self.valid_to
		)

	def same_relation(self, other: PersonAffiliation) -> bool:
		return (self.link_doctype, self.link_name, self.role.casefold()) == (
			other.link_doctype,
			other.link_name,
			other.role.casefold(),
		)

	def overlaps(self, other: PersonAffiliation) -> bool:
		starts_before_other_ends = not (
			self.valid_from and other.valid_to and other.valid_to < self.valid_from
		)
		ends_after_other_starts = not (
			self.valid_to and other.valid_from and self.valid_to < other.valid_from
		)
		return starts_before_other_ends and ends_after_other_starts

	def joined(self, other: PersonAffiliation) -> PersonAffiliation:
		"""The smallest range that covers both links. An open end stays open."""
		starts = (
			None if None in (self.valid_from, other.valid_from) else min(self.valid_from, other.valid_from)
		)
		ends = None if None in (self.valid_to, other.valid_to) else max(self.valid_to, other.valid_to)
		return replace(self, valid_from=starts, valid_to=ends)


def merge_affiliations(affiliations: list[PersonAffiliation]) -> list[tuple[int, PersonAffiliation]]:
	"""Join overlapping copies of the same relation. Each result keeps its first source index."""
	groups: list[tuple[int, PersonAffiliation]] = []
	for index, affiliation in enumerate(affiliations):
		first, merged = index, affiliation
		overlapping = True
		while overlapping:
			overlapping = next(
				(group for group in groups if group[1].same_relation(merged) and group[1].overlaps(merged)),
				None,
			)
			if overlapping:
				groups.remove(overlapping)
				first, merged = min(first, overlapping[0]), overlapping[1].joined(merged)
		groups.append((first, merged))
	return sorted(groups, key=lambda group: group[0])


def record_affiliation(
	contact: str, link_doctype: str, link_name: str, role: str, valid_from, valid_to=None
) -> list[PersonAffiliation]:
	"""Record a dated link of a Contact to an organization with the caller's permissions."""
	from platform_core import party_affiliation

	return party_affiliation.record_affiliation(contact, link_doctype, link_name, role, valid_from, valid_to)


def person_affiliations(contact: str) -> list[PersonAffiliation]:
	"""Read the dated organization links of a Contact that the caller may read."""
	from platform_core import party_affiliation

	return party_affiliation.person_affiliations(contact)
