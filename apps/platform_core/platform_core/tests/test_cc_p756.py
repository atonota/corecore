# SPDX-License-Identifier: MIT
"""CC-P756: the table import and the bulk import take their fields from the shared field source.

Expected behaviour comes from task CC-P756 (HYB-GEN03):

- A: the import columns are the writable fields of the one shell metadata source
  (`platform_core.shell.metadata`). A read-only field and a field above the user's level stay out.
- B: a field the site hides does not appear in a header error or a row, and a bulk import
  with that column writes nothing.

Two isolated company sites are represented. Only the second site hides `iban` with its
`shell_restricted_fields` setting. Only the Frappe boundary (meta, permissions, site config) is a
test double. The product entry points are `platform_core.api.table_import.preview_table` and
`platform_core.api.bulk.BulkImportService`. The company rate limit (CC-P199) is tested elsewhere.
"""

from __future__ import annotations

import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import frappe

from platform_core import company_rate_limit
from platform_core.api import bulk as bulk_api
from platform_core.api import table_import as table_import_api
from platform_core.shell import metadata, table_import

DOCTYPE = "P756 Payee"
CLERK = "p756.clerk@example.test"
HEADER = "Payee Name,City,Iban,Created Code,Salary,National Id"


def _field(fieldname: str, fieldtype: str = "Data", **properties) -> frappe._dict:
	defaults = {"fieldname": fieldname, "fieldtype": fieldtype, "permlevel": 0, "reqd": 0, "read_only": 0}
	defaults["label"] = fieldname.replace("_", " ").title()
	return frappe._dict({**defaults, **properties})


class FakeMeta:
	"""Frappe Meta stand-in. The clerk's role may read and write level 0 only."""

	name = DOCTYPE

	def __init__(self):
		self.fields = [
			_field("payee_name", reqd=1),
			_field("city"),
			_field("iban", reqd=1),
			_field("created_code", read_only=1),
			_field("salary", "Currency", permlevel=1),
			_field("national_id", mask=1),
		]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_permitted_fieldnames(self, parenttype=None, *, user=None, permission_type="read", **_options):
		return [field.fieldname for field in self.fields if field.permlevel == 0]

	def get_masked_fields(self, parenttype=None):
		return [field for field in self.fields if field.get("mask")]


class CompanySite:
	"""One company site with its own config. The clerk is a website user there."""

	def __init__(self, name: str, conf: dict):
		self.name = name
		self.conf = frappe._dict(conf)
		self.meta = FakeMeta()

	def enter(self) -> ExitStack:
		stack = ExitStack()
		db = frappe._dict(exists=lambda doctype, name=None, cache=False: name if name == DOCTYPE else None)
		# `frappe.throw` reads the request flags through `frappe.local`, so the values are set on it.
		request_state = {"site": self.name, "lang": "en", "flags": frappe._dict(), "message_log": []}
		request_state |= {"session": frappe._dict(user=CLERK), "conf": self.conf, "db": db}
		for name, state in request_state.items():
			stack.enter_context(patch.object(frappe.local, name, state, create=True))
		stack.enter_context(patch.object(frappe, "get_meta", lambda doctype: self.meta))
		stack.enter_context(patch.object(frappe, "has_permission", lambda *args, **kwargs: True))
		stack.enter_context(patch.object(metadata, "is_system_user", lambda user: False))
		masker = stack.enter_context(patch.object(metadata, "IdentityViewMasker"))
		masker.return_value.masked_fields_for_view.return_value = set()
		stack.enter_context(patch.object(company_rate_limit, "enforce", lambda *args: None))
		plain = MagicMock(side_effect=lambda text, *args, **kwargs: text)
		stack.enter_context(patch.object(table_import, "_", plain))
		stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
		return stack


def open_site() -> CompanySite:
	return CompanySite("p756-a.localhost", {})


def iban_hidden_site() -> CompanySite:
	return CompanySite("p756-b.localhost", {"shell_restricted_fields": {DOCTYPE: ["iban"]}})


class TestCCP756ImportFields(unittest.TestCase):
	def test_cc_p756_a_import_columns_are_the_shared_writable_fields(self):
		expected = {"open": {"payee_name", "city", "iban"}, "iban hidden": {"payee_name", "city"}}
		for label, site in (("open", open_site()), ("iban hidden", iban_hidden_site())):
			with self.subTest(site=label), site.enter():
				shown = metadata.user_shown_fieldnames(site.meta, CLERK)
				writable = metadata.user_writable_fieldnames(site.meta, CLERK)

				preview = table_import_api.preview_table(DOCTYPE, HEADER + "\nP-1,Izmir,TR00,K-1,10,123\n")

				self.assertEqual(writable, expected[label])
				# A read-only field is shown but is not written.
				self.assertIn("created_code", shown - writable)
				self.assertEqual({column for column in preview["columns"] if column}, writable)
				refused = {error["column"] for error in preview["errors"]}
				self.assertTrue({"Created Code", "Salary", "National Id"} <= refused)
				self.assertEqual(preview["written"], 0)

	def test_cc_p756_b_hidden_field_is_named_nowhere_and_bulk_writes_nothing(self):
		site = iban_hidden_site()
		self.enterContext(site.enter())

		preview = table_import_api.preview_table(DOCTYPE, "Payee Name,City\nP-1,Izmir\nP-2,Van\n")

		# The required `iban` is hidden on this site, so no error asks for its column.
		self.assertEqual(preview["errors"], [])
		self.assertEqual(len(preview["rows"]), 2)
		self.assertTrue(all("iban" not in row["values"] for row in preview["rows"]))

		record_creator = MagicMock(name="record_creator")
		service = bulk_api.BulkImportService(
			preview_table=table_import.preview_table, queue=MagicMock(), record_creator=record_creator
		)
		scope = {"endpoint": bulk_api.START_ENDPOINT, "key": "p756-key"}
		with (
			patch.object(bulk_api.bulk, "checked_scope", return_value=scope),
			self.assertRaises(frappe.ValidationError),
		):
			service.start_import(
				doctype=DOCTYPE,
				content="Payee Name,Iban\nP-3,TR11\n",
				organization="p756-org",
				account=CLERK,
				key="p756-key",
			)
		record_creator.assert_not_called()


if __name__ == "__main__":
	unittest.main()
