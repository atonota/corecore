# SPDX-License-Identifier: MIT
"""CC-P378: save new and edited documents with child table rows through `save_record`.

Expected behaviour comes from task CC-P378 and `contracts/platform_core-collection.openapi.yaml`:

- CC-P378-A: saving a three-line quotation stores all three child rows in sequence (`idx` 1, 2, 3),
  both on a new record save and on a versioned edit that separates row addition, row modification
  and row deletion.
- CC-P378-B: when a member submits a child row field without write permission (or protected by a
  field mask or identity view mask), the save is refused with HTTP 403 and no row changes.
- CC-P378-C: when two members edit the same quotation concurrently, the second save receives an
  HTTP 409 `VersionConflictError` conflict warning and overwrites nothing, including child-row
  edits.
- Boundary guard: referencing a child row `name` from another document (or on a new document) is
  refused with HTTP 400 and changes neither document.

Each test builds its own isolated `cc-p378` trial site with invented quotation data and calls the
real product entry point `platform_core.api.collection.save_record`.
"""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.cc_p378_trial_site import (
	APPROVER_MEMBER,
	EDIT_ONLY_MEMBER,
	FIRST_EDITOR,
	LINE_DOCTYPE,
	PACKAGE,
	QUOTATION_DOCTYPE,
	READ_ONLY_MEMBER,
	REAL_FRAPPE,
	SECOND_EDITOR,
	CC378TrialSite,
	VersionConflictError,
	_three_quotation_lines,
	collection_api,
	error_response,
	record_edit,
	session_locale,
	version_check,
)


