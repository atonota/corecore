# SPDX-License-Identifier: MIT
"""CC-P266: phone numbers of every country are stored in E.164 form without inventing digits.

Expected behaviour comes from task CC-P266:

- CC-P266-A: saving `"030 1234567"` in a `DE` region session stores `"+49301234567"` on the record,
  and parsing returns separate local (`"030 1234567"`) and international (`"+49 30 1234567"`)
  display fields.
- CC-P266-B: saving an incomplete phone number with missing digits is refused; the server does not
  invent or pad digits onto the stored value.
- CC-P266-C: existing CC-162 Turkish phone examples keep working in the `TR` region with unchanged
  stored and display outputs.

Each test builds its own `CCP266Sandbox` trial site (`cc-p266-*.localhost`) with its own user,
DocType and record row, calling through the product entry point `platform_core.api.collection.save_record`.
"""

import importlib
import importlib.util
import re
import sys
import types
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
REAL_PHONENUMBERS = "phonenumbers" in sys.modules or importlib.util.find_spec("phonenumbers") is not None


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _phonenumbers_stand_in() -> types.ModuleType:
	"""Stand in the Frappe 16 `phonenumbers` library boundary only when absent on bare host Python."""

	class StandInParseError(Exception):
		INVALID_COUNTRY_CODE = 0
		NOT_A_NUMBER = 1

		def __init__(self, error_type: int, message: str):
			super().__init__(message)
			self.error_type = error_type

	class PhoneNumberFormat:
		E164 = 0
		INTERNATIONAL = 1
		NATIONAL = 2

	@dataclass(frozen=True)
	class ParsedNumber:
		country_code: int
		national_number: int
		italian_leading_zero: bool = False
		number_of_leading_zeros: int = 1

	@dataclass(frozen=True)
	class RegionSpec:
		region: str
		country_code: str
		idd_prefix: str
		trunk_prefix: str
		keep_leading_zero: bool
		valid_pattern: re.Pattern[str]
		format_national: object
		format_international: object

	specs: dict[str, RegionSpec] = {
		"DE": RegionSpec(
			region="DE",
			country_code="49",
			idd_prefix="00",
			trunk_prefix="0",
			keep_leading_zero=False,
			valid_pattern=re.compile(r"^(?:30[1-9][0-9]{2,10}|1512[0-9]{7})$"),
			format_national=lambda nsn: (
				f"030 {nsn[2:]}" if nsn.startswith("30") else f"0{nsn[:4]} {nsn[4:]}"
			),
			format_international=lambda nsn: (
				f"+49 30 {nsn[2:]}" if nsn.startswith("30") else f"+49 {nsn[:4]} {nsn[4:]}"
			),
		),
		"GB": RegionSpec(
			region="GB",
			country_code="44",
			idd_prefix="00",
			trunk_prefix="0",
			keep_leading_zero=False,
			valid_pattern=re.compile(r"^20[0-9]{8}$"),
			format_national=lambda nsn: f"0{nsn[:2]} {nsn[2:6]} {nsn[6:]}",
			format_international=lambda nsn: f"+44 {nsn[:2]} {nsn[2:6]} {nsn[6:]}",
		),
		"US": RegionSpec(
			region="US",
			country_code="1",
			idd_prefix="011",
			trunk_prefix="1",
			keep_leading_zero=False,
			valid_pattern=re.compile(r"^[2-9][0-9]{2}[2-9][0-9]{6}$"),
			format_national=lambda nsn: f"({nsn[:3]}) {nsn[3:6]}-{nsn[6:]}",
			format_international=lambda nsn: f"+1 {nsn[:3]}-{nsn[3:6]}-{nsn[6:]}",
		),
		"FR": RegionSpec(
			region="FR",
			country_code="33",
			idd_prefix="00",
			trunk_prefix="0",
			keep_leading_zero=False,
			valid_pattern=re.compile(r"^[1-9][0-9]{8}$"),
			format_national=lambda nsn: (f"0{nsn[0]} {nsn[1:3]} {nsn[3:5]} {nsn[5:7]} {nsn[7:9]}"),
			format_international=lambda nsn: (f"+33 {nsn[0]} {nsn[1:3]} {nsn[3:5]} {nsn[5:7]} {nsn[7:9]}"),
		),
		"IT": RegionSpec(
			region="IT",
			country_code="39",
			idd_prefix="00",
			trunk_prefix="",
			keep_leading_zero=True,
			valid_pattern=re.compile(r"^0[26][0-9]{6,8}$"),
			format_national=lambda nsn: f"{nsn[:2]} {nsn[2:6]} {nsn[6:]}",
			format_international=lambda nsn: f"+39 {nsn[:2]} {nsn[2:6]} {nsn[6:]}",
		),
		"TR": RegionSpec(
			region="TR",
			country_code="90",
			idd_prefix="00",
			trunk_prefix="0",
			keep_leading_zero=False,
			valid_pattern=re.compile(r"^(?:[2-5][0-9]{2}|800|850)[0-9]{7}$"),
			format_national=lambda nsn: f"0{nsn[:3]} {nsn[3:6]} {nsn[6:8]} {nsn[8:]}",
			format_international=lambda nsn: f"+90 {nsn[:3]} {nsn[3:6]} {nsn[6:8]} {nsn[8:]}",
		),
	}
	by_cc = {spec.country_code: spec for spec in specs.values()}

	def supported_regions() -> set[str]:
		return set(specs)

	def national_significant_number(num_obj: ParsedNumber) -> str:
		digits = str(num_obj.national_number)
		if num_obj.italian_leading_zero:
			return ("0" * num_obj.number_of_leading_zeros) + digits
		return digits

	def _build_parsed(cc: str, nsn: str, keep_zero: bool) -> ParsedNumber:
		if not nsn:
			raise StandInParseError(StandInParseError.NOT_A_NUMBER, "Empty national number.")
		leading_zeros = len(nsn) - len(nsn.lstrip("0"))
		has_leading_zero = keep_zero and leading_zeros > 0
		return ParsedNumber(
			country_code=int(cc),
			national_number=int(nsn),
			italian_leading_zero=has_leading_zero,
			number_of_leading_zeros=leading_zeros if has_leading_zero else 1,
		)

	def _parse_international(digits_after_plus: str) -> ParsedNumber:
		if digits_after_plus.startswith("882"):
			return _build_parsed("882", digits_after_plus[3:], False)
		for cc, spec in sorted(by_cc.items(), key=lambda pair: len(pair[0]), reverse=True):
			if digits_after_plus.startswith(cc):
				rest = digits_after_plus[len(cc) :]
				if spec.trunk_prefix and not spec.keep_leading_zero and rest.startswith(spec.trunk_prefix):
					rest = rest[len(spec.trunk_prefix) :]
				return _build_parsed(cc, rest, spec.keep_leading_zero)
		raise StandInParseError(StandInParseError.INVALID_COUNTRY_CODE, "Invalid country code.")

	def parse(number: str, region: str | None = None, keep_raw_input: bool = False) -> ParsedNumber:
		cleaned = re.sub(r"[ ()\-.]", "", number.strip())
		if cleaned.startswith("+"):
			return _parse_international(cleaned[1:])
		if not region or region not in specs:
			raise StandInParseError(
				StandInParseError.INVALID_COUNTRY_CODE, "Missing or invalid default region."
			)
		spec = specs[region]
		if spec.idd_prefix and cleaned.startswith(spec.idd_prefix):
			return _parse_international(cleaned[len(spec.idd_prefix) :])
		if spec.trunk_prefix and not spec.keep_leading_zero and cleaned.startswith(spec.trunk_prefix):
			nsn = cleaned[len(spec.trunk_prefix) :]
		else:
			nsn = cleaned
		return _build_parsed(spec.country_code, nsn, spec.keep_leading_zero)

	def region_code_for_number(num_obj: ParsedNumber) -> str | None:
		if num_obj.country_code == 882:
			return "001"
		spec = by_cc.get(str(num_obj.country_code))
		if spec is None:
			return None
		nsn = national_significant_number(num_obj)
		return spec.region if spec.valid_pattern.fullmatch(nsn) else None

	def is_valid_number_for_region(num_obj: ParsedNumber, region_code: str) -> bool:
		spec = specs.get(region_code)
		if spec is None or str(num_obj.country_code) != spec.country_code:
			return False
		return bool(spec.valid_pattern.fullmatch(national_significant_number(num_obj)))

	def is_valid_number(num_obj: ParsedNumber) -> bool:
		if num_obj.country_code == 882:
			return len(national_significant_number(num_obj)) == 10
		spec = by_cc.get(str(num_obj.country_code))
		if spec is None:
			return False
		return bool(spec.valid_pattern.fullmatch(national_significant_number(num_obj)))

	def format_number(num_obj: ParsedNumber, num_format: int) -> str:
		nsn = national_significant_number(num_obj)
		cc = str(num_obj.country_code)
		if num_format == PhoneNumberFormat.E164:
			return f"+{cc}{nsn}"
		spec = by_cc.get(cc)
		if spec is None or not spec.valid_pattern.fullmatch(nsn):
			return f"+{cc} {nsn}" if num_format == PhoneNumberFormat.INTERNATIONAL else nsn
		if num_format == PhoneNumberFormat.NATIONAL:
			return spec.format_national(nsn)
		return spec.format_international(nsn)

	return _module(
		"phonenumbers",
		NumberParseException=StandInParseError,
		PhoneNumberFormat=PhoneNumberFormat,
		supported_regions=supported_regions,
		national_significant_number=national_significant_number,
		parse=parse,
		region_code_for_number=region_code_for_number,
		is_valid_number_for_region=is_valid_number_for_region,
		is_valid_number=is_valid_number,
		format_number=format_number,
	)


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework and driver boundaries when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	class ValidationError(Exception):
		pass

	class TimestampMismatchError(ValidationError):
		pass

	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "Europe/Berlin")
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
	modules = {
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
	if not REAL_PHONENUMBERS:
		modules["phonenumbers"] = _phonenumbers_stand_in()
	return modules


def _load():
	names = (
		"platform_core.api.collection",
		"platform_core.shell.record_edit",
		"platform_core.shell.session_locale",
		"platform_core.shell.api",
		"platform_core.version_check",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names], None
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names], stand_ins.get("phonenumbers")


