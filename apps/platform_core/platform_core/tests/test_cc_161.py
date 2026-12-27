# SPDX-License-Identifier: MIT
"""CC-161: link province and district selection through the local address catalogue provider.

Expected behaviour comes from task CC-161:

- CC-161-A: when Istanbul is selected, districts for Istanbul are loaded from the local address
  catalogue provider and Kadikoy can be selected and saved.
- CC-161-B: when the province changes to Ankara, Ankara's districts are loaded and the old
  district from the previous province is not preserved.

Each test builds its own `CC161Sandbox` with its own site, user, DocType, stored record and local
address catalogue rows, so the Istanbul/Kadikoy sample and the province-change-to-Ankara sample
share no state. Both the shell public API (`platform_core.shell.api`) and the versioned record save
entry point (`platform_core.api.collection.save_record`) are exercised.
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

	class UniqueValidationError(ValidationError):
		pass

	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "Europe/Istanbul")
	frappe_mod = _module(
		"frappe",
		whitelist=decorator,
		has_permission=lambda kind, action, doc=None, user=None: (
			kind == "User" and action == "read" and doc == user
		),
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		TimestampMismatchError=TimestampMismatchError,
		UniqueValidationError=UniqueValidationError,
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
		"platform_core.subscription": _module(
			"platform_core.subscription", require_export=lambda _doctype: None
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
	"""Isolated DocType metadata for one cc-161 trial sandbox."""

	def __init__(
		self,
		doctype: str,
		*,
		province_field: str = "province",
		district_field: str = "district",
		include_country: bool = True,
	):
		self.name = doctype
		self.istable = 0
		self.fields = [
			Field(fieldname="address_title", fieldtype="Data", options=None, permlevel=0, read_only=0),
			Field(fieldname=province_field, fieldtype="Data", options=None, permlevel=0, read_only=0),
			Field(fieldname=district_field, fieldtype="Data", options=None, permlevel=0, read_only=0),
		]
		if include_country:
			self.fields.insert(
				1,
				Field(fieldname="country", fieldtype="Link", options="Country", permlevel=0, read_only=0),
			)

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class FakeTable:
	"""One stored record inside an isolated cc-161 trial sandbox."""

	def __init__(self, name: str, initial_fields: dict):
		self.name = name
		self.stored = dict(initial_fields)
		self.modified = datetime(2026, 12, 25, 11, 0, 0, 120000)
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

	def get(self, key, default=None):
		return getattr(self, key, default)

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


class StaticAddressCatalogueProvider:
	"""Constructor-injected address catalogue double for isolated unit tests."""

	def __init__(self, entries_by_province: dict[str, tuple[str, ...]]):
		self._entries = {province: tuple(districts) for province, districts in entries_by_province.items()}
		self.queries: list[tuple[str, str | None]] = []

	def districts_for(self, province: str, *, user: str | None = None) -> tuple[str, ...]:
		self.queries.append((province, user))
		for known_province, districts in self._entries.items():
			if shell_api.fold_search_text(known_province, "tr-TR") == shell_api.fold_search_text(
				province, "tr-TR"
			):
				return districts
		return ()


class CC161Sandbox:
	"""Isolated cc-161 trial arena with its own site, user, DocType, record and catalogue rows."""

	def __init__(
		self,
		case_label: str,
		*,
		catalogue_rows: tuple[dict, ...] | None = None,
		catalogue_ready: bool = True,
		catalogue_installed: bool = True,
		catalogue_readable: bool = True,
		closed_apps: list[str] | None = None,
		province_field: str = "province",
		district_field: str = "district",
		country: str | None = "Türkiye",
		initial_province: str = "",
		initial_district: str = "",
		writable_fields: list[str] | None = None,
	):
		slug = case_label.lower()
		self.site = f"cc161-{slug}.localhost"
		self.user = f"cc161-{slug}@example.test"
		self.doctype = f"CC161 Address Sample {case_label}"
		self.record_name = f"CC161-{case_label}-0001"
		self.province_field = province_field
		self.district_field = district_field
		self.catalogue_ready = catalogue_ready
		self.catalogue_installed = catalogue_installed
		self.catalogue_readable = catalogue_readable
		self.closed_apps = list(closed_apps or [])
		self.catalogue_queries: list[dict] = []
		self.catalogue_rows = (
			tuple(dict(row) for row in catalogue_rows)
			if catalogue_rows is not None
			else (
				{"province": "İstanbul", "district": "Beşiktaş", "enabled": 1},
				{"province": "İstanbul", "district": "Kadıköy", "enabled": 1},
				{"province": "İstanbul", "district": "Üsküdar", "enabled": 1},
				{"province": "İstanbul", "district": "Eski İlçe", "enabled": 0},
				{"province": "Ankara", "district": "Çankaya", "enabled": 1},
				{"province": "Ankara", "district": "Keçiören", "enabled": 1},
			)
		)
		include_country = country is not None
		self.meta = FakeMeta(
			self.doctype,
			province_field=province_field,
			district_field=district_field,
			include_country=include_country,
		)
		initial_fields = {
			"address_title": f"Sample {case_label}",
			province_field: initial_province,
			district_field: initial_district,
		}
		if include_country:
			initial_fields["country"] = country
		self.table = FakeTable(self.record_name, initial_fields)
		self.writable_fields = (
			list(writable_fields)
			if writable_fields is not None
			else [field.fieldname for field in self.meta.fields]
		)

	def _build_fake_frappe(self, changed_fields: dict | None = None):
		table = self.table
		meta = self.meta
		doctype = self.doctype
		active_user = self.user
		opened_version = table.version()

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		def exists(target_doctype, target_name=None, cache=False):
			if target_doctype == "DocType" and target_name == "TRL District":
				return "TRL District" if self.catalogue_installed else None
			if target_doctype == "DocType" and target_name == doctype:
				return doctype
			if target_doctype == "TRL District" and isinstance(target_name, dict):
				if not self.catalogue_installed:
					return None
				enabled_expected = target_name.get("enabled")
				for row in self.catalogue_rows:
					if enabled_expected is None or row.get("enabled") == enabled_expected:
						return f"{row['province']}-{row['district']}"
				return None
			return None

		def get_list(
			target_doctype,
			filters=None,
			fields=None,
			order_by=None,
			limit_page_length=None,
			user=None,
		):
			if target_doctype != "TRL District":
				raise AssertionError(target_doctype)
			if not self.catalogue_readable or user in (None, "Guest"):
				raise PermissionError("TRL District")
			self.catalogue_queries.append(
				{
					"site": self.site,
					"doctype": target_doctype,
					"filters": dict(filters or {}),
					"fields": list(fields or []),
					"limit_page_length": limit_page_length,
					"user": user,
				}
			)
			requested_province = (filters or {}).get("province")
			enabled_filter = (filters or {}).get("enabled")
			matched_rows = []
			for row in self.catalogue_rows:
				if enabled_filter is not None and row.get("enabled") != enabled_filter:
					continue
				if requested_province is not None and shell_api.fold_search_text(
					row["province"], "tr-TR"
				) != shell_api.fold_search_text(requested_province, "tr-TR"):
					continue
				matched_rows.append({"province": row["province"], "district": row["district"]})
			matched_rows.sort(key=lambda row: (row["province"], row["district"]))
			if isinstance(limit_page_length, int):
				return matched_rows[:limit_page_length]
			return matched_rows

		def get_doc(target_doctype, target_name, for_update=False):
			if (target_doctype, target_name, for_update) != (doctype, table.name, True):
				raise AssertionError((target_doctype, target_name, for_update))
			return FakeDoc(doctype, table)

		def has_permission(kind, action, doc=None, user=None):
			if kind == "User" and action == "read" and doc == active_user and user == active_user:
				return True
			if kind == "TRL District" and action == "read" and user == active_user:
				return self.catalogue_readable
			return False

		return SimpleNamespace(
			local=SimpleNamespace(site=self.site, response={}),
			session=SimpleNamespace(user=active_user),
			conf={
				"trl_address_catalogue_ready": self.catalogue_ready,
				"closed_app_modules": list(self.closed_apps),
			},
			form_dict={
				"doctype": doctype,
				"name": table.name,
				"version": opened_version,
				"values": changed_fields or {},
			},
			db=SimpleNamespace(exists=exists),
			get_list=get_list,
			get_meta=lambda target_doctype: meta,
			get_doc=get_doc,
			has_permission=has_permission,
			_=lambda text, context=None: text,
			clear_messages=lambda: None,
			throw=throw,
			PermissionError=PermissionError,
			ValidationError=record_edit.frappe.ValidationError,
			UniqueValidationError=record_edit.frappe.UniqueValidationError,
		)

	def load_districts_on_province_change(self, province: str, *, previous=None):
		fake_frappe = self._build_fake_frappe()
		with patch.object(session_locale, "frappe", fake_frappe):
			selector = shell_api.ProvinceDistrictSelector(shell_api.SiteAddressCatalogueProvider())
			return selector.change_province(province, previous=previous, user=self.user)

	def select_district_in_site(self, state_or_province, district: str):
		fake_frappe = self._build_fake_frappe()
		with patch.object(session_locale, "frappe", fake_frappe):
			selector = shell_api.ProvinceDistrictSelector(shell_api.SiteAddressCatalogueProvider())
			return selector.select_district(state_or_province, district, user=self.user)

	def save_form(self, changed_fields: dict) -> dict:
		fake_frappe = self._build_fake_frappe(changed_fields)
		doctype = self.doctype
		writable = list(self.writable_fields)

		def permitted(target_doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			if (target_doctype, user, permission_type) != (doctype, self.user, "write"):
				raise AssertionError((target_doctype, user, permission_type))
			return list(writable)

		with (
			patch.dict(sys.modules, {"platform_core.shell.session_locale": session_locale}),
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(session_locale, "frappe", fake_frappe),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			return collection_api.save_record()


class TestCC161ProvinceDistrictLinking(unittest.TestCase):
	def test_cc_161_a_kadikoy_can_be_selected_for_istanbul(self):
		"""CC-161-A: selecting Istanbul loads its districts from the provider and allows Kadikoy."""
		sandbox_a = CC161Sandbox("A")

		istanbul_state = sandbox_a.load_districts_on_province_change("İstanbul")

		self.assertEqual(istanbul_state.province, "İstanbul")
		self.assertEqual(istanbul_state.districts, ("Beşiktaş", "Kadıköy", "Üsküdar"))
		self.assertNotIn("Eski İlçe", istanbul_state.districts)
		self.assertNotIn("Çankaya", istanbul_state.districts)
		self.assertTrue(istanbul_state.can_select("Kadıköy"))
		self.assertIn({"value": "Kadıköy", "label": "Kadıköy"}, istanbul_state.choices)

		chosen = sandbox_a.select_district_in_site(istanbul_state, "Kadıköy")
		self.assertEqual(chosen.province, "İstanbul")
		self.assertEqual(chosen.district, "Kadıköy")

		saved_reply = sandbox_a.save_form({"province": "İstanbul", "district": "Kadıköy"})
		self.assertEqual(saved_reply["name"], "CC161-A-0001")
		self.assertEqual(sandbox_a.table.saves, 1)
		self.assertEqual(sandbox_a.table.stored["province"], "İstanbul")
		self.assertEqual(sandbox_a.table.stored["district"], "Kadıköy")

	def test_cc_161_b_changing_province_to_ankara_does_not_preserve_old_district(self):
		"""CC-161-B: changing province from Istanbul to Ankara loads Ankara districts and clears Kadikoy."""
		sandbox_b = CC161Sandbox(
			"B",
			initial_province="İstanbul",
			initial_district="Kadıköy",
		)
		before_state = shell_api.ProvinceDistrictState(
			province="İstanbul",
			districts=("Beşiktaş", "Kadıköy", "Üsküdar"),
			district="Kadıköy",
		)

		ankara_state = sandbox_b.load_districts_on_province_change("Ankara", previous=before_state)

		self.assertEqual(ankara_state.province, "Ankara")
		self.assertEqual(ankara_state.districts, ("Çankaya", "Keçiören"))
		self.assertIsNone(ankara_state.district)
		self.assertFalse(ankara_state.can_select("Kadıköy"))
		with self.assertRaises(ValueError):
			sandbox_b.select_district_in_site(ankara_state, "Kadıköy")

		saved_reply = sandbox_b.save_form({"province": "Ankara"})

		self.assertEqual(saved_reply["name"], "CC161-B-0001")
		self.assertEqual(sandbox_b.table.saves, 1)
		self.assertEqual(sandbox_b.table.stored["province"], "Ankara")
		self.assertEqual(sandbox_b.table.stored["district"], "")

		sandbox_b_keep_attempt = CC161Sandbox(
			"BKeep",
			initial_province="İstanbul",
			initial_district="Kadıköy",
		)
		with self.assertRaises(record_edit.InvalidSaveRequest):
			sandbox_b_keep_attempt.save_form({"province": "Ankara", "district": "Kadıköy"})
		self.assertEqual(sandbox_b_keep_attempt.table.saves, 0)
		self.assertEqual(sandbox_b_keep_attempt.table.stored["province"], "İstanbul")
		self.assertEqual(sandbox_b_keep_attempt.table.stored["district"], "Kadıköy")

	def test_catalogue_is_read_from_constructor_injected_provider(self):
		catalogue_double = StaticAddressCatalogueProvider(
			{
				"İstanbul": ("Beşiktaş", "Kadıköy"),
				"Ankara": ("Çankaya", "Gölbaşı"),
				"Adıyaman": ("Gölbaşı", "Merkez"),
			}
		)
		selector = shell_api.ProvinceDistrictSelector(catalogue_provider=catalogue_double)

		istanbul_state = selector.change_province("İstanbul", user="cc161-member@example.test")
		selected_istanbul = selector.select_district(
			istanbul_state, "Kadıköy", user="cc161-member@example.test"
		)
		self.assertEqual(selected_istanbul.district, "Kadıköy")

		ankara_state = selector.change_province(
			"Ankara", previous=selected_istanbul, user="cc161-member@example.test"
		)
		self.assertIsNone(ankara_state.district)
		self.assertEqual(ankara_state.districts, ("Çankaya", "Gölbaşı"))
		self.assertEqual(
			catalogue_double.queries,
			[
				("İstanbul", "cc161-member@example.test"),
				("Ankara", "cc161-member@example.test"),
			],
		)

		# Even when two provinces share a district name (Golbasi), changing province resets selection.
		adiyaman_selected = selector.select_district("Adıyaman", "Gölbaşı", user="cc161-member@example.test")
		self.assertEqual(adiyaman_selected.district, "Gölbaşı")
		switched_to_ankara = selector.change_province(
			"Ankara", previous=adiyaman_selected, user="cc161-member@example.test"
		)
		self.assertIsNone(switched_to_ankara.district)

	def test_native_address_state_and_custom_trl_district_pair_are_linked(self):
		address_a = CC161Sandbox(
			"AddrA",
			province_field="state",
			district_field="custom_trl_district",
			country="Türkiye",
		)
		address_a.save_form({"state": "İstanbul", "custom_trl_district": "Kadıköy"})
		self.assertEqual(address_a.table.stored["state"], "İstanbul")
		self.assertEqual(address_a.table.stored["custom_trl_district"], "Kadıköy")

		address_b = CC161Sandbox(
			"AddrB",
			province_field="state",
			district_field="custom_trl_district",
			country="Türkiye",
			initial_province="İstanbul",
			initial_district="Kadıköy",
		)
		address_b.save_form({"state": "Ankara"})
		self.assertEqual(address_b.table.stored["state"], "Ankara")
		self.assertEqual(address_b.table.stored["custom_trl_district"], "")

	def test_foreign_country_and_closed_module_stay_isolated_per_site(self):
		foreign_sandbox = CC161Sandbox(
			"Foreign",
			province_field="state",
			district_field="custom_trl_district",
			country="Germany",
			initial_province="Bavaria",
			initial_district="Munich",
		)
		foreign_sandbox.save_form({"state": "Berlin"})
		self.assertEqual(foreign_sandbox.table.stored["state"], "Berlin")
		self.assertEqual(foreign_sandbox.table.stored["custom_trl_district"], "Munich")
		self.assertEqual(foreign_sandbox.catalogue_queries, [])

		closed_module_sandbox = CC161Sandbox("Closed", closed_apps=["tr_localization"])
		closed_state = closed_module_sandbox.load_districts_on_province_change("İstanbul")
		self.assertEqual(closed_state.districts, ())

		unready_sandbox = CC161Sandbox(
			"Unready",
			catalogue_ready=False,
			initial_province="İstanbul",
			initial_district="Kadıköy",
		)
		unready_sandbox.save_form({"province": "Muğla"})
		self.assertEqual(unready_sandbox.table.stored["province"], "Muğla")
		self.assertEqual(unready_sandbox.table.stored["district"], "")

		canonical_sandbox = CC161Sandbox("Canonical")
		canonical_sandbox.save_form({"province": "istanbul", "district": "kadıköy"})
		self.assertEqual(canonical_sandbox.table.stored["province"], "İstanbul")
		self.assertEqual(canonical_sandbox.table.stored["district"], "Kadıköy")

	def test_catalogue_provider_enforces_user_permissions(self):
		denied_sandbox = CC161Sandbox("Denied", catalogue_readable=False)
		with self.assertRaises(PermissionError):
			denied_sandbox.load_districts_on_province_change("İstanbul")

	def test_constructors_validate_injected_services(self):
		with self.assertRaises(TypeError):
			shell_api.ProvinceDistrictSelector(catalogue_provider="invalid")
		with self.assertRaises(TypeError):
			shell_api.SiteAddressCatalogueProvider(doctype="")
		with self.assertRaises(TypeError):
			record_edit.RecordProvinceDistrictLinker(district_selector="invalid")

	def test_clearing_province_clears_district_and_unwritable_district_denies_change(self):
		cleared_sandbox = CC161Sandbox(
			"Clear",
			initial_province="İstanbul",
			initial_district="Kadıköy",
		)
		cleared_sandbox.save_form({"province": ""})
		self.assertEqual(cleared_sandbox.table.stored["province"], "")
		self.assertEqual(cleared_sandbox.table.stored["district"], "")

		no_province_sandbox = CC161Sandbox("NoProvince")
		with self.assertRaises(record_edit.InvalidSaveRequest):
			no_province_sandbox.save_form({"province": "", "district": "Kadıköy"})
		self.assertEqual(no_province_sandbox.table.saves, 0)

		restricted_sandbox = CC161Sandbox(
			"Restricted",
			initial_province="İstanbul",
			initial_district="Kadıköy",
			writable_fields=["address_title", "country", "province"],
		)
		with self.assertRaises(PermissionError):
			restricted_sandbox.save_form({"province": "Ankara"})
		self.assertEqual(restricted_sandbox.table.saves, 0)
		self.assertEqual(restricted_sandbox.table.stored["province"], "İstanbul")
		self.assertEqual(restricted_sandbox.table.stored["district"], "Kadıköy")

	def test_turkish_dotted_i_and_alphabetical_order_are_preserved(self):
		sorting_sandbox = CC161Sandbox(
			"Sorting",
			catalogue_rows=(
				{"province": "İstanbul", "district": "Zeytinburnu", "enabled": 1},
				{"province": "İstanbul", "district": "Üsküdar", "enabled": 1},
				{"province": "İstanbul", "district": "Şişli", "enabled": 1},
				{"province": "İstanbul", "district": "Kâğıthane", "enabled": 1},
				{"province": "İstanbul", "district": "Kadıköy", "enabled": 1},
				{"province": "İstanbul", "district": "Çatalca", "enabled": 1},
				{"province": "İstanbul", "district": "Beşiktaş", "enabled": 1},
				{"province": "Iğdır", "district": "Tuzluca", "enabled": 1},
			),
		)
		loaded = sorting_sandbox.load_districts_on_province_change("I\u0307stanbul")
		self.assertEqual(
			loaded.districts,
			("Beşiktaş", "Çatalca", "Kadıköy", "Kâğıthane", "Şişli", "Üsküdar", "Zeytinburnu"),
		)
		self.assertNotIn("Tuzluca", loaded.districts)


if __name__ == "__main__":
	unittest.main()
