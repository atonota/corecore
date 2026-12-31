# SPDX-License-Identifier: MIT
"""CC-P688 (Utopia HYB-DDD05): verify domain ubiquitous language through the SDK glossary.

- CC-P688-A: Tenant, Company, organisation (`kurulus`), employee (`calisan`), Contact, customer
  (`musteri`) and party account (`cari hesap`) map to each bounded context's meaning, owner,
  DocType and API counterpart, checked in Turkish (`tr`) and British English (`en-GB`) across two
  isolated trial tenants with role, version, range and licence checks.
- CC-P688-B: a conflicting name in the same bounded context or an undefined new business term
  fails validation, while legitimate meaning differences across bounded contexts stay apart.
"""

import csv
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import Registry
from platform_core.sdk.domain_glossary import (
	ConflictingDomainTermError,
	DomainGlossary,
	DomainGlossaryModule,
	DomainProfileInspector,
	IncompatibleGlossaryAppError,
	UndefinedDomainTermError,
	default_domain_glossary,
)

REPO = Path(__file__).resolve().parents[4]
CORE_TRANSLATIONS = REPO / "apps/platform_core/platform_core/translations"
TRIAL_APP = "ddd05_trial"
TRIAL_MODULE = "ddd05_trial.glossary"
TRIAL_ACTION = "domain_glossary"
GPL = "GNU General Public License (v3)"
ACTIVE_SITE: dict[str, object] = {}


class _FrappeStandIn(types.ModuleType):
	def __getattr__(self, attr: str):
		return getattr(ACTIVE_SITE["site"], attr)


FRAPPE_STAND_IN = _FrappeStandIn("frappe")


class Ddd05TrialGlossaryModule(DomainGlossaryModule):
	"""Isolated HYB-DDD05 trial module. Never installed on production sites."""


def trial_tenant(
	site_name: str,
	language: str,
	apps: list[str],
	*,
	roles: tuple[str, ...] = ("Tenant Admin",),
	user: str = "architect@ornek.test",
	versions: dict[str, str] | None = None,
	licenses: dict[str, str] | None = None,
	sdk_range: str = ">=1.0.0,<2.0.0",
	overrides: dict[tuple[str, str | None], str] | None = None,
):
	app_versions = {"frappe": "16.64.1", "platform_core": "0.1.0", TRIAL_APP: "1.0.0", **(versions or {})}
	app_licenses = {"frappe": "MIT", "platform_core": "MIT", TRIAL_APP: "MIT", **(licenses or {})}
	term_overrides = dict(overrides or {})
	enabled = [app for app in apps if app not in {"frappe", "platform_core"}]
	conf = {"sdk_enabled_apps": enabled, "ddd05_sdk_range": sdk_range, "ddd05_overrides": term_overrides}

	def get_hooks(hook: str, app_name: str | None = None):
		if hook == "sdk_modules" and app_name == TRIAL_APP:
			return [
				{
					"name": "glossary",
					"version": "1.0.0",
					"actions": [TRIAL_ACTION],
					"module_class": "ddd05_trial.glossary.Ddd05TrialGlossaryModule",
				}
			]
		if hook == "app_license" and app_name in app_licenses:
			return [app_licenses[app_name]]
		return []

	def get_attr(dotted_path: str):
		app, _dot, rest = dotted_path.partition(".")
		if app not in apps:
			raise ImportError(app)
		if rest == "__version__":
			return app_versions.get(app)
		if dotted_path == "ddd05_trial.glossary.Ddd05TrialGlossaryModule":
			return Ddd05TrialGlossaryModule
		raise AttributeError(dotted_path)

	def translate(source: str, context: str | None = None) -> str:
		if (source, context) in term_overrides:
			return term_overrides[(source, context)]
		return source

	site = SimpleNamespace(
		conf=conf,
		local=SimpleNamespace(site=site_name, lang=language, conf=conf),
		session=SimpleNamespace(user=user),
		get_installed_apps=lambda **_kw: list(apps),
		get_hooks=get_hooks,
		get_attr=get_attr,
		get_roles=lambda _user=None: list(roles),
		PermissionError=PermissionError,
	)
	vars(site)["_"] = translate
	return site


@contextmanager
def open_tenant(site):
	ACTIVE_SITE["site"] = site
	with patch.dict("sys.modules", {"frappe": FRAPPE_STAND_IN}):
		yield


def call_trial(site, action: str = TRIAL_ACTION) -> dict:
	with open_tenant(site):
		return Registry.current().check_permission(TRIAL_MODULE, action)()