class TestCCP378ChildTableSave(unittest.TestCase):
	def test_cc_p378_a_new_three_line_quotation_stores_all_three_rows_in_order(self):
		"""CC-P378-A (new record): saving a three-line quotation stores all three rows in order."""
		site = CC378TrialSite("cc-p378-a-create")

		saved, _response = site.call_save_record(
			FIRST_EDITOR,
			{
				"customer_name": "Anadolu Tekstil A.Ş.",
				"currency": "TRY",
				"items": _three_quotation_lines(),
			},
		)

		self.assertIn(saved["name"], site.quotations)
		stored = site.quotations[saved["name"]]
		self.assertEqual(saved["version"], stored.version())
		self.assertEqual(stored.plain_fields["customer_name"], "Anadolu Tekstil A.Ş.")
		self.assertEqual(len(stored.lines), 3)
		self.assertEqual([line["idx"] for line in stored.lines], [1, 2, 3])
		self.assertEqual(
			[(line["description"], line["quantity"], line["unit_price"]) for line in stored.lines],
			[
				("Bulut Sunucu Paketi", 2, 1500.0),
				("Yedekleme Alanı", 1, 450.0),
				("Kurulum Desteği", 3, 800.0),
			],
		)
		self.assertTrue(all(line["parent"] == saved["name"] for line in stored.lines))
		self.assertEqual(len({line["name"] for line in stored.lines}), 3)

	def test_cc_p378_a_edit_separates_row_update_deletion_and_addition_in_order(self):
		"""CC-P378-A (edit): row update preserves protected fields, omitted row deletes, new row appends."""
		site = CC378TrialSite("cc-p378-a-edit")
		seeded = site.seed_quotation(
			{"customer_name": "Marmara Lojistik A.Ş.", "currency": "TRY"},
			[
				{
					"description": "İlk Kalem",
					"quantity": 2,
					"unit_price": 100.0,
					"approved_discount": 15.0,
					"supplier_code": "SUP-SECRET-1",
				},
				{"description": "Silinecek Kalem", "quantity": 1, "unit_price": 250.0},
				{"description": "Üçüncü Kalem", "quantity": 4, "unit_price": 75.0},
			],
		)
		first_row_name = str(seeded.lines[0]["name"])
		deleted_row_name = str(seeded.lines[1]["name"])
		third_row_name = str(seeded.lines[2]["name"])
		opened_version = seeded.version()

		saved, _response = site.call_save_record(
			FIRST_EDITOR,
			json.dumps(
				{
					"items": [
						{"name": first_row_name, "quantity": 5},
						{"name": third_row_name, "description": "Güncellenen Üçüncü Kalem", "quantity": 6},
						{"description": "Yeni Eklenen Kalem", "quantity": 1, "unit_price": 900.0},
					]
				}
			),
			record_name=seeded.name,
			version=opened_version,
		)

		self.assertNotEqual(saved["version"], opened_version)
		self.assertEqual([line["idx"] for line in seeded.lines], [1, 2, 3])
		self.assertEqual(seeded.lines[0]["name"], first_row_name)
		self.assertEqual(seeded.lines[0]["description"], "İlk Kalem")
		self.assertEqual(seeded.lines[0]["quantity"], 5)
		# Protected higher-permlevel and masked values on the updated row stay intact.
		self.assertEqual(seeded.lines[0]["approved_discount"], 15.0)
		self.assertEqual(seeded.lines[0]["supplier_code"], "SUP-SECRET-1")
		self.assertEqual(seeded.lines[1]["name"], third_row_name)
		self.assertEqual(seeded.lines[1]["description"], "Güncellenen Üçüncü Kalem")
		self.assertNotIn(deleted_row_name, {line["name"] for line in seeded.lines})
		self.assertEqual(seeded.lines[2]["description"], "Yeni Eklenen Kalem")
		self.assertNotIn(seeded.lines[2]["name"], {first_row_name, deleted_row_name, third_row_name})

	def test_cc_p378_b_unwritable_or_masked_child_field_is_refused_and_changes_no_row(self):
		"""CC-P378-B: sending a child field without write permission (or masked) refuses the whole save."""
		site = CC378TrialSite(
			"cc-p378-b",
			sensitivity_policy={
				LINE_DOCTYPE: {
					"tax_identity": {
						"masked": True,
						"visible_trailing_digits": 2,
						"unmasked_roles": ["CC378 Sales Approver"],
					}
				}
			},
		)
		seeded = site.seed_quotation(
			{"customer_name": "Ege Gıda A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		before_lines = copy.deepcopy(seeded.lines)
		before_plain = copy.deepcopy(seeded.plain_fields)
		opened_version = seeded.version()
		first_row_name = str(seeded.lines[0]["name"])

		for forbidden_patch in (
			{"approved_discount": 10.0},
			{"supplier_code": "SUP-NEW"},
			{"tax_identity": "1234567890"},
		):
			with self.subTest(forbidden=forbidden_patch):
				with self.assertRaises(site.permission_error):
					site.call_save_record(
						FIRST_EDITOR,
						{
							"customer_name": "Değişmemeli",
							"items": [
								{"name": first_row_name, "quantity": 99, **forbidden_patch},
								{"name": str(seeded.lines[1]["name"]), "quantity": 1},
								{"name": str(seeded.lines[2]["name"]), "quantity": 3},
							],
						},
						record_name=seeded.name,
						version=opened_version,
					)
				self.assertEqual(seeded.lines, before_lines)
				self.assertEqual(seeded.plain_fields, before_plain)
				self.assertEqual(seeded.saves, 0)

		# The same check blocks a new quotation save before any document or row is inserted.
		with self.assertRaises(site.permission_error):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"customer_name": "Yeni Yetkisiz Teklif",
					"items": [
						{"description": "Kalem 1", "quantity": 1, "unit_price": 100.0},
						{"description": "Kalem 2", "quantity": 2, "approved_discount": 25.0},
						{"description": "Kalem 3", "quantity": 1, "unit_price": 50.0},
					],
				},
			)
		self.assertEqual(list(site.quotations), [seeded.name])

	def test_cc_p378_c_concurrent_edits_by_two_members_return_conflict_on_second_save(self):
		"""CC-P378-C: two members open the same quotation; the second save gets HTTP 409 conflict."""
		site = CC378TrialSite("cc-p378-c")
		seeded = site.seed_quotation(
			{"customer_name": "Karadeniz Denizcilik A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		shared_version = seeded.version()
		row_names = [str(line["name"]) for line in seeded.lines]

		first_saved, _first_resp = site.call_save_record(
			FIRST_EDITOR,
			{
				"items": [
					{"name": row_names[0], "quantity": 10},
					{"name": row_names[1], "quantity": 1},
					{"name": row_names[2], "quantity": 3},
				]
			},
			record_name=seeded.name,
			version=shared_version,
		)
		after_first_lines = copy.deepcopy(seeded.lines)

		with self.assertRaises(VersionConflictError) as conflict_ctx:
			site.call_save_record(
				SECOND_EDITOR,
				{
					"items": [
						{"name": row_names[0], "quantity": 2},
						{"name": row_names[1], "quantity": 8},
					]
				},
				record_name=seeded.name,
				version=shared_version,
			)

		self.assertEqual(conflict_ctx.exception.http_status_code, 409)
		self.assertEqual(seeded.lines, after_first_lines)
		self.assertEqual(seeded.version(), first_saved["version"])
		self.assertEqual(seeded.saves, 1)

		# Out-of-band child row timestamp newer than the opened version also triggers conflict.
		latest_parent_version = seeded.version()
		newer_row_stamp = site.advance_clock()
		seeded.lines[1]["modified"] = newer_row_stamp
		with self.assertRaises(VersionConflictError) as row_conflict_ctx:
			site.call_save_record(
				SECOND_EDITOR,
				{"items": [{"name": row_names[1], "quantity": 77}]},
				record_name=seeded.name,
				version=latest_parent_version,
			)
		self.assertEqual(row_conflict_ctx.exception.http_status_code, 409)
		self.assertEqual(seeded.lines[1]["quantity"], 1)
		conflict_payload = site.last_response.get("conflict")
		self.assertEqual(
			conflict_payload,
			{
				"code": "VersionConflictError",
				"doctype": QUOTATION_DOCTYPE,
				"name": seeded.name,
				"current_version": str(newer_row_stamp),
			},
		)

		# Reloading the reported current_version allows the member to save cleanly without deadlock.
		recovered_save, _recovered_resp = site.call_save_record(
			SECOND_EDITOR,
			{
				"items": [
					{"name": row_names[0], "quantity": 10},
					{"name": row_names[1], "quantity": 77},
					{"name": row_names[2], "quantity": 3},
				]
			},
			record_name=seeded.name,
			version=str(newer_row_stamp),
		)
		self.assertGreater(recovered_save["version"], str(newer_row_stamp))
		self.assertEqual(seeded.lines[1]["quantity"], 77)

	def test_foreign_document_row_name_is_refused_on_edit_and_create(self):
		"""Boundary: a child row `name` from another quotation cannot be modified or hijacked."""
		site = CC378TrialSite("cc-p378-foreign-row")
		first_quotation = site.seed_quotation(
			{"customer_name": "Birinci Müşteri", "currency": "TRY"},
			_three_quotation_lines(),
		)
		other_quotation = site.seed_quotation(
			{"customer_name": "İkinci Müşteri", "currency": "TRY"},
			[{"description": "Başka Belge Kalemi", "quantity": 1, "unit_price": 500.0}],
		)
		foreign_row_name = str(other_quotation.lines[0]["name"])
		first_before = copy.deepcopy(first_quotation.lines)
		other_before = copy.deepcopy(other_quotation.lines)

		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"items": [
						{"name": str(first_quotation.lines[0]["name"]), "quantity": 2},
						{"name": foreign_row_name, "quantity": 999},
					]
				},
				record_name=first_quotation.name,
				version=first_quotation.version(),
			)

		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"customer_name": "Yeni Teklif",
					"items": [{"name": foreign_row_name, "description": "Sızma", "quantity": 1}],
				},
			)

		self.assertEqual(first_quotation.lines, first_before)
		self.assertEqual(other_quotation.lines, other_before)
		self.assertEqual(set(site.quotations), {first_quotation.name, other_quotation.name})

	def test_viewer_without_create_permission_cannot_create_quotation(self):
		"""Creating a new quotation requires `create` permission even when `write` is granted."""
		site = CC378TrialSite("cc-p378-no-create")
		for member in (READ_ONLY_MEMBER, EDIT_ONLY_MEMBER):
			with self.subTest(member=member), self.assertRaises(site.permission_error):
				site.call_save_record(
					member,
					{"customer_name": "Yetkisiz Kayıt", "items": _three_quotation_lines()},
				)
		self.assertEqual(site.quotations, {})

	def test_child_row_validation_nfc_masks_bounds_and_per_row_version(self):
		"""Child rows enforce masked placeholder refusal, NFC normalization, number bounds and row version."""
		site = CC378TrialSite(
			"cc-p378-row-guards",
			sensitivity_policy={
				LINE_DOCTYPE: {
					"tax_identity": {
						"masked": True,
						"visible_trailing_digits": 2,
						"unmasked_roles": ["CC378 Sales Approver"],
					}
				}
			},
		)
		seeded = site.seed_quotation(
			{"customer_name": "Akdeniz Enerji A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		first_row_name = str(seeded.lines[0]["name"])
		second_row_name = str(seeded.lines[1]["name"])

		# Even an unmasked approver cannot overwrite a sensitive child field with masked display text.
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				APPROVER_MEMBER,
				{"items": [{"name": first_row_name, "tax_identity": "********90"}]},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Partial name/version pairs, duplicate row names, read-only child fields and system columns fail 400.
		for bad_form in (
			({"customer_name": "Eksik Sürüm"}, seeded.name, None),
			({"customer_name": "Eksik Ad"}, None, seeded.version()),
			(
				{"items": [{"name": first_row_name, "quantity": 1}, {"name": first_row_name, "quantity": 2}]},
				seeded.name,
				seeded.version(),
			),
			({"items": [{"name": first_row_name, "line_total": 999.0}]}, seeded.name, seeded.version()),
			({"items": [{"name": first_row_name, "parent": "OTHER"}]}, seeded.name, seeded.version()),
		):
			payload, target_name, target_version = bad_form
			with self.subTest(payload=payload), self.assertRaises(record_edit.InvalidSaveRequest):
				site.call_save_record(
					FIRST_EDITOR,
					payload,
					record_name=target_name,
					version=target_version,
				)

		# Child number bounds run after write permission checks and refuse quantity < 1 with HTTP 417.
		with self.assertRaises(record_edit.number_bounds.NumberOutOfRange):
			site.call_save_record(
				FIRST_EDITOR,
				{"items": [{"name": first_row_name, "quantity": 0}]},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Per-row version mismatch raises VersionConflictError (409).
		with self.assertRaises(VersionConflictError):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"items": [
						{
							"name": first_row_name,
							"version": "2026-01-01 00:00:00.000000",
							"quantity": 3,
						}
					]
				},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Decomposed NFD text in a child row is normalized to NFC, and clearing all rows deletes them.
		decomposed_text = "Kafe\u0301 Hizmeti"
		site.call_save_record(
			FIRST_EDITOR,
			{"items": [{"name": second_row_name, "description": decomposed_text, "quantity": 4}]},
			record_name=seeded.name,
			version=seeded.version(),
		)
		self.assertEqual(len(seeded.lines), 1)
		self.assertEqual(seeded.lines[0]["name"], second_row_name)
		self.assertEqual(seeded.lines[0]["description"], "Kaf\u00e9 Hizmeti")

		site.call_save_record(
			FIRST_EDITOR,
			{"items": []},
			record_name=seeded.name,
			version=seeded.version(),
		)
		self.assertEqual(seeded.lines, [])

	def test_explicit_user_mask_and_shared_write_level_on_table_field(self):
		"""Direct `check_writable` enforces `user` masks and shared write access on table fields."""
		site = CC378TrialSite("cc-p378-explicit-mask")
		for meta in site.metas.values():
			meta.current_session_user = "Administrator"
		shared_writers: set[str] = set()

		def admin_throw(message: str, exc_type=None):
			chosen = exc_type or site.validation_error
			raise chosen(message)

		def get_shared(doctype: str, target_user: str, rights=None, limit: int = 1):
			if doctype == QUOTATION_DOCTYPE and "write" in (rights or ()) and target_user in shared_writers:
				return ["CC378-QTN-0001"]
			return []

		admin_runtime = SimpleNamespace(
			conf=site.conf,
			session=SimpleNamespace(user="Administrator"),
			local=SimpleNamespace(site=site.site_name, response={}, response_headers={}),
			share=SimpleNamespace(get_shared=get_shared),
			get_meta=lambda doctype: site.metas[doctype],
			get_roles=lambda account=None: list(site.user_roles.get(account or "", [])),
			_=lambda text, lang=None, context=None: text,
			throw=admin_throw,
			PermissionError=site.permission_error,
			ValidationError=site.validation_error,
		)
		with (
			patch.object(record_edit, "frappe", admin_runtime),
			patch.object(record_edit, "get_permitted_fields", site.permitted_columns),
			patch.object(record_edit.number_bounds, "frappe", admin_runtime),
			patch.object(session_locale, "frappe", admin_runtime),
		):
			with self.assertRaises(site.permission_error):
				record_edit.check_writable(
					QUOTATION_DOCTYPE,
					FIRST_EDITOR,
					{"items": [{"description": "Kalem", "supplier_code": "SUP-HIDDEN"}]},
					creating=True,
				)
			with self.assertRaises(site.permission_error):
				record_edit.check_writable(
					QUOTATION_DOCTYPE,
					READ_ONLY_MEMBER,
					{"items": []},
				)
			shared_writers.add(READ_ONLY_MEMBER)
			record_edit.check_writable(
				QUOTATION_DOCTYPE,
				READ_ONLY_MEMBER,
				{"items": []},
			)


if __name__ == "__main__":
	unittest.main()
