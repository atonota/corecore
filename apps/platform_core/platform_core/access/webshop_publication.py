# SPDX-License-Identifier: MIT
"""Webshop version-16 product publication on a company site (CC-P662).

Webshop (GPL-3.0, https://github.com/frappe/webshop, branch `version-16`) keeps the Website Item.
Its item page looks up only `published = 1` (Frappe 16 `website/page_renderers/document_page.py`)
and its product query reads only published items. This adapter closes two gaps with hooks only:

- Webshop gives Stock User write access to Website Item, so a stock clerk could publish an item.
  Only a publisher role publishes. Hiding stays open: Webshop hides the item of a disabled Item
  with the same user.
- Webshop's `has_website_permission` opens every item when products need no sign-in. A cached
  route can still find a hidden item, so an unpublished item opens only for a publisher.

The core imports no Webshop class. It reads the record only through its `published` field.
"""

import frappe
from frappe import _

PUBLISHED_FIELD = "published"
PUBLISHER_ROLES = frozenset({"Website Manager", "System Manager"})


def is_publisher(user: str | None = None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or not PUBLISHER_ROLES.isdisjoint(frappe.get_roles(user))


def publishes(doc) -> bool:
	"""True when the save turns the item from hidden to published, or inserts it published."""
	# Frappe's `has_value_changed` is also true for a new record.
	return bool(doc.get(PUBLISHED_FIELD)) and doc.has_value_changed(PUBLISHED_FIELD)


def validate_website_item(doc, method: str | None = None) -> None:
	"""The `validate` hook of Website Item: only a publisher publishes an item."""
	if publishes(doc) and not is_publisher():
		frappe.throw(_("Only a Website Manager can publish a website item."), frappe.PermissionError)


def has_website_permission(doc=None, ptype: str = "read", user: str | None = None, verbose: bool = False) -> bool:
	"""The `has_website_permission` hook of Website Item: a hidden item stays out of the shop."""
	if doc is None:
		return True
	return bool(doc.get(PUBLISHED_FIELD)) or is_publisher(user)
