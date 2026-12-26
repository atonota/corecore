# SPDX-License-Identifier: MIT
"""Look-alike checks for the names and e-mail addresses of people (CC-P256).

A word that mixes a Latin letter with a Cyrillic or a Greek letter is refused with 400
`InvalidInput`. For example "paypal" written with the Cyrillic small a (U+0430) is refused. A name
in one script is accepted: a Cyrillic-only name passes, and a Turkish name with its Latin letters
(such as U+015F and U+0131) passes. The same rule holds for the local part of an e-mail address,
the part before "@".

A name with an invisible character, such as the zero-width joiner U+200D, is refused too.

A new name that has the UTS #39 skeleton of an active member's name on this site is accepted. The
reply then carries the warning `similar_name`. The warning does not name the other user. It is still
a yes or no answer about a name, so only active members ("Website User", enabled) are compared.
Staff accounts and disabled accounts are not. Each company has its own site.

The company address keeps its own ASCII rule (CC-69). This module does not change it.
"""

import frappe
from frappe import _

from platform_core.identity.exceptions import InvalidInput
from platform_core.sdk.homoglyph import invisible_characters, mixed_script_words, skeleton

SIMILAR_NAME = "similar_name"
SYSTEM_USERS = ("Administrator", "Guest")
WEBSITE_USER = "Website User"


def check_name(text: str, field: str) -> None:
	"""Refuses a name with an invisible character or a word that mixes the scripts."""
	if text and invisible_characters(text):
		frappe.throw(
			_("Field {0} contains an invisible character.", context="platform_core.identity").format(field),
			InvalidInput,
		)
	if text and mixed_script_words(text):
		frappe.throw(
			_(
				"Field {0} mixes Latin letters with Cyrillic or Greek letters in one word.",
				context="platform_core.identity",
			).format(field),
			InvalidInput,
		)


def check_email(email: str, field: str = "email") -> None:
	"""Refuses an e-mail address whose local part mixes the scripts."""
	check_name(email.rpartition("@")[0], field)


def full_name(*parts: str | None) -> str:
	"""The full name as Frappe builds it: the filled parts with one space between them."""
	return " ".join(part.strip() for part in parts if part and part.strip())


def similar_name_warnings(name: str, user: str | None = None) -> list[dict]:
	"""A `similar_name` warning when another user of this site has a name with the same skeleton.

	`user` is the person's own user, which is not compared with itself.
	"""
	if not name:
		return []
	key = skeleton(name)
	# The names of the site's users are system data (exception to G-3). The caller was checked before.
	# Only the active members are compared. Staff and disabled accounts stay out, so the yes or no
	# answer of the warning tells nothing about them.
	# list-limit: every active member of the company site, so no look-alike name is missed.
	rows = frappe.get_all(
		"User",
		filters={"user_type": WEBSITE_USER, "enabled": 1},
		fields=["name", "full_name"],
		limit=0,
	)
	for row in rows:
		if row.name in SYSTEM_USERS or row.name == user or not row.full_name:
			continue
		if skeleton(row.full_name) == key:
			return [
				{
					"code": SIMILAR_NAME,
					"message": _(
						"Another user of this site has a name that looks the same.",
						context="platform_core.identity",
					),
				}
			]
	return []
