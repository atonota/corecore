# SPDX-License-Identifier: MIT
"""CC-P718: one permitted field source for the form, list, export and AI schemas.

Expected behaviour comes from task CC-P718 (HYB-META01):

- A: `shell.metadata.get_doctype` shows conditional, required, read-only, child table and Link
  fields to a role that may read them, and hides the same kinds of field from a role that may not.
- B: a field hidden from a role does not enter the AI, list, form or export schema. All four read
  the one shell metadata source. There is no second schema store.

Two isolated company sites are represented. The second site hides one more field with its own
`shell_restricted_fields` setting. Only the Frappe boundary (meta, permissions, site config) is a
test double; the product entry points are the real ones:
`platform_core.shell.metadata.get_doctype`, `shared_schema`,
`platform_core.shell.list_view_rules.list_fields`, `platform_core.shell.list_export.exportable_fields`
and the AI tool `platform_core.ai.tools.definition.get_doctype_schema`.
"""

from __future__ import annotations

import unittest
from collections import Counter
from contextlib import ExitStack
from unittest.mock import patch

import frappe

from platform_core.ai.tools import definition, envelope
from platform_core.shell import metadata
from platform_core.shell.list_export import exportable_fields
from platform_core.shell.list_view_rules import list_fields

DOCTYPE = "Meta01 Order"
CHILD_DOCTYPE = "Meta01 Order Row"
CLERK = "meta01.clerk@example.test"
LEAD = "meta01.lead@example.test"
# Field kinds of acceptance A. Each kind has an open field and a field at permission level 1.
OPEN_FIELDS = ("open_condition", "open_required", "open_fixed", "open_rows", "open_customer")
LEAD_FIELDS = ("lead_condition", "lead_required", "lead_fixed", "lead_rows", "lead_customer")


def _field(fieldname: str, fieldtype: str = "Data", **properties) -> frappe._dict:
	defaults = {
		"fieldname": fieldname,
		"fieldtype": fieldtype,
		"label": fieldname.replace("_", " ").title(),
		"description": None,
		"options": None,
		"permlevel": 0,
		"reqd": 0,
		"read_only": 0,
		"hidden": 0,
		"in_list_view": 0 if fieldtype == "Table" else 1,
	}
	return frappe._dict({**defaults, **properties})


def _kinds(prefix: str, permlevel: int) -> list[frappe._dict]:
	return [
		_field(f"{prefix}_condition", depends_on="eval:doc.title", permlevel=permlevel),
		_field(f"{prefix}_required", reqd=1, permlevel=permlevel),
		_field(f"{prefix}_fixed", read_only=1, permlevel=permlevel),
		_field(f"{prefix}_rows", "Table", options=CHILD_DOCTYPE, permlevel=permlevel),
		_field(f"{prefix}_customer", "Link", options="Customer", permlevel=permlevel),
	]


class FakeMeta:
	"""Frappe Meta stand-in. Permission levels per user come from the site's role rules."""

	def __init__(self, site: Meta01Site, name: str, fields: list[frappe._dict], *, istable: bool = False):
		self.site = site
		self.name = name
		self.fields = fields
		self.istable = istable
		self.issingle = False
		self.is_submittable = False
		self.module = "Meta01"
		self.description = "Synthetic order."
		self.title_field = "title" if not istable else None
		self.search_fields = ""
		self.sort_field = None

	def as_dict(self) -> dict:
		return {
			"name": self.name,
			"module": self.module,
			"fields": [dict(field) for field in self.fields],
			"title_field": self.title_field,
		}

	def _levels(self, user: str | None) -> set[int]:
		return self.site.levels[user or frappe.session.user]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return sorted(self._levels(user))

	def get_permitted_fieldnames(self, parenttype=None, *, user=None, permission_type="read", **_options):
		if self.istable and not parenttype:
			return []
		return [
			field.fieldname
			for field in self.fields
			if field.fieldtype not in ("Table", "Section Break") and field.permlevel in self._levels(user)
		]

	def get_masked_fields(self, parenttype=None):
		return []

	def get_table_fields(self):
		return [field for field in self.fields if field.fieldtype == "Table"]

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)


