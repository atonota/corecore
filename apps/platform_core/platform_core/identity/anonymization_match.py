# SPDX-License-Identifier: MIT
"""Whether a field value names the person, for account deletion (AJA-6587).

`_names_person` is the only place that decides it. `REDACTED` replaces a person's value.
"""

from collections.abc import Callable
from typing import NamedTuple

REDACTED = "[REDACTED]"


def _no_names(_link) -> frozenset[str]:
	return frozenset()


class _Composed(NamedTuple):
	"""The composed fields of one name copy: the separator of each field, and the test for another record.

	`holder` has the names of the record that the value's own link points to, when that is known. A
	composed value that starts with one of them and the separator belongs to that record (AJA-6786).
	"""

	separators: dict[str, str]
	of_another: Callable[[str], bool]
	names_of: Callable[[object], frozenset[str]] = _no_names
	holder: frozenset[str] = frozenset()

	def held_by(self, link) -> "_Composed":
		"""The same fields for a value whose record links to `link`."""
		return self._replace(holder=self.names_of(link))


def _names_person(field: str, field_value, person: set[str], composed: _Composed | None = None) -> bool:
	"""Tells whether the value of `field` names the person. Every name comparison goes through here.

	`person` holds the person's own names: no other record has them (`_history_names`). A value names the
	person when it is one of these names. In a composed field it also does when it is a name, the
	separator and other text (AJA-6587). The text before each separator is a candidate name, and the
	longest known candidate decides: the value "A for B for C" belongs to the record called "A for B", not
	to the one called "A". A name shared with another record, also a deleted one, is known as that
	record's name, so it is never cleaned. Nothing else matches: no free substring search and no other
	letter case, because a loose match would clean a namesake's records.

	The record that holds the value can link to another record (`composed.holder`). A composed value
	that starts with that record's name and the separator is that record's value, and it stays
	(AJA-6786). This comes first: the person can be called "A for B" while the value "A for B" is the
	valid title of the record called "A".
	"""
	if not isinstance(field_value, str):
		return False
	separator = composed.separators.get(field) if composed else None
	if separator and any(field_value.startswith(known + separator) for known in composed.holder - person):
		return False
	if field_value in person:
		return True
	if not separator:
		return False
	candidates = []
	position = field_value.find(separator)
	while position != -1:
		if position:
			candidates.append(field_value[:position])
		position = field_value.find(separator, position + 1)
	# Most values do not start with one of the person's names. They need no lookup.
	if person.isdisjoint(candidates):
		return False
	for candidate in reversed(candidates):
		if candidate in person:
			return True
		if composed.of_another(candidate):
			return False
	return False
