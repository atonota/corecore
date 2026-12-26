# SPDX-License-Identifier: MIT
"""CC-162: Turkish phone numbers are standardized to +90 without inventing missing digits.

Expected behaviour comes from task CC-162:

- CC-162-A: saving a valid synthetic local mobile number in a `TR` region session stores the
  canonical `+90` form on the record while keeping the human-readable display form separate.
- CC-162-B: saving an incomplete phone number with a missing digit is refused; no digit is
  invented or padded onto the stored value.

Each test builds its own `CC162Sandbox` with its own site, user, DocType and database row, so the
valid synthetic mobile sample and the missing-digit sample share no state. Saving runs through the
product entry point `platform_core.api.collection.save_record`.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework and driver boundaries when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	class ValidationError(Exception):
		pass

	class TimestampMismatchError(ValidationError):
		pass

	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "Europe/Istanbul")
	frappe_mod = _module(
		"frappe",
		whitelist=decorator,
		has_permission=lambda kind, action, doc, user: kind == "User" and action == "read" and doc == user,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		TimestampMismatchError=TimestampMismatchError,
		utils=frappe_utils,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=None,
		),
		"frappe.desk": _module("frappe.desk"),
		"frappe.desk.desktop": _module("frappe.desk.desktop", get_workspaces=None),
		"frappe.desk.doctype": _module("frappe.desk.doctype"),
		"frappe.desk.doctype.sidebar": _module("frappe.desk.doctype.sidebar"),
		"frappe.desk.doctype.sidebar.sidebar": _module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=None,
			resolve_sidebar=None,
		),
		"frappe.desk.utils": _module("frappe.desk.utils", is_item_allowed=None),
		"frappe.locale": _module(
			"frappe.locale",
			get_date_format=None,
			get_first_day_of_the_week=None,
			get_locale_value=None,
			get_time_format=None,
		),
		"frappe.translate": _module("frappe.translate", get_all_languages=None),
		"requests": _module("requests", post=None, RequestException=OSError),
		"redis": _module("redis"),
		"redis.exceptions": _module("redis.exceptions", ConnectionError=OSError, TimeoutError=TimeoutError),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
	}


def _load():
	names = (
		"platform_core.api.collection",
		"platform_core.shell.record_edit",
		"platform_core.shell.session_locale",
		"platform_core.shell.api",
		"platform_core.version_check",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


collection_api, record_edit, session_locale, shell_api, version_check = _load()


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""Isolated DocType metadata for one CC-162 sandbox."""

	def __init__(self, doctype: str):
		self.name = doctype
		self.istable = 0
		self.fields = [
			Field(fieldname="contact_title", fieldtype="Data", options=None, permlevel=0, read_only=0),
			Field(fieldname="mobile_phone", fieldtype="Phone", options=None, permlevel=0, read_only=0),
			Field(fieldname="secondary_phone", fieldtype="Data", options="Phone", permlevel=0, read_only=0),
		]

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class FakeTable:
	"""One stored record inside an isolated CC-162 sandbox."""

	def __init__(self, name: str, initial_fields: dict):
		self.name = name
		self.stored = dict(initial_fields)
		self.modified = datetime(2026, 12, 25, 10, 0, 0, 120000)
		self.saves = 0

	def version(self) -> str:
		return str(self.modified)


class FakeDoc:
	def __init__(self, doctype: str, table: FakeTable):
		self._table = table
		self.doctype = doctype
		self.name = table.name
		self.modified = table.modified
		self.__dict__.update(table.stored)

	def check_permission(self, permission_type: str):
		if permission_type != "write":
			raise AssertionError(permission_type)

	def update(self, changed_fields: dict):
		self.__dict__.update(changed_fields)

	def save(self):
		self._table.stored.update({key: getattr(self, key) for key in self._table.stored})
		self._table.modified = self._table.modified + timedelta(seconds=5)
		self._table.saves += 1
		self.modified = self._table.modified


