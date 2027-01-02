# SPDX-License-Identifier: MIT
"""Open SDK contract for possible duplicate people (PARTY-10, CC-P598) and their merge (PARTY-11)."""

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


@dataclass(frozen=True, slots=True)
class MergePreview:
	"""What a confirmed merge of Contact `source` into Contact `target` keeps (PARTY-11, CC-P599).

	`kept` lists the relations of `source` that move to `target`, as `(kind, value)` pairs: `links`
	(`"Customer/CUST-1"`), `email_ids`, `phone_nos`, `fields` and `roles`. Links stored in other
	records follow Frappe's own merge. `token` fingerprints both records; a change makes it stale.
	"""

	source: str
	target: str
	kept: tuple[tuple[str, str], ...]
	token: str


def preview_party_merge(source: str, target: str) -> MergePreview:
	"""Show what merging `source` into `target` keeps. Nothing is written."""
	from platform_core import party

	return party.preview_party_merge(source, target)


def merge_parties(source: str, target: str, preview_token: str) -> MergePreview:
	"""Merge `source` into `target` after a person confirmed the current preview `token`."""
	from platform_core import party

	return party.merge_parties(source, target, preview_token)
