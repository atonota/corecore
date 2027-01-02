# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001 (one test sends a Cyrillic letter on purpose)
"""PARTY-02 (CC-P590): map a counterparty organization to an existing provider without a tenant.

Expected behaviour comes from the task:

- A: the counterparty organization's commercial name and persistent common ID are preserved
  across CRM Organization and corporate Customer or Supplier records, edits and renames.
- B: recording or mapping creates no tenant, no ERPNext Company and no IDPass account or User.
- Two separate company sites stay isolated, and an unauthorized role writes or reads nothing.

The tests enter through the open SDK contract (`platform_core.sdk`) and the `hooks.py` document
events, as Frappe 16 runs them. Only the Frappe site is an in-memory stand-in per company. Every
organization and user is synthetic (`party_02`).
"""

import ast
import copy
import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REFERENCE_DOCTYPE = "PLT Party Organization"
CLERK = "party02.clerk@example.test"
VIEWER = "party02.viewer@example.test"
OUTSIDER = "party02.outsider@example.test"


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


class _FrappeProxy(types.ModuleType):
	ValidationError = _ValidationError
	PermissionError = _PermissionError

	def __init__(self, name: str):
		super().__init__(name)
		vars(self)["_"] = lambda text, context=None: text

	def __getattr__(self, attr: str):
		if "site" not in _ACTIVE:
			raise AttributeError(attr)
		return getattr(_ACTIVE["site"], attr)


_ACTIVE: dict[str, object] = {}
FRAPPE_PROXY = _FrappeProxy("frappe")


def _load():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	hooks = importlib.import_module("platform_core.hooks")
	sdk = importlib.import_module("platform_core.sdk")
	return hooks, sdk


hooks, sdk = _load()


class FakeProviderDocument(dict):
	"""In-memory Frappe document for CRM Organization, Customer, Supplier or reference rows."""

	def __init__(self, site: "FakeCompanySite", doctype: str, fields: dict):
		super().__init__(fields)
		self.doctype = doctype
		self["doctype"] = doctype
		self._site = site
		self.flags = types.SimpleNamespace()

	@property
	def name(self) -> str | None:
		return self.get("name")

	def set(self, field: str, field_value: object) -> None:
		self[field] = field_value

	def db_insert(self) -> "FakeProviderDocument":
		table = self._site.tables.setdefault(self.doctype, {})
		row_name = str(self["name"])
		table[row_name] = copy.deepcopy(dict(self))
		return self

	def insert(self) -> "FakeProviderDocument":
		self._site.require_right(self.doctype, "create")
		self._site.run_party_hooks(self, "validate")
		row_name = self._site.assign_name(self.doctype, self)
		self["name"] = row_name
		self._site.tables.setdefault(self.doctype, {})[row_name] = copy.deepcopy(dict(self))
		self._site.run_party_hooks(self, "on_change")
		return self

	def save(self) -> "FakeProviderDocument":
		self._site.require_right(self.doctype, "write")
		self._site.run_party_hooks(self, "validate")
		self._site.tables[self.doctype][str(self["name"])] = copy.deepcopy(dict(self))
		self._site.run_party_hooks(self, "on_change")
		return self


PROVIDER_NAME_FIELDS = {
	"CRM Organization": "organization_name",
	"Customer": "customer_name",
	"Supplier": "supplier_name",
}


