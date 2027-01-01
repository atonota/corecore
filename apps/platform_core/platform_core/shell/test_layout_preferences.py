# SPDX-License-Identifier: MIT
"""CC-P750: precedence of a user's form layout. No Frappe site is needed.

Expected results come from the two acceptance criteria of CC-P750: the product default, then the
tenant layout, then the permitted user layout; the server permissions decide last. A removed field
never comes back, and a conflict never deletes the user's saved layout.
"""

import copy
import unittest

from platform_core.shell.layout_preferences import resolve_layout

# The permitted schema in the tenant's order. The tenant hid `discount` with a Property Setter.
FIELDS = [
	{"fieldname": "customer", "reqd": True},
	{"fieldname": "status"},
	{"fieldname": "discount", "hidden": True},
	{"fieldname": "notes"},
]


class TestLayoutPrecedence(unittest.TestCase):
	def test_tenant_layout_applies_without_a_user_layout(self):
		layout = resolve_layout(FIELDS, None, "v1")
		self.assertEqual(layout["source"], "tenant")
		self.assertEqual(layout["order"], ["customer", "status", "discount", "notes"])
		self.assertEqual(layout["hidden"], ["discount"])

	def test_user_layout_overrides_order_but_not_tenant_hidden_or_required(self):
		saved = {"schema_version": "v1", "order": ["notes", "customer"], "hidden": ["customer", "status"]}
		layout = resolve_layout(FIELDS, saved, "v1")
		self.assertEqual(layout["source"], "user")
		self.assertTrue(layout["current"])
		self.assertEqual(layout["order"], ["notes", "customer", "status", "discount"])
		# The tenant's hidden field stays hidden. A required field cannot be hidden by a user.
		self.assertEqual(layout["hidden"], ["discount", "status"])

	def test_server_permission_filters_the_user_layout_last(self):
		readable = [field for field in FIELDS if field["fieldname"] != "notes"]
		saved = {"schema_version": "v1", "order": ["notes", "status", "customer"], "hidden": ["notes"]}
		layout = resolve_layout(readable, saved, "v1")
		self.assertNotIn("notes", layout["order"])
		self.assertNotIn("notes", layout["hidden"])
		self.assertEqual(layout["order"], ["status", "discount", "customer"])


class TestLayoutAfterSchemaUpgrade(unittest.TestCase):
	def test_removed_field_never_returns_and_saved_layout_is_kept(self):
		upgraded = [*FIELDS[:2], {"fieldname": "due_date"}, *FIELDS[2:3]]  # `notes` removed
		saved = {"schema_version": "v1", "order": ["notes", "status", "customer"], "hidden": ["notes"]}
		before = copy.deepcopy(saved)
		layout = resolve_layout(upgraded, saved, "v2")
		self.assertFalse(layout["current"])
		self.assertNotIn("notes", layout["order"] + layout["hidden"])
		self.assertEqual(layout["unavailable"], ["notes"])
		# A field the user never placed follows its tenant predecessor. The user's order is kept.
		self.assertEqual(layout["order"], ["status", "due_date", "discount", "customer"])
		self.assertEqual(saved, before)

	def test_invalid_saved_values_fall_back_to_the_tenant_layout(self):
		for saved in ("x", {"order": "customer"}, {"order": [1, None, ""], "hidden": {}}):
			with self.subTest(saved=saved):
				self.assertEqual(resolve_layout(FIELDS, saved, "v1")["source"], "tenant")


if __name__ == "__main__":
	unittest.main()