class Meta01Site:
	"""One isolated company site: its DocTypes, role levels and site config."""

	def __init__(self, name: str, *, conf: dict, system_users: set[str]):
		self.name = name
		self.conf = frappe._dict(conf)
		self.system_users = system_users
		self.levels = {CLERK: {0}, LEAD: {0, 1}}
		self.metas = {
			DOCTYPE: FakeMeta(self, DOCTYPE, [_field("title"), *_kinds("open", 0), *_kinds("lead", 1)]),
			CHILD_DOCTYPE: FakeMeta(
				self,
				CHILD_DOCTYPE,
				[_field("item"), _field("lead_item", permlevel=1)],
				istable=True,
			),
		}

	def enter(self, user: str) -> ExitStack:
		stack = ExitStack()
		local = frappe._dict(site=self.name, lang="en", mobile_identity=None, request=None)
		stack.enter_context(patch.object(frappe, "local", local, create=True))
		stack.enter_context(patch.object(frappe, "session", frappe._dict(user=user), create=True))
		stack.enter_context(patch.object(frappe, "conf", self.conf, create=True))
		stack.enter_context(patch.object(frappe, "db", frappe._dict(exists=self.exists), create=True))
		stack.enter_context(patch.object(frappe, "get_meta", self.metas.__getitem__))
		stack.enter_context(patch.object(frappe, "get_all", self.table_parents, create=True))
		stack.enter_context(patch.object(frappe, "get_roles", lambda user=None: ["Meta01 Role"]))
		stack.enter_context(patch.object(frappe, "has_permission", lambda *args, **kwargs: True))
		stack.enter_context(patch.object(metadata, "has_permission", lambda *args, **kwargs: True))
		stack.enter_context(patch.object(metadata, "is_system_user", self.system_users.__contains__))
		stack.enter_context(patch.object(metadata, "permission_version", lambda: "1"))
		stack.enter_context(patch.object(metadata, "LabelFallbacks"))
		stack.enter_context(patch.object(envelope.timestamps, "now_iso", lambda: "2026-12-28T00:00:00Z"))
		stack.enter_context(
			patch.object(
				metadata,
				"label_translator",
				lambda user, misses=None: lambda source, **_options: source,
			)
		)
		masker = patch.object(metadata, "IdentityViewMasker").start()
		masker.return_value.masked_fields_for_view.return_value = set()
		stack.callback(patch.stopall)
		return stack

	def table_parents(self, doctype: str, *, filters: dict, pluck: str) -> list[str]:
		"""The DocTypes with a table field of the wanted child. The site has no Custom Field."""
		if doctype != "DocField":
			return []
		return [
			meta.name
			for meta in self.metas.values()
			if any(field.options == filters["options"] for field in meta.get_table_fields())
		]

	def exists(self, doctype: str, name: str, cache: bool = False):
		return name if doctype == "DocType" and name in self.metas else None


def plain_site() -> Meta01Site:
	return Meta01Site("meta01-a.localhost", conf={}, system_users={CLERK, LEAD})


def restricted_site() -> Meta01Site:
	"""The second site keeps the clerk out of the desk and hides one more field by site config."""
	return Meta01Site(
		"meta01-b.localhost",
		conf={"shell_restricted_fields": {DOCTYPE: ["open_customer"]}},
		system_users={LEAD},
	)


def surfaces(site: Meta01Site, user: str) -> dict[str, set[str]]:
	"""Field names of each schema built for the user on the site."""
	with site.enter(user):
		payload = metadata.get_doctype(DOCTYPE, user)
		ai_schema = definition.get_doctype_schema(DOCTYPE)
	schema = payload["schema"]
	return {
		"metadata": {field["fieldname"] for field in schema["fields"]},
		"form": {field["fieldname"] for field in _shared(site, user, payload)["fields"]},
		"list": list_fields(schema).sortable - {"name"},
		"export": set(exportable_fields(schema)),
		"ai": {field["fieldname"] for field in ai_schema["fields"]},
		"child": set(payload["child_tables"]),
	}