class TestUbiquitousLanguageSdkCatalogue(unittest.TestCase):
	"""CC-P688-A."""

	def test_cc_p688_a_ddd05_trial_maps_every_term_in_turkish_and_en_gb_across_two_tenants(self):
		tenant_tr = trial_tenant(
			"ddd05-tr.ornek.test",
			"tr",
			["frappe", "erpnext", "hrms", "platform_core", TRIAL_APP],
			user="architect@ddd05-tr.ornek.test",
			versions={"erpnext": "16.64.1", "hrms": "16.4.2"},
			licenses={"erpnext": GPL, "hrms": GPL},
			overrides={("Customer", "crm"): "Alıcı Müşteri"},
		)
		tenant_uk = trial_tenant(
			"ddd05-uk.ornek.test",
			"en-GB",
			["frappe", "platform_core", TRIAL_APP],
			user="architect@ddd05-uk.ornek.test",
		)

		reply_tr = call_trial(tenant_tr)
		reply_uk = call_trial(tenant_uk)

		self.assertTrue(reply_tr["profile"]["compatible"])
		self.assertTrue(reply_uk["profile"]["compatible"])
		self.assertEqual(reply_tr["locale"], "tr")
		self.assertEqual(reply_uk["locale"], "en-GB")
		apps_tr = {entry["app"]: entry for entry in reply_tr["profile"]["apps"]}
		self.assertEqual(apps_tr["erpnext"]["installed_version"], "16.64.1")
		self.assertEqual(apps_tr["erpnext"]["supported_range"], ">=16.0.0,<17.0.0")
		self.assertTrue(apps_tr["erpnext"]["license_accepted"])
		self.assertEqual(apps_tr[TRIAL_APP]["sdk_supported_range"], ">=1.0.0,<2.0.0")
		self.assertNotIn("erpnext", {entry["app"] for entry in reply_uk["profile"]["apps"]})

		expected = {
			("tenant", "tenant"): ("platform_core.shell", "PLT Tenant Settings", "PUT /api/resource/PLT Tenant Settings/PLT Tenant Settings", "Tenant", "Kiracı"),
			("accounting", "company"): ("erpnext", "Company", "POST /api/resource/Journal Entry", "Company", "Şirket"),
			("identity", "organisation"): ("platform_core.identity", "PLT Organization Membership", "platform_core.api.identity.switch_company", "Organisation", "Kuruluş"),
			("workforce", "employee"): ("erpnext", "Employee", "POST /api/resource/Employee", "Employee", "Çalışan"),
			("person", "contact"): ("frappe", "Contact", "POST /api/resource/Contact", "Contact", "İletişim Kişisi"),
			("crm", "customer"): ("erpnext", "Customer", "POST /api/resource/Customer", "Customer", "Müşteri"),
			("accounting", "party_account"): ("erpnext", "Account", "erpnext_bridge.api.accounting.get_party_account_summary", "Party Account", "Cari Hesap"),
		}
		by_tr = {(entry["context"], entry["concept"]): entry for entry in reply_tr["terms"]}
		by_uk = {(entry["context"], entry["concept"]): entry for entry in reply_uk["terms"]}
		for key, (owner, doctype, api_path, label_uk, label_tr) in expected.items():
			self.assertEqual(by_uk[key]["owner"], owner)
			self.assertEqual(by_uk[key]["doctype"], doctype)
			self.assertEqual(by_uk[key]["api"], api_path)
			self.assertTrue(by_uk[key]["meaning"])
			self.assertEqual(by_uk[key]["label"], label_uk)
			expected_tr = "Alıcı Müşteri" if key == ("crm", "customer") else label_tr
			self.assertEqual(by_tr[key]["label"], expected_tr)
		# Tenant A's site override never leaks into Tenant B.
		self.assertEqual(by_uk[("crm", "customer")]["label"], "Customer")

		with (CORE_TRANSLATIONS / "en-GB.csv").open(encoding="utf-8", newline="") as handle:
			en_gb_rows = {(row[0], row[2]): row[1] for row in csv.reader(handle) if len(row) == 3}
		self.assertEqual(en_gb_rows[("Organization", "PLT Organization Membership")], "Organisation")
		self.assertEqual(en_gb_rows[("PLT Organization Membership", "")], "Organisation Membership")

	def test_cc_p688_a_unpermitted_role_guest_and_incompatible_profile_are_refused(self):
		unpermitted = trial_tenant("ddd05-tr.ornek.test", "tr", ["frappe", "platform_core", TRIAL_APP], roles=("Website User",))
		guest = trial_tenant("ddd05-tr.ornek.test", "tr", ["frappe", "platform_core", TRIAL_APP], user="Guest")
		for denied_site in (unpermitted, guest):
			with self.assertRaises(PermissionError):
				call_trial(denied_site)

		for bad_case in (
			{"versions": {"erpnext": "15.9.0"}, "licenses": {"erpnext": GPL}},
			{"versions": {"erpnext": "16.64.1"}, "licenses": {"erpnext": "AGPL-3.0"}},
			{"versions": {"erpnext": "16.64.1"}, "licenses": {"erpnext": GPL}, "sdk_range": ">=2.0.0,<3.0.0"},
		):
			site = trial_tenant("ddd05-tr.ornek.test", "tr", ["frappe", "erpnext", "platform_core", TRIAL_APP], **bad_case)
			with open_tenant(site), self.assertRaises(IncompatibleGlossaryAppError):
				DomainProfileInspector.for_current_site().ensure_compatible()

		dockerfile = (REPO / "dev/Dockerfile.tenant").read_text(encoding="utf-8")
		self.assertNotIn(TRIAL_APP, dockerfile)


