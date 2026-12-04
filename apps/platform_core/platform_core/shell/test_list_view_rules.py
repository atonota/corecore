"""G-70: rules of per-user saved list views. No Frappe site is needed.

The expected results come from requirement G-70 and `contracts/platform_core-list-view.openapi.yaml`:
a saved view carries an id, a label, a search text, one filter field and value, a sort field
and a sort direction. Filter and sort fields must be list fields of the DocType.
"""

import unittest

from platform_core.shell.list_view_rules import (
	MAX_LABEL,
	MAX_TEXT,
	SavedViewError,
	list_fields,
	normalize_view,
	sanitize_view,
)

SCHEMA = {
	"title_field": "subject",
	"fields": [
		{"fieldname": "subject", "fieldtype": "Data"},
		{
			"fieldname": "status",
			"fieldtype": "Select",
			"in_list_view": 1,
			"in_standard_filter": 1,
			"choices": [{"value": "Open"}, {"value": "Closed"}],
		},
		{"fieldname": "owner_team", "fieldtype": "Data", "in_list_view": 1, "in_standard_filter": 1},
		{"fieldname": "amount", "fieldtype": "Currency", "in_list_view": 1},
		{"fieldname": "notes", "fieldtype": "Text"},
		{"fieldname": "secret", "fieldtype": "Password", "in_list_view": 1, "in_standard_filter": 1},
		{
			"fieldname": "internal",
			"fieldtype": "Data",
			"hidden": 1,
			"in_list_view": 1,
			"in_standard_filter": 1,
		},
		{"fieldname": "region", "fieldtype": "Data", "in_standard_filter": 1},
	],
}


def view(**query):
	return {"label": "Open tickets", "query": query}


class ListFieldTests(unittest.TestCase):
	def test_list_fields_follow_the_panel_columns(self):
		fields = list_fields(SCHEMA)
		self.assertEqual(fields.sortable, {"name", "subject", "status", "owner_team", "amount"})
		self.assertEqual(fields.filterable, {"status", "owner_team"})
		self.assertEqual(fields.choices, {"status": {"Open", "Closed"}})

	def test_hidden_password_and_non_list_fields_are_not_list_fields(self):
		fields = list_fields(SCHEMA)
		for name in ("secret", "internal", "notes", "region"):
			with self.subTest(name=name):
				self.assertNotIn(name, fields.sortable)
				self.assertNotIn(name, fields.filterable)


class NormalizeViewTests(unittest.TestCase):
	def setUp(self):
		self.fields = list_fields(SCHEMA)

	def test_a_full_view_is_kept(self):
		saved = normalize_view(
			{
				**view(search="printer", sort="amount", direction="desc", filter="status", value="Open"),
				"id": "abc123",
			},
			self.fields,
		)
		self.assertEqual(
			saved,
			{
				"id": "abc123",
				"label": "Open tickets",
				"query": {
					"search": "printer",
					"sort": "amount",
					"direction": "desc",
					"filter": "status",
					"value": "Open",
				},
			},
		)

	def test_missing_query_parts_take_the_panel_defaults(self):
		saved = normalize_view({"label": "  All  ", "query": {}}, self.fields)
		self.assertEqual(
			saved,
			{
				"id": None,
				"label": "All",
				"query": {"search": "", "sort": "name", "direction": "asc", "filter": "", "value": ""},
			},
		)

	def test_a_field_that_is_not_a_list_field_is_refused(self):
		cases = [
			view(sort="notes"),
			view(sort="secret"),
			view(sort="internal"),
			view(filter="amount", value="5"),
			view(filter="region", value="North"),
			view(filter="secret", value="x"),
			view(filter="name", value="x"),
		]
		for case in cases:
			with self.subTest(case=case):
				with self.assertRaises(SavedViewError):
					normalize_view(case, self.fields)

	def test_bad_shapes_are_refused(self):
		cases = [
			None,
			[],
			{"label": "x"},
			{"query": {}},
			{"label": "", "query": {}},
			{"label": "   ", "query": {}},
			{"label": "x" * (MAX_LABEL + 1), "query": {}},
			{"label": 5, "query": {}},
			{
				"label": "x",
				"query": [],
			},
			{"label": "x", "query": {}, "user": "other@example.test"},
			{"label": "x", "query": {"user": "other@example.test"}},
			{"label": "x", "query": {}, "id": "../x"},
			{"label": "x", "query": {}, "id": 5},
			view(direction="up"),
			view(search="x" * (MAX_TEXT + 1)),
			view(search=5),
			view(value="Open"),
			view(filter="status", value="Unknown"),
			view(filter="owner_team", value="x" * (MAX_TEXT + 1)),
		]
		for case in cases:
			with self.subTest(case=case):
				with self.assertRaises(SavedViewError):
					normalize_view(case, self.fields)

	def test_a_filter_without_a_value_is_allowed(self):
		saved = normalize_view(view(filter="owner_team"), self.fields)
		self.assertEqual((saved["query"]["filter"], saved["query"]["value"]), ("owner_team", ""))


class SanitizeViewTests(unittest.TestCase):
	def test_a_field_that_left_the_list_falls_back_to_the_default(self):
		"""A stored view keeps working after the DocType or the user's permissions change."""
		stored = {
			"id": "abc123",
			"label": "Old",
			"query": {
				"search": "a",
				"sort": "notes",
				"direction": "desc",
				"filter": "region",
				"value": "North",
			},
		}
		self.assertEqual(
			sanitize_view(stored, list_fields(SCHEMA)),
			{
				"id": "abc123",
				"label": "Old",
				"query": {"search": "a", "sort": "name", "direction": "desc", "filter": "", "value": ""},
			},
		)


if __name__ == "__main__":
	unittest.main()