def _shared(site: Meta01Site, user: str, payload: dict) -> dict:
	with site.enter(user):
		return metadata.shared_schema(payload)


class TestRoleFieldVisibility(unittest.TestCase):
	def test_two_roles_see_condition_required_read_only_table_and_link_fields(self):
		site = plain_site()
		with site.enter(CLERK):
			clerk = metadata.get_doctype(DOCTYPE, CLERK)
		with site.enter(LEAD):
			lead = metadata.get_doctype(DOCTYPE, LEAD)

		clerk_fields = {field["fieldname"]: field for field in clerk["schema"]["fields"]}
		lead_fields = {field["fieldname"]: field for field in lead["schema"]["fields"]}
		self.assertEqual(set(clerk_fields), {"title", *OPEN_FIELDS})
		self.assertEqual(set(lead_fields), {"title", *OPEN_FIELDS, *LEAD_FIELDS})
		for fields, prefix in ((clerk_fields, "open"), (lead_fields, "open"), (lead_fields, "lead")):
			with self.subTest(prefix=prefix):
				self.assertEqual(
					fields[f"{prefix}_condition"]["depends_on"],
					{"scope": "doc", "field": "title", "op": "truthy"},
				)
				self.assertTrue(fields[f"{prefix}_required"]["reqd"])
				self.assertTrue(fields[f"{prefix}_fixed"]["read_only"])
				self.assertEqual(fields[f"{prefix}_rows"]["options"], CHILD_DOCTYPE)
				self.assertEqual(fields[f"{prefix}_customer"]["options"], "Customer")
		self.assertEqual(
			{field["fieldname"] for field in clerk["child_tables"][CHILD_DOCTYPE]["fields"]}, {"item"}
		)
		self.assertEqual(
			{field["fieldname"] for field in lead["child_tables"][CHILD_DOCTYPE]["fields"]},
			{"item", "lead_item"},
		)
		self.assertNotEqual(clerk["meta_hash"], lead["meta_hash"])

	def test_hidden_field_stays_out_of_ai_list_form_and_export_schemas(self):
		cases = (
			(plain_site(), CLERK, set(LEAD_FIELDS)),
			(restricted_site(), CLERK, {*LEAD_FIELDS, "open_customer"}),
		)
		for site, user, hidden in cases:
			found = surfaces(site, user)
			for surface, names in found.items():
				with self.subTest(site=site.name, surface=surface):
					self.assertFalse(names & hidden, sorted(names & hidden))
			with self.subTest(site=site.name, surface="ai matches metadata"):
				shown = found["metadata"] - {"lead_rows", "open_rows"}
				self.assertEqual(found["ai"] - {"open_rows"}, shown)

		lead = surfaces(restricted_site(), LEAD)
		self.assertLessEqual(set(LEAD_FIELDS), lead["ai"])
		self.assertLessEqual(set(LEAD_FIELDS), lead["metadata"])
		self.assertIn("lead_condition", lead["list"])
		# Export is stricter: a field at a higher permission level is restricted and never exported.
		self.assertFalse(lead["export"] & set(LEAD_FIELDS))
		self.assertIn("open_customer", lead["ai"])

	def test_ai_schema_of_a_child_table_has_no_field_hidden_from_the_role(self):
		site = plain_site()
		with site.enter(CLERK):
			schema = definition.get_doctype_schema(CHILD_DOCTYPE)

		self.assertEqual([field["fieldname"] for field in schema["fields"]], ["item"])

		with site.enter(LEAD):
			lead_schema = definition.get_doctype_schema(CHILD_DOCTYPE)
		self.assertEqual({field["fieldname"] for field in lead_schema["fields"]}, {"item", "lead_item"})

	def test_ai_schema_of_a_child_table_is_empty_without_a_readable_parent(self):
		site = plain_site()
		with site.enter(LEAD), patch.object(metadata, "has_permission", lambda *args, **kwargs: False):
			schema = definition.get_doctype_schema(CHILD_DOCTYPE)
		self.assertEqual(schema["fields"], [])


if __name__ == "__main__":
	unittest.main()
