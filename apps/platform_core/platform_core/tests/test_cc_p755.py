# SPDX-License-Identifier: MIT
"""CC-P755: the shared schema is the versioned API, validation and permission definition.

The tests call `platform_core.api.meta.get_schema`, the product entry point. The real
`get_doctype`, the CC-P718 field source `shown_fieldnames` and `shared_schema` run. Only the
Frappe boundary (session, meta, permission engine) is a test double, as in CC-78.

- A: an added field, a new required flag and a new field type reach the same definition and
  its version. Reading the same definition again gives the same output.
- B: no new endpoint. A field that a role may not read stays out with its name and its value,
  on two isolated company sites.
"""

import json
import unittest

from platform_core.tests.test_cc_78 import FakeMeta, SchemaEndpointCase


class RoleMeta(FakeMeta):
	"""A DocType whose field permissions come from the reader's role on one company site."""

	def __init__(self, name: str, fields: list[dict], *, denied: frozenset = frozenset(), can_write: bool):
		super().__init__(name, fields)
		self.denied = denied
		self.can_write = can_write

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		if permission_type == "write" and not self.can_write:
			return []
		return [field.fieldname for field in self.fields if field.fieldname not in self.denied]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [] if permission_type == "write" and not self.can_write else [0]


class TestCCP755(SchemaEndpointCase):
	def test_cc_p755_a_field_changes_reach_one_versioned_definition(self):
		"""CC-P755-A: field addition, required flag and type change; repeat gives no difference."""
		doctype = "P755 Invoice Draft"
		title = {"fieldname": "title", "fieldtype": "Data", "label": "Title"}
		before = self.call(
			RoleMeta(
				doctype,
				[title, {"fieldname": "amount", "fieldtype": "Int", "label": "Amount"}],
				can_write=True,
			)
		)
		changed = RoleMeta(
			doctype,
			[
				title,
				{"fieldname": "amount", "fieldtype": "Currency", "label": "Amount", "reqd": 1},
				{"fieldname": "due_date", "fieldtype": "Date", "label": "Due Date"},
			],
			can_write=True,
		)

		after = self.call(changed)

		self.assertEqual(
			before["fields"][1],
			{"fieldname": "amount", "fieldtype": "Int", "label": "Amount", "reqd": False, "read_only": False},
		)
		self.assertEqual(
			after["fields"],
			[
				{"fieldname": "title", "fieldtype": "Data", "label": "Title", "reqd": False, "read_only": False},
				{"fieldname": "amount", "fieldtype": "Currency", "label": "Amount", "reqd": True, "read_only": False},
				{"fieldname": "due_date", "fieldtype": "Date", "label": "Due Date", "reqd": False, "read_only": False},
			],
		)
		self.assertNotEqual(before["schema_version"], after["schema_version"])
		self.assertEqual(json.dumps(self.call(changed), sort_keys=True), json.dumps(after, sort_keys=True))

	def test_cc_p755_b_unpermitted_field_name_and_value_stay_out(self):
		"""CC-P755-B: two company sites; one role may read and write, the other may not read one field."""
		doctype = "P755 Contract"
		fields = [
			{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": 1},
			{
				"fieldname": "p755_margin_note",
				"fieldtype": "Data",
				"label": "P755 Margin Label",
				"reqd": 1,
				"default": "p755-hidden-default",
			},
		]
		site_a = self.call(RoleMeta(doctype, [dict(row) for row in fields], can_write=True))
		site_b = self.call(RoleMeta(doctype, [dict(row) for row in fields], denied=frozenset({"p755_margin_note"}), can_write=False))

		self.assertEqual(
			site_a["fields"],
			[
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": True, "read_only": False},
				{
					"fieldname": "p755_margin_note",
					"fieldtype": "Data",
					"label": "P755 Margin Label",
					"reqd": True,
					"read_only": False,
				},
			],
		)
		self.assertEqual(
			site_b["fields"],
			[{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": True, "read_only": True}],
		)
		encoded = json.dumps(site_b)
		for secret in ("p755_margin_note", "P755 Margin Label", "p755-hidden-default"):
			self.assertNotIn(secret, encoded)
		# The version covers the stored structure, so both roles send back the same token.
		self.assertEqual(site_a["schema_version"], site_b["schema_version"])


if __name__ == "__main__":
	unittest.main()