(collection_api, record_edit, session_locale, shell_api, version_check), STAND_IN_PHONENUMBERS = _load()


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""Isolated DocType metadata for one cc-p266 trial site."""

	def __init__(self, doctype: str):
		self.name = doctype
		self.istable = 0
		self.fields = [
			Field(fieldname="contact_title", fieldtype="Data", options=None, permlevel=0, read_only=0),
			Field(fieldname="office_phone", fieldtype="Phone", options=None, permlevel=0, read_only=0),
			Field(fieldname="secondary_phone", fieldtype="Data", options="Phone", permlevel=0, read_only=0),
		]

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class FakeTable:
	"""One stored record row inside an isolated cc-p266 trial site."""

	def __init__(self, name: str, initial_fields: dict):
		self.name = name
		self.stored = dict(initial_fields)
		self.modified = datetime(2026, 12, 26, 12, 0, 0, 120000)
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


class CCP266Sandbox:
	"""Isolated cc-p266 trial site with its own site host, user, region, DocType and database row."""

	def __init__(
		self,
		case_label: str,
		*,
		region: str | None = "DE",
		user_language: str | None = "en-GB",
		country_name: str | None = None,
		initial_phone: str = "",
	):
		slug = case_label.lower()
		self.site = f"cc-p266-{slug}.localhost"
		self.user = f"cc-p266-{slug}@example.test"
		self.doctype = f"CCP266 Contact Sample {case_label}"
		self.record_name = f"CCP266-{case_label}-0001"
		self.region = region
		self.user_language = user_language
		self.country_name = country_name
		self.meta = FakeMeta(self.doctype)
		self.table = FakeTable(
			self.record_name,
			{
				"contact_title": f"Sample {case_label}",
				"office_phone": initial_phone,
				"secondary_phone": "",
			},
		)

	def _fake_db(self):
		region = self.region
		user = self.user
		user_language = self.user_language
		country_name = self.country_name

		def get_default(key, parent="__default"):
			if country_name is not None:
				if key == "country" and parent == user:
					return country_name
				return None
			if key == "market" and parent in (user, "__default"):
				return region
			if key == "billing_country":
				return region
			return None

		def get_value(doctype, name, fieldname):
			if (doctype, name, fieldname) == ("User", user, "language"):
				return user_language
			if doctype == "Country" and fieldname == "code" and name == country_name:
				return region.lower() if region else None
			return None

		def get_single_value(doctype, fieldname):
			if (doctype, fieldname) == ("System Settings", "language"):
				return user_language
			if (doctype, fieldname) == ("System Settings", "country"):
				if country_name is not None:
					return country_name
				return "Türkiye" if region == "TR" else region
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

		def permitted(
			target_doctype,
			parenttype=None,
			user=None,
			permission_type=None,
			ignore_virtual=False,
		):
			if (target_doctype, user, permission_type) != (doctype, self.user, "write"):
				raise AssertionError((target_doctype, user, permission_type))
			return ["contact_title", "office_phone", "secondary_phone"]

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
		extra_modules = {"platform_core.shell.session_locale": session_locale}
		if STAND_IN_PHONENUMBERS is not None:
			extra_modules["phonenumbers"] = STAND_IN_PHONENUMBERS
		with (
			patch.dict(sys.modules, extra_modules),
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


class RecordingPhoneProvider:
	"""Constructor-injected provider wrapper that records non-TR calls."""

	def __init__(self, delegate):
		self._delegate = delegate
		self.calls: list[tuple[str, str | None]] = []

	def parse(self, raw_phone: str, region: str | None = None):
		self.calls.append((raw_phone, region))
		return self._delegate.parse(raw_phone, region)


class TestCCP266MultiCountryPhoneStandardization(unittest.TestCase):
	def setUp(self):
		super().setUp()
		if STAND_IN_PHONENUMBERS is not None:
			patcher = patch.dict(sys.modules, {"phonenumbers": STAND_IN_PHONENUMBERS})
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_cc_p266_a_german_local_number_is_stored_in_e164_with_separate_displays(self):
		"""CC-P266-A: saving '030 1234567' in DE region stores '+49301234567' and separates displays."""
		sandbox = CCP266Sandbox("A", region="DE", user_language="en-GB")

		saved_reply = sandbox.save_form(
			{
				"office_phone": "030 1234567",
				"secondary_phone": "+49 (30) 1234-567",
			}
		)

		self.assertEqual(saved_reply["name"], "CCP266-A-0001")
		self.assertEqual(sandbox.table.saves, 1)
		self.assertEqual(sandbox.table.stored["office_phone"], "+49301234567")
		self.assertEqual(sandbox.table.stored["secondary_phone"], "+49301234567")

		parsed_phone = shell_api.parse_locale_phone("030 1234567", "DE")
		self.assertEqual(parsed_phone.region, "DE")
		self.assertEqual(parsed_phone.country_code, "49")
		self.assertEqual(parsed_phone.national_number, "301234567")
		self.assertEqual(parsed_phone.standard, "+49301234567")
		self.assertEqual(parsed_phone.local_display, "030 1234567")
		self.assertEqual(parsed_phone.international_display, "+49 30 1234567")
		self.assertEqual(parsed_phone.display, "+49 30 1234567")
		self.assertNotEqual(parsed_phone.local_display, parsed_phone.international_display)
		self.assertNotEqual(parsed_phone.standard, parsed_phone.local_display)

	def test_cc_p266_b_incomplete_number_is_rejected_without_inventing_digits(self):
		"""CC-P266-B: numbers with missing digits are rejected and never padded."""
		incomplete_cases = (
			("DE", "030 12"),
			("DE", "+49 30 12"),
			("DE", "01512 34567"),
			("GB", "020 7946 095"),
			("US", "202 555 014"),
			("FR", "01 42 68 55 0"),
			("TR", "0532 000 00 1"),
		)
		for index, (region_code, incomplete_phone) in enumerate(incomplete_cases, start=1):
			sandbox = CCP266Sandbox(f"B{index}", region=region_code, initial_phone="")
			with self.subTest(region=region_code, incomplete_phone=incomplete_phone):
				with self.assertRaises(record_edit.InvalidSaveRequest):
					sandbox.save_form({"office_phone": incomplete_phone})
				self.assertEqual(sandbox.table.saves, 0)
				self.assertEqual(sandbox.table.stored["office_phone"], "")
				with self.assertRaises(ValueError):
					shell_api.parse_locale_phone(incomplete_phone, region_code)

	def test_cc_p266_c_turkish_region_preserves_cc_162_behaviour(self):
		"""CC-P266-C: TR region continues using PHONE_REGION_RULES with unchanged CC-162 results."""
		sandbox = CCP266Sandbox("C", region="TR", user_language="en-GB")

		saved_reply = sandbox.save_form(
			{
				"office_phone": "0532 000 00 01",
				"secondary_phone": "0 (534) 000 00 02",
			}
		)

		self.assertEqual(saved_reply["name"], "CCP266-C-0001")
		self.assertEqual(sandbox.table.saves, 1)
		self.assertEqual(sandbox.table.stored["office_phone"], "+905320000001")
		self.assertEqual(sandbox.table.stored["secondary_phone"], "+905340000002")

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
				parsed_phone = shell_api.parse_locale_phone(raw_phone, "TR")
				self.assertEqual(parsed_phone.region, "TR")
				self.assertEqual(parsed_phone.country_code, "90")
				self.assertEqual(parsed_phone.national_number, "5320000001")
				self.assertEqual(parsed_phone.standard, "+905320000001")
				self.assertEqual(parsed_phone.display, "+90 532 000 00 01")
				self.assertEqual(parsed_phone.international_display, "+90 532 000 00 01")
				self.assertEqual(parsed_phone.local_display, "0532 000 00 01")

		for rejected_tr in ("0532 000 00 1", "+90 0532 000 00 01", "0132 000 00 01", "0532 000 00 019"):
			with self.subTest(rejected_tr=rejected_tr), self.assertRaises(ValueError):
				shell_api.parse_locale_phone(rejected_tr, "TR")

	def test_other_countries_store_e164_and_return_separate_local_and_international_displays(self):
		cases = (
			("GB", "020 7946 0958", "+442079460958", "020 7946 0958", "+44 20 7946 0958"),
			("US", "(202) 555-0147", "+12025550147", "(202) 555-0147", "+1 202-555-0147"),
			("FR", "01 42 68 55 00", "+33142685500", "01 42 68 55 00", "+33 1 42 68 55 00"),
			("IT", "02 1234 5678", "+390212345678", "02 1234 5678", "+39 02 1234 5678"),
			("DE", "0049 30 1234567", "+49301234567", "030 1234567", "+49 30 1234567"),
		)
		for index, (region_code, raw_phone, expected_e164, expected_local, expected_intl) in enumerate(
			cases, start=1
		):
			sandbox = CCP266Sandbox(f"M{index}", region=region_code)
			with self.subTest(region=region_code, raw_phone=raw_phone):
				sandbox.save_form({"office_phone": raw_phone})
				self.assertEqual(sandbox.table.stored["office_phone"], expected_e164)
				standardizer = shell_api.PhoneStandardizer(
					region_reader=StaticRegionReader(region_code),
				)
				self.assertEqual(standardizer.for_storage(raw_phone), expected_e164)
				self.assertEqual(standardizer.for_local_display(raw_phone), expected_local)
				self.assertEqual(standardizer.for_international_display(raw_phone), expected_intl)

	def test_country_name_setting_resolves_region_for_record_save(self):
		sandbox = CCP266Sandbox("CountryName", region="DE", country_name="Germany")
		sandbox.save_form({"office_phone": "030 1234567"})
		self.assertEqual(sandbox.table.stored["office_phone"], "+49301234567")

	def test_provider_is_injected_via_constructor_and_skipped_for_static_tr_rule(self):
		provider = RecordingPhoneProvider(shell_api.PhonenumbersProvider())
		parser = shell_api.PhoneNumberParser(provider=provider)

		tr_parsed = parser.parse("0532 000 00 01", "TR")
		self.assertEqual(tr_parsed.standard, "+905320000001")
		self.assertEqual(provider.calls, [])

		de_parsed = parser.parse("030 1234567", "DE")
		self.assertEqual(de_parsed.standard, "+49301234567")
		self.assertEqual(len(provider.calls), 1)

		tr_only_parser = shell_api.PhoneNumberParser(provider=None)
		self.assertEqual(tr_only_parser.parse("0532 000 00 01", "TR").standard, "+905320000001")
		with self.assertRaises(ValueError):
			tr_only_parser.parse("030 1234567", "DE")

	def test_malformed_inputs_and_invalid_injected_services_are_rejected(self):
		parser = shell_api.PhoneNumberParser()
		for region_code, bad_input in (
			(None, "030 1234567"),
			("ZZ", "030 1234567"),
			("DE", "+49 030 1234567"),
			("DE", "030abc1234"),
			("DE", "(030 1234567"),
			("DE", "+882 16 12345678"),
			("GB", "030 1234567"),
		):
			with self.subTest(region=region_code, bad_input=bad_input), self.assertRaises(ValueError):
				parser.parse(bad_input, region_code)

		with self.assertRaises(TypeError):
			shell_api.PhoneNumberParser(provider="invalid")
		with self.assertRaises(TypeError):
			shell_api.PhonenumbersProvider(backend="invalid")


if __name__ == "__main__":
	unittest.main()