class CC162Sandbox:
	"""Isolated cc-162 trial arena with its own site, user, region, DocType and database row."""

	def __init__(
		self,
		case_label: str,
		*,
		region: str | None = "TR",
		user_language: str | None = "en-GB",
		initial_phone: str = "",
	):
		slug = case_label.lower()
		self.site = f"cc162-{slug}.localhost"
		self.user = f"cc162-{slug}@example.test"
		self.doctype = f"CC162 Contact Sample {case_label}"
		self.record_name = f"CC162-{case_label}-0001"
		self.region = region
		self.user_language = user_language
		self.meta = FakeMeta(self.doctype)
		self.table = FakeTable(
			self.record_name,
			{
				"contact_title": f"Sample {case_label}",
				"mobile_phone": initial_phone,
				"secondary_phone": "",
			},
		)

	def _fake_db(self):
		region = self.region
		user = self.user
		user_language = self.user_language

		def get_default(key, parent="__default"):
			if key == "market" and parent in (user, "__default"):
				return region
			if key == "billing_country":
				return region
			return None

		def get_value(doctype, name, fieldname):
			if (doctype, name, fieldname) == ("User", user, "language"):
				return user_language
			return None

		def get_single_value(doctype, fieldname):
			if (doctype, fieldname) == ("System Settings", "language"):
				return user_language
			if (doctype, fieldname) == ("System Settings", "country"):
				return "Türkiye" if region == "TR" else None
			return None

		return SimpleNamespace(
			get_default=get_default,
			get_value=get_value,
			get_single_value=get_single_value,
		)

	def save_form(self, changed_fields: dict) -> dict:
		table = self.table
		meta = self.meta
		doctype = self.doctype
		user = self.user
		opened_version = table.version()

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		def get_doc(target_doctype, target_name, for_update=False):
			if (target_doctype, target_name, for_update) != (doctype, table.name, True):
				raise AssertionError((target_doctype, target_name, for_update))
			return FakeDoc(doctype, table)

		def permitted(target_doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			if (target_doctype, user, permission_type) != (doctype, self.user, "write"):
				raise AssertionError((target_doctype, user, permission_type))
			return ["contact_title", "mobile_phone", "secondary_phone"]

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(site=self.site, response={}),
			session=SimpleNamespace(user=user),
			form_dict={
				"doctype": doctype,
				"name": table.name,
				"version": opened_version,
				"values": changed_fields,
			},
			db=self._fake_db(),
			get_meta=lambda target_doctype: meta,
			get_doc=get_doc,
			has_permission=lambda kind, action, doc=None, user=None: (
				kind == "User" and action == "read" and doc == user
			),
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=PermissionError,
		)
		with (
			patch.dict(sys.modules, {"platform_core.shell.session_locale": session_locale}),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(session_locale, "frappe", fake_frappe),
			patch.object(
				session_locale,
				"open_markets",
				return_value=[self.region] if self.region else [],
			),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			return collection_api.save_record()


class StaticRegionReader:
	"""Constructor-injected region service for isolated unit tests."""

	def __init__(self, region: str | None):
		self._region = region
		self.queries: list[str | None] = []

	def region_for(self, user: str | None = None) -> str | None:
		self.queries.append(user)
		return self._region


class RecordingPhoneParser:
	"""Wraps a real parser so tests can verify the region passed into parse()."""

	def __init__(self, delegate):
		self._delegate = delegate
		self.received: list[tuple[object, object]] = []

	def parse(self, raw_phone: object, region: object = None):
		self.received.append((raw_phone, region))
		return self._delegate.parse(raw_phone, region)


class TestCC162TurkishPhoneStandardization(unittest.TestCase):
	def test_cc_162_a_valid_synthetic_local_mobile_is_stored_with_plus_90(self):
		"""CC-162-A: a valid synthetic Turkish local mobile number is stored in canonical +90 form."""
		sandbox = CC162Sandbox("A", region="TR", user_language="en-GB")

		saved_reply = sandbox.save_form(
			{
				"mobile_phone": "0532 000 00 01",
				"secondary_phone": "0 (534) 000 00 02",
			}
		)

		self.assertEqual(saved_reply["name"], "CC162-A-0001")
		self.assertEqual(sandbox.table.saves, 1)
		self.assertEqual(sandbox.table.stored["mobile_phone"], "+905320000001")
		self.assertEqual(sandbox.table.stored["secondary_phone"], "+905340000002")

		parsed_phone = shell_api.parse_locale_phone("0532 000 00 01", "TR")
		self.assertEqual(parsed_phone.standard, "+905320000001")
		self.assertEqual(parsed_phone.display, "+90 532 000 00 01")
		self.assertNotEqual(parsed_phone.standard, parsed_phone.display)

	def test_cc_162_b_missing_digit_is_rejected_without_inventing_digits(self):
		"""CC-162-B: an incomplete number with a missing digit is refused; no digit is invented."""
		incomplete_numbers = (
			"0532 000 00 1",
			"532 000 00 1",
			"+90 532 000 00 1",
			"0090 532 000 00 1",
			"000 00 01",
		)
		for index, incomplete in enumerate(incomplete_numbers, start=1):
			sandbox = CC162Sandbox(f"B{index}", region="TR", initial_phone="")
			with self.subTest(incomplete=incomplete):
				with self.assertRaises(record_edit.InvalidSaveRequest):
					sandbox.save_form({"mobile_phone": incomplete})
				self.assertEqual(sandbox.table.saves, 0)
				self.assertEqual(sandbox.table.stored["mobile_phone"], "")
				with self.assertRaises(ValueError):
					shell_api.parse_locale_phone(incomplete, "TR")

	def test_region_setting_is_passed_to_the_parser_via_constructor_services(self):
		parser = RecordingPhoneParser(shell_api.PhoneNumberParser())
		region_service = StaticRegionReader("TR")
		standardizer = shell_api.PhoneStandardizer(parser=parser, region_reader=region_service)

		standardized = standardizer.standardize("0532 000 00 01", user="cc162-member@example.test")

		self.assertEqual(region_service.queries, ["cc162-member@example.test"])
		self.assertEqual(parser.received, [("0532 000 00 01", "TR")])
		self.assertEqual(standardized.region, "TR")
		self.assertEqual(standardized.country_code, "90")
		self.assertEqual(standardized.national_number, "5320000001")
		self.assertEqual(standardized.standard, "+905320000001")
		self.assertEqual(standardized.display, "+90 532 000 00 01")

	def test_local_number_requires_matching_region_setting(self):
		parser = shell_api.PhoneNumberParser()
		for non_turkish_region in (None, "GB", "en-GB", "DE"):
			with self.subTest(region=non_turkish_region), self.assertRaises(ValueError):
				parser.parse("0532 000 00 01", non_turkish_region)

		sandbox_gb = CC162Sandbox("GB", region="GB", user_language="en-GB")
		with self.assertRaises(record_edit.InvalidSaveRequest):
			sandbox_gb.save_form({"mobile_phone": "0532 000 00 01"})
		self.assertEqual(sandbox_gb.table.saves, 0)

	def test_standard_value_stays_separate_from_display_across_written_shapes(self):
		standardizer = shell_api.PhoneStandardizer(
			parser=shell_api.PhoneNumberParser(),
			region_reader=StaticRegionReader("TR"),
		)
		shapes = (
			"0532 000 00 01",
			"0 (532) 000 00 01",
			"(0532) 000-00-01",
			"532.000.00.01",
			"532 000 00 01",
			"+90 532 000 00 01",
			"+90 (532) 000-00-01",
			"0090 532 000 00 01",
		)
		for raw_phone in shapes:
			with self.subTest(raw_phone=raw_phone):
				self.assertEqual(standardizer.for_storage(raw_phone, region="tr-TR"), "+905320000001")
				self.assertEqual(standardizer.for_display(raw_phone, region="TR"), "+90 532 000 00 01")

	def test_malformed_and_extra_digit_inputs_are_rejected(self):
		parser = shell_api.PhoneNumberParser()
		invalid_samples = (
			"",
			"   ",
			"0532 000 00 019",
			"+90 0532 000 00 01",
			"0132 000 00 01",
			"(0532 000 00 01",
			"0532) 000 00 01",
			"()05320000001",
			"-05320000001",
			"05320000001-",
			"+90+5320000001",
			"0532abc0001",
			"\u0660\u0665\u0663\u0662\u0660\u0660\u0660\u0660\u0660\u0660\u0661",
			None,
			True,
			5320000001,
		)
		for bad_input in invalid_samples:
			with self.subTest(bad_input=bad_input), self.assertRaises(ValueError):
				parser.parse(bad_input, "TR")

	def test_constructors_validate_injected_services(self):
		with self.assertRaises(TypeError):
			shell_api.PhoneNumberParser(rules="invalid")
		with self.assertRaises(TypeError):
			shell_api.PhoneStandardizer(parser="invalid")
		with self.assertRaises(TypeError):
			shell_api.PhoneStandardizer(region_reader="invalid")
		with self.assertRaises(TypeError):
			record_edit.RecordPhoneStandardizer(phone_standardizer="invalid")

	def test_clearing_optional_phone_field_preserves_empty_state(self):
		sandbox = CC162Sandbox("Clear", region="TR", initial_phone="+905320000001")
		sandbox.save_form({"mobile_phone": "   ", "secondary_phone": None})
		self.assertEqual(sandbox.table.stored["mobile_phone"], "")
		self.assertIsNone(sandbox.table.stored["secondary_phone"])


if __name__ == "__main__":
	unittest.main()