class TestConflictingAndUndefinedTermsFail(unittest.TestCase):
	"""CC-P688-B."""

	def test_cc_p688_b_conflicting_name_in_same_context_or_undefined_business_term_fails(self):
		glossary = default_domain_glossary()
		for context, conflicting_term, locale in (
			("tenant", "Company", "en-GB"),
			("tenant", "Şirket", "tr"),
			("accounting", "Tenant", "en-GB"),
			("accounting", "Kiracı", "tr"),
			("identity", "Organization", "en-GB"),
			("person", "Employee", "en-GB"),
			("workforce", "Contact", "en-GB"),
			("crm", "Kiracı", "tr"),
		):
			with self.subTest(context=context, term=conflicting_term), self.assertRaises(ConflictingDomainTermError):
				glossary.resolve(context, conflicting_term, locale=locale)

		for context, unknown_term in (("accounting", "shadow_ledger"), ("crm", "Cari Kart"), ("unknown_ctx", "Tenant")):
			with self.subTest(context=context, term=unknown_term), self.assertRaises(UndefinedDomainTermError):
				glossary.resolve(context, unknown_term)

		# DocType JSON contract (frappe/core/doctype/doctype/doctype.json): conflicting field label or wrong writer fails.
		conflicting_doctype = {
			"doctype": "DocType",
			"name": "Company",
			"module": "Setup",
			"fields": [{"fieldname": "tenant_title", "label": "Kiracı", "fieldtype": "Data"}],
		}
		with self.assertRaises(ConflictingDomainTermError):
			glossary.validate_doctype("accounting", conflicting_doctype, writer="erpnext")
		with self.assertRaises(ConflictingDomainTermError):
			glossary.validate_doctype("accounting", {"doctype": "DocType", "name": "Company", "fields": []}, writer="platform_core.shell")
		with self.assertRaises(UndefinedDomainTermError):
			glossary.validate_doctype("crm", {"doctype": "DocType", "name": "PLT Shadow Partner", "fields": []}, writer="erpnext")

		entries = [entry.as_dict() for entry in glossary.terms()]
		entries.append({**entries[0], "meaning": "Duplicate tenant definition with another owner.", "owner": "erpnext"})
		with self.assertRaises(ConflictingDomainTermError):
			DomainGlossary(entries)

	def test_cc_p688_b_legitimate_meaning_differences_across_contexts_stay_apart(self):
		glossary = default_domain_glossary()
		crm_customer = glossary.resolve("crm", "Müşteri", locale="tr")
		reseller_customer = glossary.resolve("reseller", "Müşteri", locale="tr")
		self.assertNotEqual(crm_customer.owner, reseller_customer.owner)
		self.assertNotEqual(crm_customer.doctype, reseller_customer.doctype)
		self.assertNotEqual(crm_customer.meaning, reseller_customer.meaning)

		accounting_party = glossary.resolve("accounting", "Cari Hesap", locale="tr")
		collection_party = glossary.resolve("collection", "Cari Hesap", locale="tr")
		self.assertNotEqual(accounting_party.doctype, collection_party.doctype)
		self.assertNotEqual(accounting_party.api, collection_party.api)

		valid_company = {
			"doctype": "DocType",
			"name": "Company",
			"module": "Setup",
			"fields": [{"fieldname": "company_name", "label": "Company Name", "fieldtype": "Data"}],
		}
		self.assertEqual(glossary.validate_doctype("accounting", valid_company, writer="erpnext").concept, "company")


if __name__ == "__main__":
	unittest.main()
