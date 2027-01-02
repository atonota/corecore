# SPDX-License-Identifier: MIT
"""CC-P693: a child row changes only through its aggregate root (HYB-DDD08).

The sample root is a visit with service rows. It lives only in this test. Two tenant sites each
hold one visit. The tests call the SDK command `platform_core.sdk.aggregates.add_rows` and the
guard that hooks.py registers. The stand-in document follows Frappe 16.68.0 `Document._save`:
`check_if_latest` loads the stored copy, `before_validate` runs, the root row is written, then
the child rows. The entry points copy Frappe 16.68.0: `frappe.client.insert_doc` appends the row
to its parent and saves the parent; REST `api/v1.create_doc` inserts the child row by itself.
"""

import ast
import copy
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

from platform_core.sdk import aggregates

VISIT, SERVICE = "CCP693 Visit", "CCP693 Visit Service"
RULE = {VISIT: {"tables": ["services"], "status_field": ["status"], "locked_status": ["Approved"],
	"version_field": ["version"]}}


class Denied(Exception):
	pass


class WriteFailed(Exception):
	pass


class Site:
	"""One tenant database with a transaction that supports savepoints."""

	def __init__(self, visit, status):
		self.data = {VISIT: {visit: {"status": status, "version": 3}}, SERVICE: {}}
		self.marks, self.fail_on_row = {}, None

	def savepoint(self, name):
		self.marks[name] = copy.deepcopy(self.data)

	def rollback(self, save_point=None):
		self.data = self.marks.pop(save_point)

	def release_savepoint(self, name):
		self.marks.pop(name)


class Doc:
	def __init__(self, frappe, doctype, values):
		self.frappe, self.doctype, self.flags = frappe, doctype, Obj(in_import=False)
		self.values = dict(values)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, field_value):
		self.values[key] = field_value

	def append(self, table, row):
		self.values.setdefault(table, []).append(Doc(self.frappe, SERVICE, row))

	def get_all_children(self):
		return list(self.values.get("services", []))

	def get_doc_before_save(self):
		return self.before

	def check_permission(self, ptype="read"):
		if "Visit Manager" not in self.frappe.roles:
			raise Denied(ptype)

	def save(self):
		site, name = self.frappe.site, self.values["name"]
		self.before = self.frappe.get_doc(self.doctype, name) if self.doctype == VISIT else None
		self.frappe.run_hooks(self, "before_validate")
		if self.doctype == SERVICE:
			site.data[SERVICE][name] = {"parent": self.get("parent")}
			return self
		site.data[VISIT][name] = {"status": self.get("status"), "version": self.get("version")}
		for row in self.get_all_children():
			if row.get("name") == site.fail_on_row:
				raise WriteFailed(row.get("name"))
			site.data[SERVICE][row.get("name")] = {"parent": name}
		return self

	insert = save


class Frappe:
	"""The parts of `frappe` that the aggregate guard and command read."""

	ValidationError = Exception

	def __init__(self, site, roles):
		self.site, self.roles, self.flags = site, roles, Obj()
		# The guard calls `frappe._` for every message.
		vars(self)["_"] = lambda text: text
		self.db = site

	def get_hooks(self, name):
		return copy.deepcopy(RULE) if name == "aggregate_roots" else []

	def get_meta(self, doctype):
		return Obj(get_field=lambda field: Obj(options=SERVICE) if doctype == VISIT and field == "services" else None)

	def get_doc(self, doctype, name, for_update=False):
		stored = self.site.data[doctype][name]
		rows = [Doc(self, SERVICE, {"name": key, **row}) for key, row in self.site.data[SERVICE].items()
			if row["parent"] == name]
		return Doc(self, doctype, {"name": name, **stored, "services": rows})

	def throw(self, message, exc=Exception, **kwargs):
		raise exc(message)

	def run_hooks(self, doc, event):
		for path in doc_events()["*"][event]:
			if path.startswith("platform_core.sdk.aggregates."):
				getattr(aggregates, path.rsplit(".", 1)[1])(doc, event)


