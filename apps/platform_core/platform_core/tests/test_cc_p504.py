# SPDX-License-Identifier: MIT
"""CC-P504 (SIZE-CC-12): split `platform_core.shell.session_locale` by responsibility.

Acceptance criteria:

- Initial measurement of `apps/platform_core/platform_core/shell/session_locale.py` was 2271 lines.
- Acceptance A: `session_locale.py` and each split responsibility module stay at or under 999 lines,
  and `dev/ai_readiness/file_length_baseline.json` no longer keeps an exception for `session_locale.py`.
- Acceptance B: test discovery, public exports on `platform_core.shell.session_locale` and
  `platform_core.shell.api`, and caller outputs stay identical across bootstrap locale resolution,
  number/money/date formatting, collation/search analysis, province-district selection, sensitive
  identity masking and regional phone standardization.
- Authorization: operations run in an isolated `size_cc_12` trial sandbox with two separate companies
  and an unauthorized/guest role check, using synthetic examples only.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
import zoneinfo
from contextlib import ExitStack
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE.parent
BACKEND = PACKAGE.parents[2]
CHECKER_PATH = BACKEND / "dev" / "ai_readiness" / "file_length.py"
BASELINE_PATH = BACKEND / "dev" / "ai_readiness" / "file_length_baseline.json"
SESSION_LOCALE_REL = "apps/platform_core/platform_core/shell/session_locale.py"
SPLIT_MODULES_REL = (
	SESSION_LOCALE_REL,
	"apps/platform_core/platform_core/shell/locale_number_money.py",
	"apps/platform_core/platform_core/shell/locale_text_search.py",
	"apps/platform_core/platform_core/shell/province_district.py",
	"apps/platform_core/platform_core/shell/field_sensitivity.py",
	"apps/platform_core/platform_core/shell/phone_standardizer.py",
)

EXPECTED_SHELL_API_EXPORTS = (
	"PHONE_REGION_RULES",
	"AddressCatalogueProvider",
	"BabelCldrFormatProvider",
	"CashRounder",
	"CldrFormatProvider",
	"CldrLocaleFormat",
	"CurrencyTable",
	"DefaultSearchAnalyzer",
	"FieldSensitivityPolicy",
	"FieldSensitivityRule",
	"IdentityTailFormatter",
	"IdentityViewMasker",
	"LocaleMoneyFormatter",
	"LocaleNumberFormatter",
	"PhoneNumberParser",
	"PhoneNumberProvider",
	"PhonenumbersProvider",
	"PhoneRegionRule",
	"PhoneStandardizer",
	"ProvinceDistrictSelector",
	"ProvinceDistrictState",
	"RoleReader",
	"SessionRegionReader",
	"SessionRoleReader",
	"SiteAddressCatalogueProvider",
	"SiteFieldSensitivityPolicy",
	"StandardizedPhoneNumber",
	"StaticFieldSensitivityPolicy",
	"currency_table",
	"fold_search_text",
	"format_locale_money",
	"format_locale_number",
	"mask_identity_for_view",
	"parse_locale_date",
	"parse_locale_number",
	"parse_locale_phone",
	"round_cash_amount",
	"search_text_matches",
	"show_instant",
)

EXPECTED_SESSION_LOCALE_EXPORTS = (
	*EXPECTED_SHELL_API_EXPORTS,
	"MeasurementSystemResolver",
	"ParsedFormattingLocaleTag",
	"SimpleTurkishStemmer",
	"SimpleWordSegmenter",
	"SiteTenantDefaultStore",
	"TenantCurrencyResolver",
	"TenantCurrencyRoles",
	"TenantDefaultStore",
	"autoname_source_fields",
	"collation_key",
	"country_format_table",
	"country_formats",
	"density_hint",
	"formats_tag",
	"get_all_translations",
	"get_locale",
	"is_translation_key",
	"label_translator",
	"locale_format_table",
	"lower",
	"measurement_system_table",
	"parse_formatting_locale_tag",
	"regional_formats",
	"set_density_hint",
	"set_measurement_system",
	"set_tenant_currency",
	"trend_colors",
	"upper",
	"user_country",
	"user_decimal_mark",
	"user_formats",
	"user_region",
)


def _load_file_length_checker():
	checker_dir = str(CHECKER_PATH.parent)
	if checker_dir not in sys.path:
		sys.path.insert(0, checker_dir)
	spec = importlib.util.spec_from_file_location("size_cc_12_file_length", CHECKER_PATH)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def _stand_in_module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _StandInValidationError(Exception):
	pass


def _load_shell_modules():
	zoneinfo.ZoneInfo("UTC")
	if str(APP_ROOT) not in sys.path:
		sys.path.insert(0, str(APP_ROOT))
	existing_frappe = sys.modules.get("frappe")
	if existing_frappe is not None:
		real_frappe = getattr(existing_frappe, "__file__", None) is not None
	else:
		real_frappe = importlib.util.find_spec("frappe") is not None
	target_names = (
		"platform_core.shell.session_locale",
		"platform_core.shell.bootstrap",
		"platform_core.shell.api",
	)
	if real_frappe:
		return tuple(importlib.import_module(name) for name in target_names)

	def passthrough(*_args, **_kwargs):
		return lambda fn: fn

	framework_time = _stand_in_module(
		"frappe.utils",
		cint=int,
		cstr=str,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=None,
	)
	stand_in_frappe = _stand_in_module(
		"frappe",
		whitelist=passthrough,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=_StandInValidationError,
		utils=framework_time,
	)
	stand_ins = {
		"frappe": stand_in_frappe,
		"frappe.utils": framework_time,
		"frappe.desk": _stand_in_module("frappe.desk"),
		"frappe.desk.desktop": _stand_in_module("frappe.desk.desktop", get_workspaces=None),
		"frappe.desk.doctype": _stand_in_module("frappe.desk.doctype"),
		"frappe.desk.doctype.sidebar": _stand_in_module("frappe.desk.doctype.sidebar"),
		"frappe.desk.doctype.sidebar.sidebar": _stand_in_module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=None,
			resolve_sidebar=None,
		),
		"frappe.desk.utils": _stand_in_module("frappe.desk.utils", is_item_allowed=None),
		"frappe.locale": _stand_in_module(
			"frappe.locale",
			get_date_format=None,
			get_first_day_of_the_week=None,
			get_locale_value=None,
			get_time_format=None,
		),
		"frappe.translate": _stand_in_module("frappe.translate", get_all_languages=None),
		"platform_core.subscription": _stand_in_module("platform_core.subscription"),
		"platform_core.shell.app_modules": _stand_in_module("platform_core.shell.app_modules", closed_modules=lambda: []),
		"platform_core.shell.branding": _stand_in_module("platform_core.shell.branding", site_branding=lambda: {}),
		"platform_core.shell.cache": _stand_in_module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="bootstrap:",
			bootstrap_generation=lambda _user: "gen-1",
			forget_user_bootstrap=lambda _user: None,
			initialize_bootstrap_generation=lambda _user: "gen-1",
			permission_version=lambda: "perm-1",
		),
		"platform_core.shell.error_response": _stand_in_module(
			"platform_core.shell.error_response",
			ErrorReporter=object,
			ErrorResponseService=object,
			FieldIssue=object,
			FieldValidationError=Exception,
			InternalServerError=Exception,
			Translator=object,
			error_response_service=None,
		),
		"platform_core.shell.list_search_metrics": _stand_in_module(
			"platform_core.shell.list_search_metrics",
			FrappeZeroResultSearchStore=object,
			InMemoryZeroResultSearchStore=object,
			ZeroResultSearchStore=object,
			ZeroResultSearchTracker=object,
			clear_zero_result_searches=None,
			default_list_search_tracker=None,
			has_list_search_filter=None,
			observe_document_list_response=None,
		),
		"platform_core.shell.metadata": _stand_in_module(
			"platform_core.shell.metadata",
			parents_showing_table=None,
			user_secret_fieldnames=None,
			user_shown_fieldnames=None,
		),
		"platform_core.shell.page_preview": _stand_in_module(
			"platform_core.shell.page_preview",
			DEFAULT_PREVIEW_SECONDS=300,
			MAX_PREVIEW_SECONDS=900,
			MIN_PREVIEW_SECONDS=60,
			PAGE_PREVIEW_PROVIDER_HOOK="page_preview",
			FrappePagePreviewAccessGateway=object,
			FrappePagePreviewProvider=object,
			PagePreview=object,
			PagePreviewAccessGateway=object,
			PagePreviewContent=object,
			PagePreviewLink=object,
			PagePreviewProvider=object,
			PagePreviewService=object,
			create_page_preview_link=None,
			default_page_preview_service=None,
			open_page_preview=None,
		),
		"platform_core.shell.public_page": _stand_in_module(
			"platform_core.shell.public_page",
			BUILDER_PAGE_SOURCE="builder",
			PUBLIC_PAGE_PROVIDER_HOOK="public_page",
			WEB_PAGE_SOURCE="web",
			FrappePublicPageProvider=object,
			FrappePublicPageSiteGateway=object,
			PublicPage=object,
			PublicPageBlock=object,
			PublicPageProvider=object,
			PublicPageSeo=object,
			PublicPageService=object,
			PublicPageSiteGateway=object,
			PublicPageSourceConfig=object,
			default_public_page_service=None,
			get_public_page=None,
			get_public_page_source=None,
		),
		"platform_core.shell.term_overrides": _stand_in_module(
			"platform_core.shell.term_overrides", site_terms=lambda _language: {}
		),
		"platform_core.shell.text_normalization": _stand_in_module(
			"platform_core.shell.text_normalization",
			NFC_TEXT_FIELDTYPES=(),
			DocumentTextNormalizer=object,
			RecordTextNormalizer=object,
			SiteTextScanSource=object,
			SiteUniqueFieldStore=object,
			TextScanSource=object,
			UniqueFieldStore=object,
			UnnormalizedFieldCount=object,
			UnnormalizedTextCounter=object,
			UnnormalizedTextReport=object,
			count_unnormalized_text_report=None,
			is_nfc_text_field=None,
			normalize_document_text=None,
			normalize_nfc_text=None,
		),
	}
	with patch.dict(sys.modules, stand_ins):
		return tuple(importlib.import_module(name) for name in target_names)


SESSION_LOCALE, BOOTSTRAP, SHELL_API = _load_shell_modules()


class _StaticTurkishCldrProvider:
	"""Isolated CLDR format stand-in for `size_cc_12` bench-free number and money tests."""

	def resolve(self, language_tag: str):
		parsed = SESSION_LOCALE.parse_formatting_locale_tag(language_tag)
		if parsed is None:
			raise ValueError("No number format for this language.")
		system_code = parsed.numbering_system or "latn"
		digits = SESSION_LOCALE.CLDR_NUMBERING_DIGITS[system_code]
		return SESSION_LOCALE.CldrLocaleFormat(
			locale_tag=parsed.base_tag,
			numbering_system=system_code,
			digits=digits,
			decimal_mark=",",
			group_mark=".",
			decimal_grouping=(3, 3),
			decimal_prefix=("", "-"),
			decimal_suffix=("", ""),
			currency_grouping=(3, 3),
			currency_prefix=("¤", "-¤"),
			currency_suffix=("", ""),
		)

	@staticmethod
	def currency_symbol(currency_code: str, _locale_tag: str) -> str:
		return "₺" if currency_code == "TRY" else currency_code


class _SizeCc12CompanySite:
	"""Isolated `size_cc_12` company site with IDPass-linked memberships, roles and catalogue rows."""

	def __init__(self, site_name: str, company_code: str, market_code: str, currency_code: str):
		self.site_name = site_name
		self.company_code = company_code
		self.defaults: dict[tuple[str, str], object] = {
			("__default", "market"): market_code,
			("__default", "transaction_currency"): currency_code,
			("__default", "billing_country"): market_code,
		}
		self.users: dict[str, dict[str, str]] = {}
		self.roles_by_user: dict[str, set[str]] = {}
		self.memberships: dict[str, str] = {}
		self.catalogue_readers: set[str] = set()
		self.districts = [
			{"province": "İstanbul", "district": "Kadıköy", "enabled": 1},
			{"province": "İstanbul", "district": "Çankaya", "enabled": 0},
			{"province": "İstanbul", "district": "Beşiktaş", "enabled": 1},
		]
		self.conf = {
			"trl_address_catalogue_ready": True,
			"search_synonyms": {"fatura": ["belge"]},
			"shell_field_sensitivity": {
				"Size CC 12 Tax Profile": {
					"tax_number": {
						"visible_tail_digits": 2,
						"unmasked_roles": ["Size CC 12 Identity Auditor"],
						"mask_in_export": True,
						"export_tail_digits": 2,
					}
				}
			},
		}
		self.frappe = self._build_runtime()

	def register_member(
		self,
		account: str,
		*,
		company_code: str,
		language: str,
		country: str,
		roles: tuple[str, ...],
		can_read_catalogue: bool,
	) -> None:
		self.users[account] = {"language": language, "time_zone": "Europe/Istanbul"}
		self.defaults[(account, "country")] = country
		self.roles_by_user[account] = {"Website User", *roles}
		self.memberships[account] = company_code
		if can_read_catalogue:
			self.catalogue_readers.add(account)

	def _active_roles(self, account: str) -> list[str]:
		if self.memberships.get(account) != self.company_code:
			return []
		return sorted(self.roles_by_user.get(account, ()))

	def _build_runtime(self) -> SimpleNamespace:
		site = self

		def get_default(key: str, parent: str = "__default"):
			return site.defaults.get((parent, key))

		def set_default(key: str, setting: object, parent: str = "__default"):
			site.defaults[(parent, key)] = setting

		def get_value(doctype: str, record_name: str, field: str):
			if doctype == "User":
				return site.users.get(record_name, {}).get(field)
			if doctype == "Country" and field == "code" and record_name == "United States":
				return "US"
			return None

		def exists(doctype: str, filters=None):
			if doctype == "DocType":
				return filters == "TRL District"
			if doctype == "TRL District":
				return True
			return False

		def has_permission(doctype: str, perm_type: str = "read", user: str | None = None):
			active = user or site.frappe.session.user
			return (
				doctype == "TRL District"
				and perm_type == "read"
				and site.memberships.get(active) == site.company_code
				and active in site.catalogue_readers
			)

		def get_list(doctype: str, filters=None, **_kwargs):
			if doctype != "TRL District":
				return []
			wanted_province = (filters or {}).get("province")
			return [
				row
				for row in site.districts
				if row["enabled"] == 1 and (wanted_province is None or row["province"] == wanted_province)
			]

		def throw(message: str, exc_type: type[Exception] = _StandInValidationError):
			raise exc_type(message)

		database = SimpleNamespace(
			get_default=get_default,
			set_default=set_default,
			get_value=get_value,
			get_single_value=lambda _doctype, _field: "tr",
			exists=exists,
		)
		return SimpleNamespace(
			session=SimpleNamespace(user="Guest"),
			local=SimpleNamespace(site=site.site_name, lang=None, conf=site.conf, response={}),
			conf=site.conf,
			db=database,
			cache=SimpleNamespace(
				get_value=lambda *_args, **_kwargs: None,
				set_value=lambda *_args, **_kwargs: None,
				delete_value=lambda *_args, **_kwargs: None,
			),
			PermissionError=PermissionError,
			ValidationError=_StandInValidationError,
			_=lambda text, context=None: text,
			throw=throw,
			get_roles=self._active_roles,
			get_hooks=lambda *_args, **_kwargs: [],
			get_installed_apps=lambda: ["frappe", "platform_core"],
			get_cached_value=lambda doctype, name, field: get_value(doctype, name, field),
			has_permission=has_permission,
			get_list=get_list,
		)


class SizeCc12SplitTest(unittest.TestCase):
	"""Verify the `size_cc_12` responsibility split, line ceilings, exports and multi-company guards."""

	def test_cc_p504_a_session_locale_and_its_parts_stay_within_999_lines(self):
		checker = _load_file_length_checker()
		for relative_path in SPLIT_MODULES_REL:
			full_path = BACKEND / relative_path
			self.assertTrue(full_path.is_file(), f"Expected split module to exist: {relative_path}")
			line_total = checker.count_lines(full_path.read_bytes())
			self.assertGreater(line_total, 0, relative_path)
			self.assertLessEqual(line_total, checker.LIMIT, f"{relative_path} has {line_total} lines")

		baseline_entries = checker.load_baseline(BACKEND)
		self.assertNotIn(SESSION_LOCALE_REL, baseline_entries)
		findings = [
			finding.text()
			for finding in checker.check(BACKEND)
			if finding.path in SPLIT_MODULES_REL
		]
		self.assertEqual(findings, [])

	def test_cc_p504_b_public_exports_and_caller_outputs_remain_identical(self):
		for export_name in EXPECTED_SHELL_API_EXPORTS:
			self.assertTrue(hasattr(SHELL_API, export_name), f"Missing on shell.api: {export_name}")
		for export_name in EXPECTED_SESSION_LOCALE_EXPORTS:
			self.assertTrue(
				hasattr(SESSION_LOCALE, export_name), f"Missing on session_locale: {export_name}"
			)

		alpha_site = _SizeCc12CompanySite("size-cc-12-alpha.localhost", "size_cc_12_alpha", "TR", "TRY")
		member = "size_cc_12_member@example.test"
		alpha_site.register_member(
			member,
			company_code="size_cc_12_alpha",
			language="tr-TR",
			country="TR",
			roles=("Size CC 12 Identity Auditor",),
			can_read_catalogue=True,
		)
		alpha_site.frappe.session.user = member

		framework_time = _stand_in_module(
			"frappe.utils", cint=int, get_system_timezone=lambda: "Europe/Istanbul"
		)
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe.utils": framework_time}))
			stack.enter_context(patch.object(SESSION_LOCALE, "frappe", alpha_site.frappe))
			stack.enter_context(patch.object(SESSION_LOCALE, "open_markets", return_value=["TR"]))
			stack.enter_context(
				patch.object(
					SESSION_LOCALE,
					"get_all_translations",
					lambda lang: {"Due Date": "Vade Tarihi"} if lang.startswith("tr") else {},
				)
			)

			SESSION_LOCALE.set_density_hint(member, "compact")
			SESSION_LOCALE.set_measurement_system(member, "metric")
			SESSION_LOCALE.set_tenant_currency("display_currency", "EUR")
			locale_payload = SESSION_LOCALE.get_locale(member)
			self.assertEqual(locale_payload["language_tag"], "tr-TR")
			self.assertEqual(locale_payload["transaction_currency"], "TRY")
			self.assertEqual(locale_payload["display_currency"], "EUR")
			self.assertEqual(locale_payload["density_hint"], "compact")
			self.assertEqual(locale_payload["measurement_system"], "metric")
			self.assertEqual(locale_payload["formats"]["number_format"], "#.###,##")
			self.assertEqual(SESSION_LOCALE.user_decimal_mark(member), ",")

			translate = SESSION_LOCALE.label_translator(member)
			self.assertEqual(translate("Due Date"), "Vade Tarihi")
			self.assertEqual(translate("size_cc_12.untranslated_total"), "Untranslated Total")

			wall = SHELL_API.show_instant("2026-12-31T21:30:00Z", member)
			self.assertEqual(wall["at"], "2026-12-31T21:30:00+00:00")
			self.assertEqual(wall["at_local"], "2027-01-01T00:30:00+03:00")

			selector = SHELL_API.ProvinceDistrictSelector(SHELL_API.SiteAddressCatalogueProvider())
			province_state = selector.change_province("istanbul", user=member)
			self.assertEqual(province_state.province, "İstanbul")
			self.assertEqual(province_state.districts, ("Beşiktaş", "Kadıköy"))
			selected_state = selector.select_district(province_state, "kadıköy", user=member)
			self.assertEqual(selected_state.district, "Kadıköy")

			phone = SHELL_API.PhoneStandardizer().standardize("0 (532) 000 00 12", user=member)
			self.assertEqual(phone.standard, "+905320000012")
			self.assertEqual(phone.local_display, "0532 000 00 12")

			self.assertTrue(
				SHELL_API.search_text_matches("belgeler", "Satış Faturalar Özeti", "tr-TR")
			)

		self.assertEqual(SESSION_LOCALE.upper("istanbul", "tr-TR"), "İSTANBUL")
		self.assertEqual(SESSION_LOCALE.lower("İSTANBUL", "tr-TR"), "istanbul")
		self.assertEqual(SHELL_API.fold_search_text("IĞDIR", "tr-TR"), "ığdır")
		self.assertLess(
			SESSION_LOCALE.collation_key("Çankaya", "tr-TR"),
			SESSION_LOCALE.collation_key("Diyarbakır", "tr-TR"),
		)

		cldr = _StaticTurkishCldrProvider()
		number_formatter = SHELL_API.LocaleNumberFormatter(format_provider=cldr)
		self.assertEqual(number_formatter.format_number(Decimal("12345.67"), "tr-TR"), "12.345,67")
		self.assertEqual(number_formatter.parse_number("12.345,67", "tr-TR"), Decimal("12345.67"))
		money_formatter = SHELL_API.LocaleMoneyFormatter(format_provider=cldr)
		self.assertEqual(money_formatter.format_money(Decimal("1250.50"), "TRY", "tr-TR"), "₺1.250,50")
		self.assertEqual(SHELL_API.round_cash_amount(Decimal("10.03"), "CHF"), Decimal("10.05"))
		self.assertEqual(SHELL_API.parse_locale_date("29.02.2028", "tr-TR"), date(2028, 2, 29))

	def test_cc_p504_two_companies_and_unauthorized_role_isolation(self):
		alpha_site = _SizeCc12CompanySite("size-cc-12-alpha.localhost", "size_cc_12_alpha", "TR", "TRY")
		beta_site = _SizeCc12CompanySite("size-cc-12-beta.localhost", "size_cc_12_beta", "TR", "EUR")

		alpha_auditor = "size_cc_12_auditor@alpha.example.test"
		beta_clerk = "size_cc_12_clerk@beta.example.test"
		alpha_site.register_member(
			alpha_auditor,
			company_code="size_cc_12_alpha",
			language="tr-TR",
			country="TR",
			roles=("Size CC 12 Identity Auditor",),
			can_read_catalogue=True,
		)
		beta_site.register_member(
			beta_clerk,
			company_code="size_cc_12_beta",
			language="en-GB",
			country="GB",
			roles=(),
			can_read_catalogue=False,
		)

		tax_doctype = "Size CC 12 Tax Profile"
		sample_tax_id = "TR9900001242"

		with patch.object(SESSION_LOCALE, "frappe", alpha_site.frappe):
			masker = SHELL_API.IdentityViewMasker()
			# Authorized auditor in Company Alpha sees the unmasked field in interactive views.
			self.assertEqual(
				masker.mask_field_for_view(tax_doctype, "tax_number", sample_tax_id, alpha_auditor),
				sample_tax_id,
			)
			# Exports still mask sensitive digits according to `mask_in_export`.
			self.assertEqual(
				masker.mask_field_for_export(tax_doctype, "tax_number", sample_tax_id, alpha_auditor),
				"**********42",
			)
			# Company Beta clerk has no membership or auditor role on Company Alpha's site.
			self.assertEqual(
				masker.mask_field_for_view(tax_doctype, "tax_number", sample_tax_id, beta_clerk),
				"**********42",
			)
			selector = SHELL_API.ProvinceDistrictSelector(SHELL_API.SiteAddressCatalogueProvider())
			with self.assertRaises(PermissionError):
				selector.change_province("İstanbul", user="Guest")
			with self.assertRaises(PermissionError):
				selector.change_province("İstanbul", user=beta_clerk)

		with patch.object(SESSION_LOCALE, "frappe", beta_site.frappe):
			beta_masker = SHELL_API.IdentityViewMasker()
			# Company Alpha's auditor holds no membership on Company Beta's site, so the field is masked.
			self.assertEqual(
				beta_masker.mask_field_for_view(tax_doctype, "tax_number", sample_tax_id, alpha_auditor),
				"**********42",
			)
			beta_selector = SHELL_API.ProvinceDistrictSelector(SHELL_API.SiteAddressCatalogueProvider())
			with self.assertRaises(PermissionError):
				beta_selector.change_province("İstanbul", user=beta_clerk)

		# Bootstrap endpoint caller rejects Guest and cross-user session spoofing.
		alpha_site.frappe.session.user = "Guest"
		with patch.object(BOOTSTRAP, "frappe", alpha_site.frappe):
			with self.assertRaises(PermissionError):
				BOOTSTRAP.get_bootstrap("Guest")
			alpha_site.frappe.session.user = beta_clerk
			with self.assertRaises(PermissionError):
				BOOTSTRAP.get_bootstrap(alpha_auditor)

	def test_cc_p504_runtime_owner_survives_temporary_module_reload(self):
		alpha_site = _SizeCc12CompanySite("size-cc-12-alpha.localhost", "size_cc_12_alpha", "TR", "TRY")
		auditor = "size_cc_12_auditor@alpha.example.test"
		alpha_site.register_member(
			auditor,
			company_code="size_cc_12_alpha",
			language="tr-TR",
			country="TR",
			roles=("Size CC 12 Identity Auditor",),
			can_read_catalogue=True,
		)
		tax_doctype = "Size CC 12 Tax Profile"
		sample_tax_id = "TR9900001242"

		transient_utils = _stand_in_module(
			"frappe.utils",
			cint=int,
			cstr=str,
			get_system_timezone=lambda: "Europe/Istanbul",
			now_datetime=None,
		)
		transient_frappe = _stand_in_module(
			"frappe",
			_=lambda text, context=None: text,
			ValidationError=_StandInValidationError,
			PermissionError=PermissionError,
			utils=transient_utils,
		)
		with patch.dict(
			sys.modules,
			{
				"frappe": transient_frappe,
				"frappe.utils": transient_utils,
				"platform_core.shell.field_sensitivity": SESSION_LOCALE._field_sensitivity,
				"platform_core.shell.session_locale": SESSION_LOCALE,
			},
		):
			with patch.dict(sys.modules):
				sys.modules.pop("platform_core.shell.session_locale", None)
				reloaded = importlib.import_module("platform_core.shell.session_locale")
				self.assertIsNot(reloaded, SESSION_LOCALE)
			with patch.object(SESSION_LOCALE, "frappe", alpha_site.frappe):
				masker = SHELL_API.IdentityViewMasker()
				self.assertEqual(
					masker.mask_field_for_view(tax_doctype, "tax_number", sample_tax_id, auditor),
					sample_tax_id,
				)


if __name__ == "__main__":
	unittest.main()
