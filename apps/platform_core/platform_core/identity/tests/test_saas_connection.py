# SPDX-License-Identifier: MIT
"""SaaS connection record and the "Panel path" switch (AJA-5886).

Expected behaviour comes from decision note 0024 of the site repository
("identity product account management happens in two places", question 1 and feature 3)
and from the field names fixed by the Team A PO (AJA-5865):

- The identity product keeps one connection record per SaaS owner. A second record is refused.
- `panel_path_enabled` is a yes or no value. A new record starts with `false`.
- `allowed_panel_client_ids` is a list of panel client ids. A new record starts with an empty list.
- No setting closes the "My account" pages. The record has no such field.
- The record lives in the identity product only. No other DocType or custom field copies the two fields.
- Code that reads the record uses one reader: `get_saas_connection`. A missing record reads as closed.
"""

import json
import os

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.identity.atonota.saas_connection import get_saas_connection
from platform_core.identity.tests import helpers as h

DOCTYPE = "PLT SaaS Connection"
OWNER = "test-org-aja5886-a"
OTHER_OWNER = "test-org-aja5886-b"
SWITCH = "panel_path_enabled"
CLIENTS = "allowed_panel_client_ids"
EXPECTED_FIELDS = {"saas_owner", SWITCH, CLIENTS}
DEFINITION_TYPES = ("DocType", "Custom Field")
APPS = os.path.dirname(
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
)


def _create_connection(owner: str = OWNER, **values):
	return frappe.get_doc({"doctype": DOCTYPE, "saas_owner": owner, **values}).insert()


def _clear():
	for owner in (OWNER, OTHER_OWNER):
		if frappe.db.exists(DOCTYPE, owner):
			frappe.delete_doc(DOCTYPE, owner, force=True, ignore_permissions=True)


class TestSaaSConnection(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		_clear()
		self.addCleanup(_clear)

	def test_new_record_starts_with_the_switch_off_and_no_panels(self):
		_create_connection()
		stored = frappe.get_doc(DOCTYPE, OWNER)
		self.assertEqual(stored.get(SWITCH), 0)
		self.assertEqual(frappe.parse_json(stored.get(CLIENTS)), [])

	def test_second_record_for_the_same_owner_is_refused(self):
		_create_connection()
		with self.assertRaises((frappe.DuplicateEntryError, frappe.UniqueValidationError)):
			_create_connection()
		self.assertEqual(frappe.db.count(DOCTYPE, {"saas_owner": OWNER}), 1)

	def test_owners_are_separate(self):
		_create_connection(**{SWITCH: 1, CLIENTS: ["panel-a"]})
		_create_connection(OTHER_OWNER)
		self.assertTrue(get_saas_connection(OWNER)[SWITCH])
		self.assertFalse(get_saas_connection(OTHER_OWNER)[SWITCH])
		self.assertEqual(get_saas_connection(OTHER_OWNER)[CLIENTS], [])

	def test_owner_cannot_be_changed(self):
		doc = _create_connection()
		doc.saas_owner = OTHER_OWNER
		# Naming by field puts the stored owner back before the set-only-once check
		# (frappe/model/document.py, `_sync_autoname_field`). The owner never changes.
		doc.save()
		doc.reload()
		self.assertEqual(doc.saas_owner, OWNER)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"saas_owner": OTHER_OWNER}))

	def test_reader_returns_the_stored_values(self):
		_create_connection(**{SWITCH: 1, CLIENTS: ["panel-a", "panel-b"]})
		self.assertEqual(
			get_saas_connection(OWNER),
			{"saas_owner": OWNER, SWITCH: True, CLIENTS: ["panel-a", "panel-b"]},
		)

	def test_reader_reads_a_missing_record_as_closed(self):
		self.assertEqual(
			get_saas_connection(OWNER),
			{"saas_owner": OWNER, SWITCH: False, CLIENTS: []},
		)

	def test_reader_refuses_an_empty_owner(self):
		for owner in ("", None, "  "):
			with self.subTest(owner=owner), self.assertRaises(frappe.ValidationError):
				get_saas_connection(owner)

	def test_client_list_must_be_a_list_of_non_empty_texts(self):
		for bad_ids in ("panel-a", [""], [" "], [1], {"panel": "a"}):
			with self.subTest(bad_ids=bad_ids), self.assertRaises(frappe.ValidationError):
				_create_connection(**{CLIENTS: bad_ids})
			_clear()

	def test_client_list_is_trimmed_and_has_no_duplicates(self):
		_create_connection(**{CLIENTS: [" panel-a ", "panel-b", "panel-a"]})
		self.assertEqual(get_saas_connection(OWNER)[CLIENTS], ["panel-a", "panel-b"])

	def test_changes_are_recorded_with_old_and_new_value(self):
		doc = _create_connection()
		doc.set(SWITCH, 1)
		# Frappe skips versions in tests unless the save asks for one (`Document._save`).
		doc.save(ignore_version=False)
		version = frappe.get_last_doc("Version", filters={"ref_doctype": DOCTYPE, "docname": OWNER})
		changed = {row[0]: row[1:] for row in json.loads(version.data)["changed"]}
		self.assertEqual(changed[SWITCH], [0, 1])
		self.assertEqual(version.owner, "Administrator")

	def test_record_has_only_the_agreed_fields(self):
		# No field may close the "My account" pages (decision note 0024, question 1, rule 4).
		meta = frappe.get_meta(DOCTYPE)
		fields = {df.fieldname for df in meta.fields if df.fieldtype not in frappe.model.no_value_fields}
		self.assertEqual(fields, EXPECTED_FIELDS)
		self.assertFalse(meta.issingle)
		self.assertTrue(meta.track_changes)

	def test_only_system_manager_can_read_or_write(self):
		roles = {perm.role for perm in frappe.get_meta(DOCTYPE).permissions}
		self.assertEqual(roles, {"System Manager"})
		_create_connection()
		desk_user = h.ensure_user("saas.ornek@example.test", user_type="System User")
		for user in (desk_user, "Guest"):
			for ptype in ("read", "write", "create"):
				with self.subTest(user=user, ptype=ptype):
					self.assertFalse(frappe.has_permission(DOCTYPE, ptype, doc=OWNER, user=user))
		self.assertTrue(frappe.has_permission(DOCTYPE, "write", doc=OWNER, user="Administrator"))

	def test_no_copy_of_the_switch_or_the_list_in_another_doctype(self):
		parents = set(
			frappe.get_all("DocField", filters={"fieldname": ("in", [SWITCH, CLIENTS])}, pluck="parent")
		)
		self.assertEqual(parents, {DOCTYPE})
		self.assertEqual(frappe.get_all("Custom Field", filters={"fieldname": ("in", [SWITCH, CLIENTS])}), [])

	def test_no_copy_in_the_source_of_any_app(self):
		owners = set()
		for folder, dirs, files in os.walk(APPS):
			dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
			for name in files:
				if not name.endswith(".json"):
					continue
				try:
					with open(os.path.join(folder, name), encoding="utf-8") as handle:
						definition = json.load(handle)
				except (OSError, ValueError):
					continue
				if not isinstance(definition, dict) or definition.get("doctype") not in DEFINITION_TYPES:
					continue
				fieldnames = {f.get("fieldname") for f in definition.get("fields", []) if isinstance(f, dict)}
				fieldnames.add(definition.get("fieldname"))
				if fieldnames & {SWITCH, CLIENTS}:
					owners.add(definition.get("name"))
		self.assertEqual(owners, {DOCTYPE})
