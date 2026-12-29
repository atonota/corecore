# SPDX-License-Identifier: MIT
"""Language-sensitive person names."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PersonName:
	"""Name parts retain their spelling. Pronunciation is a separate reading."""

	first_name: str
	last_name: str = ""
	second_last_name: str = ""
	title: str = ""
	pronunciation: str = ""
	name_order: str = "auto"

	def __post_init__(self) -> None:
		if self.name_order not in ("auto", "given_first", "family_first"):
			raise ValueError("Invalid name order")

	def display_name(self, language: str = "") -> str:
		base = language.replace("_", "-").split("-", 1)[0].lower()
		family_first = self.name_order == "family_first" or (
			self.name_order == "auto" and base in {"ja", "zh", "ko", "hu"}
		)
		family = (self.last_name, self.second_last_name)
		parts = (*family, self.first_name) if family_first else (self.first_name, *family)
		return " ".join(part.strip() for part in (self.title, *parts) if part.strip())