class FakeCompanySite:
	"""One isolated tenant company site with its installed provider DocTypes and permissions."""

	def __init__(
		self,
		company_label: str,
		*,
		doctypes: tuple[str, ...] = ("CRM Organization", "Customer", "Supplier"),
		conf: dict | None = None,
		series_for: frozenset[str] = frozenset(),
	):
		self.company_label = company_label
		self.doctypes = set(doctypes) | {REFERENCE_DOCTYPE}
		self.conf = dict(conf or {})
		self.local = types.SimpleNamespace(site=f"{company_label}.example.test", conf=self.conf)
		self.series_for = series_for
		self.counter = 0
		self.tables: dict[str, dict[str, dict]] = {}
		self.tenants: list[str] = []
		self.companies: dict[str, dict] = {}
		self.users: set[str] = set()
		self.identity_links: list[dict] = []
		self.memberships: list[dict] = []
		self.session = types.SimpleNamespace(user=CLERK)
		self.ValidationError = _ValidationError
		self.PermissionError = _PermissionError
		self.grants = {
			CLERK: {
				(dt, right)
				for dt in ("CRM Organization", "Customer", "Supplier")
				for right in ("create", "read", "write", "delete")
			},
			VIEWER: {(dt, "read") for dt in ("CRM Organization", "Customer", "Supplier")},
			OUTSIDER: set(),
		}
		vars(self)["_"] = lambda text, context=None: text
		self.db = types.SimpleNamespace(
			exists=self._db_exists,
			set_value=self._db_set_value,
			delete=self._db_delete,
		)

	def throw(self, message: str, exc: type[Exception] = _ValidationError) -> None:
		raise exc(message)

	def has_permission(self, doctype: str, ptype: str = "read", doc: object = None) -> bool:
		if doc is not None:
			target_name = doc.get("name") if isinstance(doc, dict) else str(doc)
			if target_name not in self.tables.get(doctype, {}):
				return False
		return (doctype, ptype) in self.grants.get(self.session.user, set())

	def require_right(self, doctype: str, right: str, doc: object = None) -> None:
		if not self.has_permission(doctype, right, doc=doc):
			raise _PermissionError(f"No {right} permission for {doctype}")

	def assign_name(self, doctype: str, doc: FakeProviderDocument) -> str:
		table = self.tables.setdefault(doctype, {})
		if doctype in self.series_for:
			self.counter += 1
			return f"{doctype[:4].upper()}-{self.counter:04d}"
		base = str(doc.get(PROVIDER_NAME_FIELDS[doctype]) or "").strip()
		candidate, suffix = base, 0
		while candidate in table:
			suffix += 1
			candidate = f"{base}-{suffix}"
		return candidate

	def run_party_hooks(self, doc: FakeProviderDocument, event: str, *extra: object) -> None:
		current_party = importlib.import_module("platform_core.party")
		for path in hooks.doc_events["*"].get(event, []):
			if path.startswith("platform_core.party."):
				function_name = path.rsplit(".", 1)[1]
				getattr(current_party, function_name)(doc, event, *extra)

	def get_doc(self, doctype_or_fields: str | dict, name: str | None = None) -> FakeProviderDocument:
		if isinstance(doctype_or_fields, dict):
			copied = dict(doctype_or_fields)
			doctype = str(copied.pop("doctype"))
			return FakeProviderDocument(self, doctype, copied)
		stored = self.tables.get(doctype_or_fields, {}).get(str(name))
		if stored is None:
			raise KeyError((doctype_or_fields, name))
		return FakeProviderDocument(self, doctype_or_fields, copy.deepcopy(stored))

	def get_all(
		self,
		doctype: str,
		*,
		filters: dict | None = None,
		fields: list[str] | None = None,
		order_by: str | None = None,
		limit: int = 20,
	) -> list[dict]:
		wanted = filters or {}
		matched = [
			row
			for row in self.tables.get(doctype, {}).values()
			if all(row.get(key) == expected for key, expected in wanted.items())
		]
		selected = fields or ["name"]
		return [{field: row.get(field) for field in selected} for row in matched[:limit]]

	def rename(self, doctype: str, old_name: str, new_name: str, *, merge: bool = False) -> None:
		self.require_right(doctype, "write", doc=old_name)
		table = self.tables.get(doctype, {})
		doc = FakeProviderDocument(self, doctype, copy.deepcopy(table[old_name]))
		self.run_party_hooks(doc, "before_rename", old_name, new_name, merge)
		del table[old_name]
		if not merge or new_name not in table:
			name_field = PROVIDER_NAME_FIELDS.get(doctype)
			if name_field and doc.get(name_field) == old_name:
				doc[name_field] = new_name
			doc["name"] = new_name
			table[new_name] = copy.deepcopy(dict(doc))
		self.run_party_hooks(doc, "after_rename", old_name, new_name, merge)

	def trash(self, doctype: str, name: str) -> None:
		self.require_right(doctype, "delete", doc=name)
		table = self.tables.get(doctype, {})
		doc = FakeProviderDocument(self, doctype, copy.deepcopy(table[name]))
		self.run_party_hooks(doc, "on_trash")
		del table[name]

	def _db_exists(self, doctype: str, name: object) -> bool:
		if doctype == "DocType":
			return str(name) in self.doctypes
		if isinstance(name, dict):
			return bool(self.get_all(doctype, filters=name, limit=1))
		return str(name) in self.tables.get(doctype, {})

	def _db_set_value(
		self, doctype: str, name: str, field: str | dict, new_val: object = None, update_modified: bool = True
	) -> None:
		row = self.tables[doctype][name]
		if isinstance(field, dict):
			row.update(field)
		else:
			row[field] = new_val

	def _db_delete(self, doctype: str, name: str) -> None:
		self.tables.get(doctype, {}).pop(name, None)


