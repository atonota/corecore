# SPDX-License-Identifier: MIT
"""Open SDK contract for possible duplicate people (PARTY-10, CC-P598)."""

from __future__ import annotations

from dataclasses import dataclass

REASONS = ("same_name", "similar_sound", "same_email", "same_phone")


@dataclass(frozen=True, slots=True)
class DuplicateCandidate:
	"""A permitted Contact that may be the same person. Nothing is merged; a person decides.

	`reasons` holds codes from `REASONS`: `same_name` (equal `sdk.name_match` key, across scripts and
	site spelling variants), `similar_sound` (equal phonetic key), `same_email` and `same_phone`.
	"""

	contact: str
	reasons: tuple[str, ...]


def find_possible_duplicates(contact: str) -> tuple[DuplicateCandidate, ...]:
	"""List Contacts the current user may read that look like `contact`, strongest first."""
	from platform_core import party

	return party.find_possible_duplicates(contact)
