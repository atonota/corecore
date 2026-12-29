# SPDX-License-Identifier: MIT
"""PARTY-01 (CC-P589): a person is a Frappe Contact. No login account and no second person table.

Frappe 16 already stores the person: a Contact needs no `user`, and its `autoname` adds a number
when the full name exists (frappe/contacts/doctype/contact/contact.py:54-63). So two people with the
same name stay two records. This module only binds the Contact to the SDK `PersonName` type:

- `person_name(doc)` reads the stored name parts into `PersonName`. The SDK gives the display order
  of each language, for example the family name first in Japanese.
- `check_contact_name` runs at Contact `validate`. A name part with an invisible character or a word
  that mixes Latin with Cyrillic or Greek letters is refused (the SDK rules of CC-P256).

No name is split or parsed here. Each part keeps the spelling the caller saved.
"""

import frappe
from frappe import _

from platform_core.sdk import PersonName
from platform_core.sdk.homoglyph import invisible_characters, mixed_script_words

NAME_FIELDS = ("salutation", "first_name", "middle_name", "last_name")


def person_name(doc) -> PersonName:
	"""The SDK name of a Contact. A middle name is a given name, so it follows the first name."""
	given = " ".join(
		part.strip() for part in (doc.get("first_name"), doc.get("middle_name")) if part and part.strip()
	)
	return PersonName(
		first_name=given,
		last_name=(doc.get("last_name") or "").strip(),
		title=(doc.get("salutation") or "").strip(),
	)


def check_contact_name(doc, method=None) -> None:
	"""`validate` of Contact: every name part follows the SDK person name rules."""
	for field in NAME_FIELDS:
		text = doc.get(field) or ""
		if text and invisible_characters(text):
			frappe.throw(
				_("Field {0} contains an invisible character.", context="platform_core.identity").format(
					field
				),
				frappe.ValidationError,
			)
		if text and mixed_script_words(text):
			frappe.throw(
				_(
					"Field {0} mixes Latin letters with Cyrillic or Greek letters in one word.",
					context="platform_core.identity",
				).format(field),
				frappe.ValidationError,
			)
