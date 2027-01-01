# SPDX-License-Identifier: MIT
"""CC-164: mask identity values in views and keep raw identity values out of list exports.

Expected behaviour comes from task CC-164:

- Field sensitivity and permitted trailing digits are read through a policy service.
- Services are structured with object-oriented classes and constructor injection.
- CC-164-A ("synthetic identity value" sample): running the view read for a restricted role
  returns only the permitted last two digits of the synthetic identity.
- CC-164-B ("exporting list to file" sample): tested in its own isolated cc-164 sandbox;
  raw identity never enters the exported CSV output.

Each test builds its own isolated cc-164 sandbox (separate site, DocType, users, roles,
policy configuration and records), so CC-164-A and CC-164-B share no state. Both behaviours
are exercised from the product HTTP entry points `platform_core.api.collection.list_records`
and `platform_core.api.collection.export_list`.
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

# The harness names stay importable from this module as before the split.
from platform_core.tests.cc_164_sandbox import (
	HAS_PYDANTIC,
	HAS_PYPIKA,
	PACKAGE,
	REAL_FRAPPE,
	CC164Sandbox,
	FakeField,
	FakeMeta,
	MissingDocumentError,
	PermissionDeniedError,
	RecordingSensitivityPolicy,
	StaticRoleService,
	ValidationFailedError,
	collection_api,
	collection_mod,
	company_limit,
	list_export_mod,
	metadata_mod,
	metadata_policy,
	record_edit_mod,
	session_locale,
	shell_api,
	subscription_mod,
	version_check_mod,
)


class TestCC164ViewMasking(unittest.TestCase):
	"""CC-164-A runs in its own isolated cc-164 view sandbox."""

	SYNTHETIC_IDENTITY_ONE = "90000000142"
	SYNTHETIC_IDENTITY_TWO = "90000000789"
	RESTRICTED_USER = "cc164a-restricted@example.test"
	AUDITOR_USER = "cc164a-auditor@example.test"
	DOCTYPE = "CC164 View Profile"

	def _make_view_sandbox(self, *, visible_tail_digits: int = 2) -> CC164Sandbox:
		meta = FakeMeta(
			self.DOCTYPE,
			[
				{"fieldname": "full_name", "fieldtype": "Data", "label": "Full Name", "in_list_view": 1},
				{
					"fieldname": "identity_number",
					"fieldtype": "Data",
					"label": "Identity Number",
					"in_list_view": 1,
				},
				{"fieldname": "department", "fieldtype": "Data", "label": "Department", "in_list_view": 1},
			],
		)
		records = [
			{
				"name": "CC164-VIEW-0001",
				"full_name": "Deneme Katilimcisi Bir",
				"identity_number": self.SYNTHETIC_IDENTITY_ONE,
				"department": "Operasyon",
				"creation": "2026-12-25 10:00:00.000000",
				"modified": "2026-12-25 10:05:00.000000",
			},
			{
				"name": "CC164-VIEW-0002",
				"full_name": "Deneme Katilimcisi Iki",
				"identity_number": self.SYNTHETIC_IDENTITY_TWO,
				"department": "Destek",
				"creation": "2026-12-25 10:01:00.000000",
				"modified": "2026-12-25 10:06:00.000000",
			},
		]
		return CC164Sandbox(
			"cc164-a.example.test",
			meta,
			records,
			user_roles={
				self.RESTRICTED_USER: ["CC164 Restricted Viewer"],
				self.AUDITOR_USER: ["CC164 Identity Auditor"],
			},
			sensitivity_policy={
				self.DOCTYPE: {
					"identity_number": {
						"visible_tail_digits": visible_tail_digits,
						"unmasked_roles": ["CC164 Identity Auditor"],
					}
				}
			},
		)

	def test_cc_164_a_restricted_role_sees_only_last_two_digits_in_view(self):
		"""CC-164-A: with a synthetic identity sample, a restricted role sees only the last two digits."""
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		rows = sandbox.call_list_records(
			self.RESTRICTED_USER,
			fields=json.dumps(["name", "full_name", "identity_number", "department"]),
		)

		self.assertEqual(
			rows,
			[
				{
					"name": "CC164-VIEW-0001",
					"full_name": "Deneme Katilimcisi Bir",
					"identity_number": "*********42",
					"department": "Operasyon",
				},
				{
					"name": "CC164-VIEW-0002",
					"full_name": "Deneme Katilimcisi Iki",
					"identity_number": "*********89",
					"department": "Destek",
				},
			],
		)
		serialized = json.dumps(rows)
		self.assertNotIn(self.SYNTHETIC_IDENTITY_ONE, serialized)
		self.assertNotIn(self.SYNTHETIC_IDENTITY_TWO, serialized)
		self.assertNotIn("900000001", serialized)
		self.assertNotIn("900000007", serialized)
		self.assertEqual([ch for ch in rows[0]["identity_number"] if ch.isdigit()], ["4", "2"])
		self.assertEqual([ch for ch in rows[1]["identity_number"] if ch.isdigit()], ["8", "9"])

	def test_cc_164_a_authorized_role_in_policy_sees_full_identity_in_view(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		rows = sandbox.call_list_records(
			self.AUDITOR_USER,
			fields=json.dumps(["name", "identity_number"]),
		)

		self.assertEqual(
			rows,
			[
				{"name": "CC164-VIEW-0001", "identity_number": self.SYNTHETIC_IDENTITY_ONE},
				{"name": "CC164-VIEW-0002", "identity_number": self.SYNTHETIC_IDENTITY_TWO},
			],
		)

	def test_cc_164_a_policy_controls_permitted_trailing_digits(self):
		for tail_count, expected_first in ((0, "***********"), (2, "*********42"), (4, "*******0142")):
			sandbox = self._make_view_sandbox(visible_tail_digits=tail_count)
			with self.subTest(tail_count=tail_count):
				rows = sandbox.call_list_records(
					self.RESTRICTED_USER,
					fields=json.dumps(["identity_number"]),
				)
				self.assertEqual(rows[0]["identity_number"], expected_first)

	def test_cc_164_a_restricted_role_cannot_probe_raw_identity_via_filter_or_sort(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		for forbidden_params in (
			{"fields": json.dumps(["full_name"]), "filters": json.dumps({"identity_number": self.SYNTHETIC_IDENTITY_ONE})},
			{"fields": json.dumps(["full_name"]), "filters": json.dumps([["identity_number", "like", "900%"]])},
			{"fields": json.dumps(["full_name"]), "order_by": "identity_number asc"},
		):
			with self.subTest(forbidden_params=forbidden_params), self.assertRaises(PermissionDeniedError):
				sandbox.call_list_records(self.RESTRICTED_USER, **forbidden_params)

		with self.assertRaises(PermissionDeniedError):
			sandbox.call_group_summary(self.RESTRICTED_USER, group_by="identity_number")
		with self.assertRaises(PermissionDeniedError):
			sandbox.call_group_summary(
				self.RESTRICTED_USER,
				group_by="department",
				filters=json.dumps([["identity_number", "like", "900%"]]),
			)

	def test_cc_164_a_restricted_role_gets_read_only_schema_and_cannot_overwrite_masked_field(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		restricted_schema = sandbox.call_get_doctype(self.RESTRICTED_USER)["schema"]
		fields_by_name = {entry["fieldname"]: entry for entry in restricted_schema["fields"]}
		self.assertTrue(fields_by_name["identity_number"]["read_only"])

		with self.assertRaises(PermissionDeniedError):
			sandbox.call_save_record(
				self.RESTRICTED_USER,
				"CC164-VIEW-0001",
				{"identity_number": "90000000999"},
			)
		with self.assertRaises(ValidationFailedError):
			sandbox.call_save_record(
				self.AUDITOR_USER,
				"CC164-VIEW-0001",
				{"identity_number": "*********42"},
			)
		self.assertEqual(sandbox.records[0]["identity_number"], self.SYNTHETIC_IDENTITY_ONE)


class TestCC164ListExportIsolation(unittest.TestCase):
	"""CC-164-B runs in its own separate cc-164 export sandbox, isolated from CC-164-A."""

	EXPORT_SYNTHETIC_ID_FIRST = "88000000317"
	EXPORT_SYNTHETIC_ID_SECOND = "88000000654"
	RESTRICTED_EXPORTER = "cc164b-restricted@example.test"
	AUDITOR_EXPORTER = "cc164b-auditor@example.test"
	EXPORT_DOCTYPE = "CC164 Export Directory"

	def _make_export_sandbox(self, *, autoname: str = "hash", export_tail_digits: int | None = None) -> CC164Sandbox:
		rule_entry: dict[str, object] = {
			"visible_tail_digits": 2,
			"unmasked_roles": ["CC164 Identity Auditor"],
		}
		if export_tail_digits is not None:
			rule_entry["export_tail_digits"] = export_tail_digits
		meta = FakeMeta(
			self.EXPORT_DOCTYPE,
			[
				{"fieldname": "full_name", "fieldtype": "Data", "label": "Full Name", "in_list_view": 1},
				{
					"fieldname": "national_identifier",
					"fieldtype": "Data",
					"label": "National Identifier",
					"in_list_view": 1,
				},
				{"fieldname": "city", "fieldtype": "Data", "label": "City", "in_list_view": 1},
			],
			autoname=autoname,
		)
		first_record_id = (
			self.EXPORT_SYNTHETIC_ID_FIRST if autoname == "field:national_identifier" else "CC164-EXP-0001"
		)
		second_record_id = (
			self.EXPORT_SYNTHETIC_ID_SECOND if autoname == "field:national_identifier" else "CC164-EXP-0002"
		)
		records = [
			{
				"name": first_record_id,
				"full_name": "Aktarim Kaydi Bir",
				"national_identifier": self.EXPORT_SYNTHETIC_ID_FIRST,
				"city": "Ankara",
				"creation": "2026-12-25 11:00:00.000000",
				"modified": "2026-12-25 11:05:00.000000",
			},
			{
				"name": second_record_id,
				"full_name": "Aktarim Kaydi Iki",
				"national_identifier": self.EXPORT_SYNTHETIC_ID_SECOND,
				"city": "Izmir",
				"creation": "2026-12-25 11:01:00.000000",
				"modified": "2026-12-25 11:06:00.000000",
			},
		]
		return CC164Sandbox(
			"cc164-b.example.test",
			meta,
			records,
			user_roles={
				self.RESTRICTED_EXPORTER: ["CC164 Restricted Viewer"],
				self.AUDITOR_EXPORTER: ["CC164 Identity Auditor"],
			},
			sensitivity_policy={
				self.EXPORT_DOCTYPE: {
					"national_identifier": rule_entry,
				}
			},
		)

	def test_cc_164_b_list_export_never_writes_raw_identity_into_file(self):
		"""CC-164-B: exporting the list to a file never puts the raw identity into the CSV output."""
		sandbox = self._make_export_sandbox()

		for account in (self.RESTRICTED_EXPORTER, self.AUDITOR_EXPORTER):
			with self.subTest(account=account):
				csv_text, csv_rows = sandbox.call_export_list(account)
				self.assertEqual(csv_rows[0], ["ID", "Full Name", "National Identifier", "City"])
				self.assertEqual(
					csv_rows[1:],
					[
						["CC164-EXP-0001", "Aktarim Kaydi Bir", "*********17", "Ankara"],
						["CC164-EXP-0002", "Aktarim Kaydi Iki", "*********54", "Izmir"],
					],
				)
				self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
				self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)
				self.assertNotIn("880000003", csv_text)
				self.assertNotIn("880000006", csv_text)

	def test_cc_164_b_explicit_fields_export_still_masks_identity_and_blocks_filter_or_sort(self):
		sandbox = self._make_export_sandbox(export_tail_digits=0)

		csv_text, csv_rows = sandbox.call_export_list(
			self.RESTRICTED_EXPORTER,
			fields=json.dumps(["full_name", "national_identifier"]),
		)
		self.assertEqual(
			csv_rows,
			[
				["Full Name", "National Identifier"],
				["Aktarim Kaydi Bir", "***********"],
				["Aktarim Kaydi Iki", "***********"],
			],
		)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)

		for forbidden_export in (
			{"filters": json.dumps([["national_identifier", "like", "880%"]])},
			{"sort": "national_identifier"},
		):
			with self.subTest(forbidden_export=forbidden_export), self.assertRaises(PermissionDeniedError):
				sandbox.call_export_list(self.RESTRICTED_EXPORTER, **forbidden_export)

	def test_cc_164_b_record_id_built_from_sensitive_field_never_leaks_raw_identity_in_export(self):
		sandbox = self._make_export_sandbox(autoname="field:national_identifier")

		csv_text, csv_rows = sandbox.call_export_list(self.RESTRICTED_EXPORTER)

		self.assertEqual(csv_rows[0], ["Full Name", "National Identifier", "City"])
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)
		with self.assertRaises(PermissionDeniedError):
			sandbox.call_export_list(
				self.RESTRICTED_EXPORTER,
				fields=json.dumps(["name", "full_name"]),
			)


class TestCC164ConstructorServicesAndEdgeCases(unittest.TestCase):
	"""OOP constructor injection, fail-closed policy parsing and short/formatted value tests."""

	def test_constructor_injected_services_drive_masking_decisions(self):
		rule = shell_api.FieldSensitivityRule(
			visible_tail_digits=2,
			unmasked_roles=frozenset({"CC164 Identity Auditor"}),
		)
		policy_double = RecordingSensitivityPolicy({("CC164 Member", "identity_code"): rule})
		role_double = StaticRoleService(
			{
				"restricted@example.test": {"CC164 Restricted Viewer"},
				"auditor@example.test": {"CC164 Identity Auditor"},
			}
		)
		formatter = shell_api.IdentityTailFormatter(mask_char="*")
		masker = shell_api.IdentityViewMasker(
			policy=policy_double,
			role_reader=role_double,
			formatter=formatter,
		)

		masked_for_restricted = masker.mask_field_for_view(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"restricted@example.test",
		)
		unmasked_for_auditor = masker.mask_field_for_view(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"auditor@example.test",
		)
		masked_in_export_for_auditor = masker.mask_field_for_export(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"auditor@example.test",
		)

		self.assertEqual(masked_for_restricted, "********35")
		self.assertEqual(unmasked_for_auditor, "ID-7700-0035")
		self.assertEqual(masked_in_export_for_auditor, "********35")
		self.assertIn(("CC164 Member", "identity_code"), policy_double.lookups)
		self.assertEqual(role_double.queries, ["restricted@example.test", "auditor@example.test"])

	def test_short_empty_and_malformed_policy_values_fail_closed(self):
		formatter = shell_api.IdentityTailFormatter()
		self.assertIsNone(formatter.mask(None, 2))
		self.assertEqual(formatter.mask("", 2), "")
		self.assertEqual(formatter.mask("   ", 2), "")
		# Short values at or below visible_tail_digits never reveal themselves unmasked.
		self.assertEqual(formatter.mask("42", 2), "**")
		self.assertEqual(formatter.mask("7", 2), "*")
		self.assertEqual(formatter.mask(90000000142, 2), "*********42")

		# Out-of-range policy configuration fails closed to zero visible digits instead of leaking raw text.
		policy = shell_api.StaticFieldSensitivityPolicy(
			{
				"CC164 Sample": {
					"bad_tail": {"visible_tail_digits": 11},
					"shorthand_list_like": True,
					"explicit_plain": False,
				}
			}
		)
		masker = shell_api.IdentityViewMasker(
			policy=policy,
			role_reader=StaticRoleService({"restricted@example.test": {"Viewer"}}),
		)
		self.assertEqual(
			masker.mask_field_for_view("CC164 Sample", "bad_tail", "90000000142", "restricted@example.test"),
			"***********",
		)
		self.assertEqual(
			masker.mask_field_for_view(
				"CC164 Sample", "shorthand_list_like", "90000000142", "restricted@example.test"
			),
			"*********42",
		)
		self.assertEqual(
			masker.mask_field_for_view(
				"CC164 Sample", "explicit_plain", "ORD-2026-01", "restricted@example.test"
			),
			"ORD-2026-01",
		)

	def test_site_module_hook_applies_only_when_module_is_enabled_on_site(self):
		hook_policy = {"CC164 Plugin Record": {"identity_code": {"visible_tail_digits": 2}}}
		enabled_site_frappe = SimpleNamespace(
			conf={"sdk_enabled_apps": ["cc164_plugin"]},
			get_installed_apps=lambda: ["frappe", "platform_core", "cc164_plugin"],
			get_hooks=lambda hook_name, app_name=None: (
				hook_policy if hook_name == "shell_field_sensitivity" and app_name == "cc164_plugin" else []
			),
			get_roles=lambda account: ["CC164 Restricted Viewer"],
		)
		disabled_site_frappe = SimpleNamespace(
			conf={"sdk_enabled_apps": []},
			get_installed_apps=lambda: ["frappe", "platform_core", "cc164_plugin"],
			get_hooks=enabled_site_frappe.get_hooks,
			get_roles=lambda account: ["CC164 Restricted Viewer"],
		)

		with patch.object(session_locale, "frappe", enabled_site_frappe):
			masker = shell_api.IdentityViewMasker()
			self.assertEqual(
				masker.mask_field_for_view(
					"CC164 Plugin Record", "identity_code", "90000000142", "viewer@example.test"
				),
				"*********42",
			)

		with patch.object(session_locale, "frappe", disabled_site_frappe):
			masker = shell_api.IdentityViewMasker()
			self.assertEqual(
				masker.mask_field_for_view(
					"CC164 Plugin Record", "identity_code", "90000000142", "viewer@example.test"
				),
				"90000000142",
			)

	def test_constructors_reject_invalid_collaborators(self):
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(policy="not-a-policy")
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(role_reader="not-a-role-reader")
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(formatter="not-a-formatter")
		with self.assertRaises(ValueError):
			shell_api.FieldSensitivityRule(visible_tail_digits=9)
		with self.assertRaises(ValueError):
			shell_api.FieldSensitivityRule(visible_tail_digits=-1)


if __name__ == "__main__":
	unittest.main()