def doc_events():
	source = Path(aggregates.__file__).parents[1] / "hooks.py"
	for node in ast.parse(source.read_text()).body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "doc_events" for t in node.targets):
			return ast.literal_eval(node.value)
	raise AssertionError("doc_events is missing")


class AggregateRootTest(unittest.TestCase):
	def setUp(self):
		self.tenants = {"a": Site("V-A", "Open"), "b": Site("V-B", "Approved")}

	def run_on(self, tenant, call, roles=("Visit Manager",)):
		frappe = Frappe(self.tenants[tenant], list(roles))
		with patch.dict("sys.modules", {"frappe": frappe}):
			return call(frappe)

	def snapshot(self):
		return copy.deepcopy({key: site.data for key, site in self.tenants.items()})

	def add(self, tenant, visit, names, version=3, roles=("Visit Manager",)):
		rows = [{"name": name, "service": "Check-up"} for name in names]
		return self.run_on(tenant, lambda f: aggregates.add_rows(VISIT, visit, "services", rows, version), roles)

	def test_cc_p693_a_open_visit_command_adds_linked_rows_and_raises_version_once(self):
		other = self.snapshot()["b"]
		doc = self.add("a", "V-A", ["S1", "S2"])
		self.assertEqual(doc.get("version"), 4)
		self.assertEqual(self.tenants["a"].data[VISIT]["V-A"], {"status": "Open", "version": 4})
		self.assertEqual(sorted(self.tenants["a"].data[SERVICE]), ["S1", "S2"])
		self.assertEqual(self.tenants["b"].data, other)

	def test_cc_p693_a_approved_visit_refuses_a_new_service_row(self):
		before = self.snapshot()
		with self.assertRaises(aggregates.LockedAggregateError):
			self.add("b", "V-B", ["S1"])
		self.assertEqual(self.snapshot(), before)

	def test_command_checks_role_and_version_before_any_write(self):
		before = self.snapshot()
		with self.assertRaises(Denied):
			self.add("a", "V-A", ["S1"], roles=("Guest",))
		with self.assertRaises(aggregates.StaleAggregateError):
			self.add("a", "V-A", ["S1"], version=2)
		self.assertEqual(self.snapshot(), before)

	def test_cc_p693_b_direct_row_api_import_and_ai_action_cannot_skip_the_rule(self):
		before = self.snapshot()

		def client_insert(frappe, flags):
			# frappe.client.insert_doc: a child row is appended to its parent and the parent saved.
			parent = frappe.get_doc(VISIT, "V-B")
			vars(parent.flags).update(flags)
			parent.append("services", {"name": "S9", "parent": "V-B"})
			return parent.save()

		for flags in ({}, {"in_import": True}, {"ignore_permissions": True, "ai_action": True}):
			with self.subTest(flags=flags), self.assertRaises(aggregates.LockedAggregateError):
				self.run_on("b", lambda f, flags=flags: client_insert(f, flags))
		for tenant, visit in (("a", "V-A"), ("b", "V-B")):
			# api/v1.create_doc: the child row is inserted without its parent, even on an open visit.
			with self.subTest(tenant=tenant), self.assertRaises(aggregates.ChildRowOutsideRootError):
				self.run_on(tenant, lambda f, v=visit: Doc(f, SERVICE, {"name": "S8", "parent": v}).insert())
		self.assertEqual(self.snapshot(), before)

	def test_cc_p693_b_failure_halfway_leaves_root_and_rows_unchanged(self):
		before = self.snapshot()
		self.tenants["a"].fail_on_row = "S2"
		with self.assertRaises(WriteFailed):
			self.add("a", "V-A", ["S1", "S2", "S3"])
		self.assertEqual(self.snapshot(), before)
		self.assertEqual(self.tenants["a"].marks, {})

	def test_guard_runs_on_every_save_and_delete(self):
		events = doc_events()["*"]
		self.assertIn("platform_core.sdk.aggregates.guard_document", events["before_validate"])
		self.assertIn("platform_core.sdk.aggregates.guard_document", events["on_trash"])


if __name__ == "__main__":
	unittest.main()
