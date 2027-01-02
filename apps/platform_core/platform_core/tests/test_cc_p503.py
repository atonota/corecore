# SPDX-License-Identifier: MIT
"""CC-P503: `shell/record_edit.py` is split by responsibility without changing its behaviour.

Expected behaviour comes from task CC-P503 and the LIMIT-CC rule in `dev/ai_readiness/file_length.py`:

- CC-P503-A: `record_edit.py` and its parts `record_child_rows.py` and `record_field_rules.py` each
  have at most 999 lines. The old exception for `record_edit.py` is gone from the baseline.
- CC-P503-B: every public name of the old module is still importable from `record_edit`. The split
  child row and field rule classes still use the Frappe runtime, the 400 refusal and the field write
  check of `record_edit`, so a patch on `record_edit` reaches them as before.

The data belongs to the isolated `size_cc_11` sample with two invented companies. No production data
or live service is used.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_cc_p378 import record_edit

REPO = Path(__file__).resolve().parents[4]
SHELL = REPO / "apps/platform_core/platform_core/shell"
BASELINE = REPO / "dev/ai_readiness/file_length_baseline.json"
LIMIT = 999
PARTS = ("record_edit.py", "record_child_rows.py", "record_field_rules.py")
PUBLIC_NAMES = (
	"VersionConflictError", "FIELD_PATTERN", "MAX_NAME_LENGTH", "MAX_VERSION_LENGTH",
	"MAX_SCHEMA_VERSION_LENGTH", "MAX_VALUES", "MAX_CHILD_ROWS", "MAX_VALUES_BYTES",
	"TABLE_FIELDTYPES", "CHILD_ROW_META_KEYS", "SCALAR_TYPES", "PROVINCE_DISTRICT_PAIRS",
	"COUNTRY_FIELDS", "TURKISH_COUNTRY_VALUES", "PLAIN_ADDRESS_FIELDTYPES", "InvalidSaveRequest",
	"SchemaVersionConflict", "invalid", "short_text", "read_values", "check_schema_version",
	"writable_fields", "SubmittedChildRow", "ParsedSaveRequest", "AuthorizedValues",
	"ChildRowAddition", "ChildRowUpdate", "ChildRowDeletion", "ChildTablePlan",
	"RecordSaveRequestReader", "RecordWriteAuthorizer", "check_writable", "ChildRowVersionGuard",
	"ChildTablePlanner", "ChildTableApplier", "unique_field", "RecordProvinceDistrictLinker",
	"is_phone_field", "RecordPhoneStandardizer", "RecordGraphemeLengthGuard", "RecordSaveService",
	"save_record",
)
COMPANY_A_MEMBER = "editor@company-a.size-cc-11.example.test"
COMPANY_B_VIEWER = "viewer@company-b.size-cc-11.example.test"


class _RefusedError(Exception):
	"""Stand-in for the error type that the patched `frappe.throw` receives."""


def _sample_runtime() -> SimpleNamespace:
	def throw(message, exc_type=None):
		raise (exc_type or _RefusedError)(message)

	return SimpleNamespace(
		throw=throw,
		local=SimpleNamespace(response={}),
		flags=SimpleNamespace(in_install=False),
	)


def _incomplete_phone(*_args, **_kwargs) -> str:
	raise ValueError("The phone number is incomplete.")


def _refuse_with_400() -> None:
	raise record_edit.InvalidSaveRequest("The record save parameters are invalid.")


class _AddressMeta:
	name = "SIZE CC11 Customer"

	def get_field(self, fieldname):
		if fieldname in {"province", "district"}:
			return SimpleNamespace(fieldname=fieldname, fieldtype="Data")
		return None


class _InactiveCatalogue:
	def change_province(self, *_args, **_kwargs):
		raise AssertionError("an inactive catalogue is not read")

	def select_district(self, *_args, **_kwargs):
		raise AssertionError("an inactive catalogue is not read")

	def is_catalogue_active(self):
		return False


class TestCCP503LineLimit(unittest.TestCase):
	def test_record_edit_and_its_parts_stay_within_the_line_limit(self):
		for part in PARTS:
			with self.subTest(part=part):
				path = SHELL / part
				self.assertTrue(path.is_file(), f"{part} is missing")
				self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), LIMIT)
		baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["files"]
		self.assertNotIn("apps/platform_core/platform_core/shell/record_edit.py", baseline)


class TestCCP503SameBehaviour(unittest.TestCase):
	def test_public_names_stay_and_split_classes_use_the_record_edit_binding(self):
		for public_name in PUBLIC_NAMES:
			with self.subTest(name=public_name):
				self.assertTrue(hasattr(record_edit, public_name))
		self.assertEqual(record_edit.ChildTablePlanner.__mro__[1].__module__, "platform_core.shell.record_child_rows")
		self.assertEqual(
			record_edit.RecordPhoneStandardizer.__mro__[1].__module__, "platform_core.shell.record_field_rules"
		)

		runtime = _sample_runtime()
		row_with_name = record_edit.SubmittedChildRow(row_name="CC11-ROW-1", row_version=None, fields={})
		table_meta = SimpleNamespace(get_field=lambda _name: SimpleNamespace(options="SIZE CC11 Line"))
		failing_phone = SimpleNamespace(for_storage=_incomplete_phone)
		phone_meta = SimpleNamespace(get_field=lambda _name: SimpleNamespace(fieldtype="Phone", options=None))
		with patch.object(record_edit, "frappe", runtime), patch.object(record_edit, "invalid", _refuse_with_400):
			with self.assertRaises(record_edit.InvalidSaveRequest):
				record_edit.ChildTablePlanner().plan_for_create(table_meta, {"lines": (row_with_name,)})
			with self.assertRaises(record_edit.InvalidSaveRequest):
				record_edit.RecordPhoneStandardizer(failing_phone).prepare(phone_meta, COMPANY_A_MEMBER, {"phone": "05"})
			conflict = SimpleNamespace(doctype="SIZE CC11 Order", name="CC11-ORD-1")
			with self.assertRaises(record_edit.VersionConflictError):
				record_edit.ChildRowVersionGuard().raise_conflict(conflict, "2026-12-31 10:00:00", "conflict")
		self.assertEqual(runtime.local.response["conflict"]["name"], "CC11-ORD-1")

		write_checks = []

		def check_writable(doctype, user, values, *_args, **_kwargs):
			write_checks.append((doctype, user, dict(values)))
			if user == COMPANY_B_VIEWER:
				runtime.throw("Permission denied", PermissionError)

		saved = SimpleNamespace(province="İzmir", district="Bornova", country=None)
		linker = record_edit.RecordProvinceDistrictLinker(_InactiveCatalogue())
		with patch.object(record_edit, "frappe", runtime), patch.object(record_edit, "check_writable", check_writable):
			prepared = linker.prepare(_AddressMeta(), saved, COMPANY_A_MEMBER, {"province": "Ankara"})
			with self.assertRaises(PermissionError):
				linker.prepare(_AddressMeta(), saved, COMPANY_B_VIEWER, {"province": "Ankara"})
		self.assertEqual(prepared, {"province": "Ankara", "district": ""})
		self.assertEqual([user for _doctype, user, _values in write_checks], [COMPANY_A_MEMBER, COMPANY_B_VIEWER])


if __name__ == "__main__":
	unittest.main()
