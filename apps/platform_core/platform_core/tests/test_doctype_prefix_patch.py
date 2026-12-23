# SPDX-License-Identifier: MIT
"""The patch moves three old DocType names to the PLT prefix and keeps their records (AJA-1315)."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests import IntegrationTestCase

APP = Path(__file__).resolve().parents[1]
PATCH = "platform_core.patches.prefix_doctype_names"
RENAMES = {
	"Platform Identity Deletion": "PLT Identity Deletion",
	"Reseller Customer Link": "PLT Reseller Customer Link",
	"Reseller Customer Request": "PLT Reseller Customer Request",
}


def doctype_names_on_disk() -> set[str]:
	names = set()
	for path in APP.glob("*/doctype/*/*.json"):
		record = json.loads(path.read_text(encoding="utf-8"))
		if isinstance(record, dict) and record.get("doctype") == "DocType":
			names.add(record["name"])
	return names


class TestPrefixPatchRules(unittest.TestCase):
	def test_anonymization_uses_migrated_deletion_doctype(self):
		from platform_core.identity.anonymization_scope import DELETION

		self.assertEqual(DELETION, RENAMES["Platform Identity Deletion"])


	def test_patch_runs_before_model_sync(self):
		patches = (APP / "patches.txt").read_text(encoding="utf-8")
		before_sync, after_sync = patches.split("[post_model_sync]", 1)
		self.assertIn(PATCH, before_sync.splitlines())
		self.assertNotIn(PATCH, after_sync.splitlines())

	def test_new_names_are_on_disk_and_old_names_are_gone(self):
		from platform_core.patches import prefix_doctype_names

		self.assertEqual(prefix_doctype_names.RENAMES, RENAMES)
		names = doctype_names_on_disk()
		self.assertTrue(set(RENAMES.values()) <= names, set(RENAMES.values()) - names)
		self.assertFalse(set(RENAMES) & names, set(RENAMES) & names)

	def test_renames_only_an_old_doctype_whose_new_name_is_free(self):
		from platform_core.patches import prefix_doctype_names

		existing = {"Platform Identity Deletion", "PLT Reseller Customer Link"}
		with (
			patch.object(frappe.db, "exists", side_effect=lambda doctype, name: name in existing),
			patch.object(frappe, "rename_doc") as rename,
		):
			prefix_doctype_names.execute()
		rename.assert_called_once_with(
			"DocType", "Platform Identity Deletion", "PLT Identity Deletion", force=True, show_alert=False
		)

	def test_stops_when_old_and_new_doctype_both_exist(self):
		from platform_core.patches import prefix_doctype_names

		existing = {"Reseller Customer Request", "PLT Reseller Customer Request"}
		with (
			patch.object(frappe.db, "exists", side_effect=lambda doctype, name: name in existing),
			patch.object(frappe, "rename_doc") as rename,
			self.assertRaisesRegex(frappe.ValidationError, "Reseller Customer Request"),
		):
			prefix_doctype_names.execute()
		rename.assert_not_called()


class TestPrefixPatchKeepsRecords(IntegrationTestCase):
	"""Rename one DocType back to its old name, store a row, and run the patch like a migration."""

	OLD = "Reseller Customer Request"
	NEW = RENAMES[OLD]

	def test_old_record_is_read_under_the_new_name(self):
		from platform_core.patches import prefix_doctype_names

		name = f"aja1315-{uuid4().hex[:12]}"
		in_patch = frappe.flags.in_patch
		frappe.flags.in_patch = True
		try:
			frappe.rename_doc("DocType", self.NEW, self.OLD, force=True, show_alert=False)
			created_at = frappe.utils.now()
			(
				frappe.qb.into(frappe.qb.DocType(self.OLD))
				.columns("name", "reseller_tenant", "customer_name", "status", "creation", "modified")
				.insert(name, "reseller.example.test", "Example Customer", "Pending", created_at, created_at)
				.run()
			)
			prefix_doctype_names.execute()
			self.assertFalse(frappe.db.exists("DocType", self.OLD))
			self.assertTrue(frappe.db.exists("DocType", self.NEW))
			self.assertEqual(frappe.db.get_value(self.NEW, name, "customer_name"), "Example Customer")
		finally:
			if frappe.db.exists("DocType", self.OLD) and not frappe.db.exists("DocType", self.NEW):
				frappe.rename_doc("DocType", self.OLD, self.NEW, force=True, show_alert=False)
			frappe.db.delete(self.NEW, {"name": name})
			frappe.db.commit()
			frappe.flags.in_patch = in_patch
			frappe.clear_cache(doctype=self.NEW)