@contextmanager
def on_site(site: FakeCompanySite):
	previous = _ACTIVE.get("site")
	_ACTIVE["site"] = site
	try:
		with patch.dict(sys.modules, {"frappe": FRAPPE_PROXY}):
			current_party = importlib.import_module("platform_core.party")
			with (
				patch.object(current_party, "frappe", FRAPPE_PROXY),
				patch.object(current_party, "_", site._),
			):
				yield
	finally:
		if previous is None:
			_ACTIVE.pop("site", None)
		else:
			_ACTIVE["site"] = previous


class TestParty02(unittest.TestCase):
	def setUp(self):
		self.site_a = FakeCompanySite("party_02_company_a")
		self.site_b = FakeCompanySite(
			"party_02_company_b",
			doctypes=("Customer", "Supplier"),
			series_for=frozenset({"Customer"}),
		)

	def test_commercial_name_and_persistent_identity_survive_rename_and_provider_links(self):
		with on_site(self.site_a):
			recorded = sdk.record_organization("  Anadolu Lojistik A.Ş.  ")
			self.assertEqual(recorded.commercial_name, "Anadolu Lojistik A.Ş.")
			self.assertEqual(recorded.provider_doctype, "CRM Organization")
			self.assertEqual(recorded.provider_name, "Anadolu Lojistik A.Ş.")
			self.assertRegex(recorded.organization_id, r"\Aorg_[a-p]{32}\Z")

			# Punctuation and non-Latin scripts in one script pass; invisible or mixed-script names fail.
			japanese = sdk.record_organization("株式会社 北極星")
			self.assertEqual(japanese.commercial_name, "株式会社 北極星")
			self.assertNotEqual(japanese.organization_id, recorded.organization_id)
			with self.assertRaises(_ValidationError):
				sdk.record_organization("pаypal A.Ş.")
			with self.assertRaises(_ValidationError):
				sdk.record_organization("Anadolu\u200d Lojistik A.Ş.")

			# Renaming the provider record updates commercial_name and keeps the exact organization_id.
			self.site_a.rename("CRM Organization", "Anadolu Lojistik A.Ş.", "Anadolu Küresel Lojistik A.Ş.")
			after_rename = sdk.get_organization(recorded.organization_id)
			self.assertEqual(after_rename.organization_id, recorded.organization_id)
			self.assertEqual(after_rename.commercial_name, "Anadolu Küresel Lojistik A.Ş.")
			self.assertEqual(after_rename.provider_name, "Anadolu Küresel Lojistik A.Ş.")

			# Linking the same counterparty organization to Supplier and an existing corporate Customer
			# shares the common organization_id without duplicating fields.
			as_supplier = sdk.record_organization(
				"Anadolu Küresel Lojistik A.Ş.",
				provider_doctype="Supplier",
				organization_id=recorded.organization_id,
			)
			self.assertEqual(as_supplier.organization_id, recorded.organization_id)
			self.assertEqual(
				self.site_a.tables["Supplier"][as_supplier.provider_name]["supplier_type"], "Company"
			)

			existing_customer = self.site_a.get_doc(
				{
					"doctype": "Customer",
					"customer_name": "Marmara Metal Sanayi Ltd. Şti.",
					"customer_type": "Company",
				}
			).insert()
			mapped_customer = sdk.organization_party(existing_customer)
			self.assertEqual(mapped_customer.commercial_name, "Marmara Metal Sanayi Ltd. Şti.")
			self.assertNotEqual(mapped_customer.organization_id, recorded.organization_id)

			# Merging two organizations with different fixed IDs or changing a mapped one to Individual fails.
			with self.assertRaises(_ValidationError):
				self.site_a.rename(
					"CRM Organization", "株式会社 北極星", "Anadolu Küresel Lojistik A.Ş.", merge=True
				)
			existing_customer["customer_type"] = "Individual"
			with self.assertRaises(_ValidationError):
				existing_customer.save()

			# An Individual Customer is a natural person, not an organization.
			individual = self.site_a.get_doc(
				{"doctype": "Customer", "customer_name": "Deniz Kaya", "customer_type": "Individual"}
			).insert()
			with self.assertRaises(_ValidationError):
				sdk.map_organization("Customer", individual.name)

			# Pre-existing corporate records without a reference row yet can be mapped to an existing
			# common organization_id by a writer, while a viewer without write right is refused.
			self.site_a.tables["Customer"]["Eski Müşteri A.Ş."] = {
				"doctype": "Customer",
				"name": "Eski Müşteri A.Ş.",
				"customer_name": "Eski Müşteri A.Ş.",
				"customer_type": "Company",
			}
			self.site_a.session.user = VIEWER
			with self.assertRaises(_PermissionError):
				sdk.map_organization(
					"Customer", "Eski Müşteri A.Ş.", organization_id=recorded.organization_id
				)
			self.site_a.session.user = CLERK
			bound_legacy = sdk.map_organization(
				"Customer", "Eski Müşteri A.Ş.", organization_id=recorded.organization_id
			)
			self.assertEqual(bound_legacy.organization_id, recorded.organization_id)
			with self.assertRaises(_ValidationError):
				sdk.map_organization(
					"Customer", "Eski Müşteri A.Ş.", organization_id=japanese.organization_id
				)

			# Deleting one provider record removes only its reference row; the shared ID still resolves.
			self.site_a.trash("CRM Organization", "Anadolu Küresel Lojistik A.Ş.")
			still_linked = sdk.get_organization(recorded.organization_id)
			self.assertEqual(still_linked.provider_doctype, "Supplier")
			self.assertEqual(still_linked.organization_id, recorded.organization_id)

	def test_recording_creates_no_tenant_company_or_idpass_account(self):
		with on_site(self.site_b):
			recorded = sdk.record_organization("Ege Gıda Ticaret A.Ş.")
			self.assertEqual(recorded.provider_doctype, "Customer")
			self.assertEqual(recorded.provider_name, "CUST-0001")
			self.assertEqual(self.site_b.tables["Customer"]["CUST-0001"]["customer_type"], "Company")

			# Editing customer_name on a series-named Customer updates commercial_name and keeps ID.
			customer_doc = self.site_b.get_doc("Customer", "CUST-0001")
			customer_doc["customer_name"] = "Ege Gıda ve Tarım A.Ş."
			customer_doc.save()
			reloaded = sdk.get_organization(recorded.organization_id)
			self.assertEqual(reloaded.organization_id, recorded.organization_id)
			self.assertEqual(reloaded.commercial_name, "Ege Gıda ve Tarım A.Ş.")

			# Site setting `party_organization_provider` picks a configured corporate provider and
			# refuses ERPNext Company without falling back silently.
			self.site_b.conf["party_organization_provider"] = "Supplier"
			configured_supplier = sdk.record_organization("Gediz Makine Sanayi A.Ş.")
			self.assertEqual(configured_supplier.provider_doctype, "Supplier")
			self.site_b.conf["party_organization_provider"] = "Company"
			with self.assertRaises(_ValidationError):
				sdk.record_organization("Yasak Sağlayıcı A.Ş.")
			self.site_b.conf.pop("party_organization_provider")

			# ERPNext Company is never opened and cannot be selected as a counterparty provider.
			with self.assertRaises(_ValidationError):
				sdk.record_organization("Yanlış Şirket", provider_doctype="Company")
			self.assertEqual(self.site_b.companies, {})
			self.assertEqual(self.site_b.tenants, [])
			self.assertEqual(self.site_b.users, set())
			self.assertEqual(self.site_b.identity_links, [])
			self.assertEqual(self.site_b.memberships, [])

		# On a site without CRM or ERPNext (or with closed modules), the call fails cleanly with 503.
		plain_site = FakeCompanySite("party_02_plain", doctypes=())
		with on_site(plain_site):
			with self.assertRaises(sdk.OrganizationProviderUnavailableError) as missing:
				sdk.record_organization("Boş Site Kuruluşu A.Ş.")
			self.assertEqual(missing.exception.http_status_code, 503)
			self.assertEqual(missing.exception.reason, "no_provider")
			self.assertEqual(plain_site.tables, {})

		closed_site = FakeCompanySite(
			"party_02_closed", doctypes=("CRM Organization",), conf={"closed_app_modules": ["crm"]}
		)
		with on_site(closed_site):
			with self.assertRaises(sdk.OrganizationProviderUnavailableError):
				sdk.record_organization("Kapalı Modül A.Ş.")
			self.assertEqual(closed_site.tables, {})

	def test_company_isolation_and_unauthorized_roles_are_enforced(self):
		with on_site(self.site_a):
			org_a = sdk.record_organization("Trakya Cam Sanayi A.Ş.")

		with on_site(self.site_b):
			# Company B cannot resolve or link to Company A's organization_id.
			with self.assertRaises(LookupError):
				sdk.get_organization(org_a.organization_id)
			with self.assertRaises(_PermissionError):
				sdk.record_organization(
					"Trakya Cam Sanayi A.Ş.",
					provider_doctype="Supplier",
					organization_id=org_a.organization_id,
				)
			org_b = sdk.record_organization("Trakya Cam Sanayi A.Ş.")
			self.assertNotEqual(org_b.organization_id, org_a.organization_id)

			# Unpermitted and guest users write nothing and read nothing without permission.
			snapshot = copy.deepcopy(self.site_b.tables)
			self.site_b.session.user = VIEWER
			with self.assertRaises(_PermissionError):
				sdk.record_organization("Yetkisiz Kayıt A.Ş.")
			self.assertEqual(
				sdk.get_organization(org_b.organization_id).commercial_name, "Trakya Cam Sanayi A.Ş."
			)

			self.site_b.session.user = OUTSIDER
			with self.assertRaises(_PermissionError):
				sdk.get_organization(org_b.organization_id)

			self.site_b.session.user = "Guest"
			with self.assertRaises(_PermissionError):
				sdk.record_organization("Misafir Kayıt A.Ş.")
			with self.assertRaises(_PermissionError):
				sdk.get_organization(org_b.organization_id)
			self.assertEqual(self.site_b.tables, snapshot)

	def test_hooks_doctype_and_sdk_boundaries_hold(self):
		self.assertIn(REFERENCE_DOCTYPE, hooks.ai_write_closed_doctypes)
		wildcard = hooks.doc_events["*"]
		self.assertEqual(wildcard["validate"].count("platform_core.party.validate_organization"), 1)
		self.assertEqual(wildcard["on_change"].count("platform_core.party.sync_organization_reference"), 1)
		self.assertEqual(wildcard["before_rename"].count("platform_core.party.guard_organization_rename"), 1)
		self.assertEqual(
			wildcard["after_rename"].count("platform_core.party.rename_organization_reference"), 1
		)
		self.assertEqual(wildcard["on_trash"].count("platform_core.party.delete_organization_reference"), 1)
		for check_path in (PACKAGE / "party.py", PACKAGE / "sdk" / "organization_party.py"):
			tree = ast.parse(check_path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				imported = (
					[alias.name for alias in node.names]
					if isinstance(node, ast.Import)
					else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
				)
				for mod_name in imported:
					self.assertNotIn(mod_name.split(".")[0], {"crm", "erpnext", "erpnext_bridge"})


if __name__ == "__main__":
	unittest.main()
