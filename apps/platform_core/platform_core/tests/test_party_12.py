# SPDX-License-Identifier: MIT
"""PARTY-12 (CC-P600): link a party to another application by record reference.

Expected behaviour comes from the task:

- A: a party (Contact) links to another application's record using Corecore `record_identity`
  (`custom_plt_surrogate_id`) and Frappe `Dynamic Link` rows on `Contact.links`, without writing
  to the other application's table or opening a User, IDPass account, CRM lead or ledger entry.
- B: when the linked application is uninstalled, the party stays accessible (resolvable, readable
  and editable) without deleting the Contact or failing on dangling Dynamic Link rows.
- Two separate company sites stay isolated, and unauthorized roles read or write nothing.
"""

import ast
import copy
import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]
FIELD = "custom_plt_surrogate_id"
CLERK = "party12.clerk@example.test"
VIEWER = "party12.viewer@example.test"
OUTSIDER = "party12.outsider@example.test"
CLINIC_APP, CLINIC_MODULE, PATIENT = "party12_clinic", "Party12 Clinic", "Party12 Patient"
DESK_APP, DESK_MODULE, TICKET = "party12_desk", "Party12 Desk", "Party12 Ticket"


class _ValidationError(Exception):
	http_status_code = 417


class _LinkValidationError(_ValidationError):
	pass


class _PermissionError(Exception):
	http_status_code = 403


class _DoesNotExistError(Exception):
	http_status_code = 404


def _module(name: str, **attrs) -> types.ModuleType:
	mod = types.ModuleType(name)
	mod.__dict__.update(attrs)
	return mod


class _FrappeProxy(types.ModuleType):
	ValidationError = _ValidationError
	LinkValidationError = _LinkValidationError
	PermissionError = _PermissionError
	DoesNotExistError = _DoesNotExistError
	whitelist = staticmethod(lambda **kw: lambda fn: fn)
	site = None

	def __getattr__(self, attr: str):
		if attr == "_":
			return lambda text, context=None: text
		active = type(self).site
		if active is None and attr == "throw":

			def _throw(message: str, exc: type[Exception] = _ValidationError) -> None:
				raise exc(message)

			return _throw
		return getattr(active, attr)


FRAPPE = _FrappeProxy("frappe")
FRAPPE.__path__ = []
STAND_INS = {
	"frappe": FRAPPE,
	"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=lambda **kw: lambda fn: fn),
	"frappe.custom": _module("frappe.custom", __path__=[]),
	"frappe.custom.doctype": _module("frappe.custom.doctype", __path__=[]),
	"frappe.custom.doctype.custom_field": _module("frappe.custom.doctype.custom_field", __path__=[]),
	"frappe.custom.doctype.custom_field.custom_field": _module(
		"frappe.custom.doctype.custom_field.custom_field", create_custom_field=None
	),
	"platform_core.api": _module("platform_core.api", __path__=[str(PACKAGE / "api")]),
}

if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))
hooks = importlib.import_module("platform_core.hooks")
sdk = importlib.import_module("platform_core.sdk")
sdk_links = importlib.import_module("platform_core.sdk.links")
# Pin the SDK contract module so the product layer returns the same class the test compares with.
STAND_INS["platform_core.sdk.party_reference"] = sys.modules["platform_core.sdk.party_reference"]


class _Row(dict):
	doctype = "Dynamic Link"

	def __init__(self, fields: dict):
		super().__init__(fields)
		self.name = fields.get("name")


class _ContactDoc(dict):
	doctype = "Contact"

	def __init__(self, site: "FakeCompanySite", fields: dict, before: dict | None = None):
		super().__init__(fields)
		self._site = site
		self._before = before
		self.flags = types.SimpleNamespace(ignore_links=False, ignore_permissions=False)
		self.meta = site.get_meta("Contact")
		self.is_new = lambda: self._before is None

	@property
	def name(self) -> str | None:
		return self.get("name")

	def set(self, field: str, field_value: object) -> None:
		if field == "links":
			self[field] = [_Row(dict(row)) for row in (field_value or [])]
		else:
			self[field] = field_value

	def append(self, table: str, row: dict) -> None:
		entry = dict(row)
		entry.setdefault("name", f"dl-{len(self.get(table) or []) + 1}")
		self.setdefault(table, []).append(_Row(entry))

	def get_all_children(self) -> list[_Row]:
		return [_Row(dict(row)) for row in (self.get("links") or [])]

	def get_doc_before_save(self):
		if self._before is None:
			return None
		return _ContactDoc(self._site, copy.deepcopy(self._before), before=self._before)

	def insert(self) -> "_ContactDoc":
		return self._site.save_contact(self, creating=True)

	def save(self) -> "_ContactDoc":
		return self._site.save_contact(self, creating=False)


class FakeCompanySite:
	"""One isolated company site running Contact, Dynamic Link and app uninstall hooks."""

	def __init__(self, company: str):
		self.company = company
		self.conf: dict[str, object] = {}
		self.local = types.SimpleNamespace(
			site=f"{company}.example.test", conf=self.conf, response_headers={}
		)
		self.flags = types.SimpleNamespace(
			in_install=False, in_migrate=False, in_patch=False, in_import=False, mute_messages=False
		)
		self.session = types.SimpleNamespace(user=CLERK)
		self.installed_apps = ["frappe", "platform_core", CLINIC_APP, DESK_APP]
		self.doctype_apps = {
			"DocType": "frappe",
			"Contact": "frappe",
			"Dynamic Link": "frappe",
			"User": "frappe",
			PATIENT: CLINIC_APP,
			TICKET: DESK_APP,
		}
		self.tables: dict[str, dict[str, dict]] = {
			"Module Def": {
				CLINIC_MODULE: {"name": CLINIC_MODULE, "app_name": CLINIC_APP},
				DESK_MODULE: {"name": DESK_MODULE, "app_name": DESK_APP},
			},
			"DocType": {
				dt: {"name": dt, "module": mod}
				for dt, mod in (
					("DocType", "Core"),
					("Contact", "Contacts"),
					("Dynamic Link", "Core"),
					("User", "Core"),
					(PATIENT, CLINIC_MODULE),
					(TICKET, DESK_MODULE),
				)
			},
			"Contact": {},
			"Dynamic Link": {},
			"User": {CLERK: {"name": CLERK}},
			PATIENT: {},
			TICKET: {},
		}
		self.restricted_records: set[tuple[str, str]] = set()
		self.grants = {
			CLERK: {
				("Contact", "create"),
				("Contact", "read"),
				("Contact", "write"),
				(PATIENT, "read"),
				(TICKET, "read"),
			},
			VIEWER: {("Contact", "read"), (PATIENT, "read"), (TICKET, "read")},
			OUTSIDER: set(),
		}
		self.saves = 0
		self.users: set[str] = set()
		self.memberships: list[dict] = []
		self.opportunities: list[dict] = []
		self.gl_entries: list[dict] = []
		self.db = types.SimpleNamespace(
			exists=self._db_exists,
			get_value=self._db_get_value,
			delete=self._db_delete,
		)

	def throw(self, message: str, exc: type[Exception] = _ValidationError) -> None:
		raise exc(message)

	def get_installed_apps(self, **_kwargs) -> list[str]:
		return list(self.installed_apps)

	def get_doctype_app(self, doctype: str) -> str:
		if doctype not in self.doctype_apps:
			raise _DoesNotExistError(doctype)
		return self.doctype_apps[doctype]

	def get_meta(self, doctype: str):
		if doctype not in self.tables["DocType"]:
			raise _DoesNotExistError(doctype)
		fields = []
		if doctype == "Dynamic Link":
			fields = [
				types.SimpleNamespace(fieldname="link_doctype", fieldtype="Link", options="DocType"),
				types.SimpleNamespace(
					fieldname="link_name", fieldtype="Dynamic Link", options="link_doctype"
				),
			]
		return types.SimpleNamespace(
			issingle=False,
			istable=(doctype == "Dynamic Link"),
			is_virtual=False,
			fields=fields,
			has_field=lambda name: doctype == "Contact" and name == FIELD,
		)

	def has_permission(
		self, doctype: str, ptype: str = "read", doc: object = None, user: str | None = None
	) -> bool:
		actor = user or self.session.user
		if doc is not None:
			name = doc.get("name") if isinstance(doc, dict) else str(doc)
			if name not in self.tables.get(doctype, {}):
				return False
			if (doctype, name) in self.restricted_records and actor != "Administrator":
				return False
		return (doctype, ptype) in self.grants.get(actor, set())

	def get_doc(self, doctype: str | dict, name: str | None = None):
		if isinstance(doctype, dict):
			copied = copy.deepcopy(doctype)
			dt = copied.pop("doctype")
			if dt == "Contact":
				return _ContactDoc(self, copied)
			raise AssertionError(dt)
		if doctype not in self.tables or str(name) not in self.tables[doctype]:
			raise _DoesNotExistError(f"{doctype} {name}")
		stored = copy.deepcopy(self.tables[doctype][str(name)])
		if doctype == "Contact":
			stored["links"] = [_Row(row) for row in stored.get("links") or []]
			return _ContactDoc(self, stored, before=copy.deepcopy(stored))
		return types.SimpleNamespace(**stored, get_title=lambda: stored.get("title") or stored["name"])

	def get_all(self, doctype: str, *, filters: dict | None = None, pluck: str | None = None, **_kw):
		wanted = filters or {}
		rows = []
		for row in self.tables.get(doctype, {}).values():
			ok = True
			for key, rule in wanted.items():
				val = row.get(key)
				if isinstance(rule, tuple) and rule[0] == "in":
					ok = val in set(rule[1])
				else:
					ok = val == rule
				if not ok:
					break
			if ok:
				rows.append(row.get(pluck) if pluck else copy.deepcopy(row))
		return rows

	def _sync_dynamic_link_table(self) -> None:
		rows: dict[str, dict] = {}
		for contact_name, contact in self.tables["Contact"].items():
			for idx, link in enumerate(contact.get("links") or [], start=1):
				row_name = str(link.get("name") or f"{contact_name}-{idx}")
				rows[row_name] = {
					"name": row_name,
					"parenttype": "Contact",
					"parent": contact_name,
					"idx": idx,
					"link_doctype": link.get("link_doctype"),
					"link_name": link.get("link_name"),
				}
		self.tables["Dynamic Link"] = rows

	def _run_hook_path(self, path: str, *args) -> None:
		mod_name, fn_name = path.rsplit(".", 1)
		getattr(importlib.import_module(mod_name), fn_name)(*args)

	def save_contact(self, doc: _ContactDoc, *, creating: bool) -> _ContactDoc:
		right = "create" if creating else "write"
		if not self.has_permission("Contact", right, doc=None if creating else doc.name):
			raise _PermissionError(f"No {right} permission for Contact")
		if creating:
			for path in hooks.doc_events["Contact"].get("before_insert", []):
				self._run_hook_path(path, doc, "before_insert")
			base = " ".join(
				p.strip() for p in (doc.get("first_name"), doc.get("last_name")) if p and p.strip()
			)
			candidate, n = base, 0
			while candidate in self.tables["Contact"]:
				n += 1
				candidate = f"{base}-{n}"
			doc["name"] = candidate
		for path in hooks.doc_events["Contact"].get("before_validate", []):
			self._run_hook_path(path, doc, "before_validate")
		# Frappe 16 Contact.validate -> set_link_title (frappe/contacts/address_and_contact.py:197-204).
		for link in doc.get("links") or []:
			linked_doc = self.get_doc(str(link.get("link_doctype")), str(link.get("link_name")))
			link["link_title"] = linked_doc.get_title()
		sdk_links.check_links(doc, "validate")
		for path in hooks.doc_events["Contact"].get("validate", []):
			self._run_hook_path(path, doc, "validate")
		stored = copy.deepcopy(dict(doc))
		stored["links"] = [dict(row) for row in (doc.get("links") or [])]
		self.tables["Contact"][str(doc.name)] = stored
		self._sync_dynamic_link_table()
		self.saves += 1
		return doc

	def add_app_record(self, doctype: str, name: str, *, restricted: bool = False, **fields) -> dict:
		row = {"doctype": doctype, "name": name, **fields}
		self.tables[doctype][name] = row
		if restricted:
			self.restricted_records.add((doctype, name))
		return copy.deepcopy(row)

	def rename_contact(self, old_name: str, new_name: str) -> None:
		row = self.tables["Contact"].pop(old_name)
		row["name"] = new_name
		self.tables["Contact"][new_name] = row
		self._sync_dynamic_link_table()

	def uninstall_app(self, app_name: str, *, run_hooks: bool = True) -> None:
		# Frappe 16 installer.py:482-495, 620-626.
		if run_hooks:
			for path in getattr(hooks, "before_app_uninstall", []):
				self._run_hook_path(path, app_name)
		modules = [m["name"] for m in self.tables["Module Def"].values() if m.get("app_name") == app_name]
		doctypes = [d["name"] for d in self.tables["DocType"].values() if d.get("module") in modules]
		for dt in doctypes:
			self.tables.pop(dt, None)
			self.tables["DocType"].pop(dt, None)
			self.doctype_apps.pop(dt, None)
		for mod in modules:
			self.tables["Module Def"].pop(mod, None)
		if app_name in self.installed_apps:
			self.installed_apps.remove(app_name)

	def _db_exists(self, doctype: str, name: object) -> bool:
		if isinstance(name, dict):
			return bool(self.get_all(doctype, filters=name))
		return str(name) in self.tables.get(doctype, {})

	def _db_get_value(self, doctype: str, filters: object, fieldname: str = "name"):
		if isinstance(filters, dict):
			matches = self.get_all(doctype, filters=filters)
			return matches[0].get(fieldname) if matches else None
		row = self.tables.get(doctype, {}).get(str(filters))
		return row.get(fieldname) if row else None

	def _db_delete(self, doctype: str, filters: object) -> None:
		if doctype == "Dynamic Link" and isinstance(filters, dict):
			targets = set(filters["link_doctype"][1])
			for contact in self.tables["Contact"].values():
				contact["links"] = [
					row for row in (contact.get("links") or []) if row.get("link_doctype") not in targets
				]
			self._sync_dynamic_link_table()
			return
		if isinstance(filters, str):
			self.tables.get(doctype, {}).pop(filters, None)


@contextmanager
def on_site(site: FakeCompanySite):
	previous = _FrappeProxy.site
	_FrappeProxy.site = site
	try:
		kept = {}
		with patch.dict(sys.modules, STAND_INS):
			sys.modules.pop("platform_core.party_reference", None)
			for name in (
				"platform_core.party",
				"platform_core.record_identity",
				"platform_core.api.record_identity",
				"platform_core.party_reference",
			):
				kept[name] = importlib.import_module(name)
		sys.modules.update(kept)
		with patch.dict(sys.modules, STAND_INS):
			targets = list(kept.values())
			stack = [patch.object(mod, "frappe", FRAPPE) for mod in targets if hasattr(mod, "frappe")]
			stack += [patch.object(mod, "_", FRAPPE._) for mod in targets if hasattr(mod, "_")]
			for active in stack:
				active.start()
			try:
				yield kept["platform_core.party"], kept["platform_core.api.record_identity"]
			finally:
				for active in reversed(stack):
					active.stop()
	finally:
		_FrappeProxy.site = previous


class TestParty12(unittest.TestCase):
	def setUp(self):
		self.site_a = FakeCompanySite("party_12_company_a")
		self.site_b = FakeCompanySite("party_12_company_b")

	def test_party_links_to_other_app_with_record_identity_without_writing_app_table(self):
		with on_site(self.site_a):
			patient_before = self.site_a.add_app_record(PATIENT, "PAT-1201", title="Derya Clinic File")
			contact = self.site_a.get_doc(
				{"doctype": "Contact", "first_name": "Derya", "last_name": "Arslan"}
			).insert()
			surrogate_id = contact[FIELD]
			self.assertRegex(surrogate_id, r"\Arid_[a-p]{32}\Z")
			saves_before = self.site_a.saves

			linked = sdk.link_party_reference(surrogate_id, PATIENT, "PAT-1201")
			self.assertEqual(
				linked,
				sdk.PartyRecordReference(
					contact="Derya Arslan",
					surrogate_id=surrogate_id,
					link_doctype=PATIENT,
					link_name="PAT-1201",
				),
			)
			# Repeat call by Contact name or surrogate ID adds no second Dynamic Link and saves nothing.
			self.assertEqual(sdk.link_party_reference("Derya Arslan", PATIENT, "PAT-1201"), linked)
			self.assertEqual(self.site_a.saves, saves_before + 1)
			stored_links = self.site_a.tables["Contact"]["Derya Arslan"]["links"]
			self.assertEqual(len(stored_links), 1)
			self.assertEqual(
				(stored_links[0]["link_doctype"], stored_links[0]["link_name"]), (PATIENT, "PAT-1201")
			)
			# Nothing was written to the other application's table or out-of-scope domains.
			self.assertEqual(self.site_a.tables[PATIENT]["PAT-1201"], patient_before)
			self.assertEqual(self.site_a.users, set())
			self.assertEqual(self.site_a.memberships, [])
			self.assertEqual(self.site_a.opportunities, [])
			self.assertEqual(self.site_a.gl_entries, [])

			# Renaming the Contact keeps surrogate_id; both forward and reverse lookups resolve it.
			self.site_a.rename_contact("Derya Arslan", "Derya Arslan Yildiz")
			(after_rename,) = sdk.party_references(surrogate_id)
			self.assertEqual(after_rename.contact, "Derya Arslan Yildiz")
			self.assertEqual(after_rename.surrogate_id, surrogate_id)
			self.assertEqual(sdk.parties_for_reference(PATIENT, "PAT-1201"), (after_rename,))

			# Core framework and identity types, blank parties and invalid surrogate IDs are refused.
			self.site_a.grants[CLERK].add(("User", "read"))
			for core_target, core_record in (
				("User", CLERK),
				("DocType", PATIENT),
				("Contact", "Derya Arslan Yildiz"),
			):
				with self.assertRaises(_LinkValidationError):
					sdk.link_party_reference(surrogate_id, core_target, core_record)
			for blank in ("", "   ", None):
				with self.assertRaises(_ValidationError):
					sdk.link_party_reference(blank, PATIENT, "PAT-1201")
			with self.assertRaises(ValueError):
				sdk.PartyRecordReference("Derya", "not-a-surrogate", PATIENT, "PAT-1201")
			for check_path in (PACKAGE / "party_reference.py", PACKAGE / "sdk" / "party_reference.py"):
				tree = ast.parse(check_path.read_text(encoding="utf-8"))
				for node in ast.walk(tree):
					names = (
						[a.name for a in node.names]
						if isinstance(node, ast.Import)
						else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
					)
					for mod in names:
						self.assertNotIn(mod.split(".")[0], {"crm", "erpnext", "erpnext_bridge", "helpdesk"})

	def test_party_stays_accessible_and_editable_when_linked_app_is_uninstalled(self):
		with on_site(self.site_a) as (party, identity_api):
			self.site_a.add_app_record(PATIENT, "PAT-1201", title="Derya Clinic File")
			self.site_a.add_app_record(PATIENT, "PAT-1202", title="Emre Clinic File")
			self.site_a.add_app_record(TICKET, "TCK-1209", title="Support Case")
			derya = self.site_a.get_doc(
				{"doctype": "Contact", "first_name": "Derya", "last_name": "Arslan"}
			).insert()
			emre = self.site_a.get_doc(
				{"doctype": "Contact", "first_name": "Emre", "last_name": "Koc"}
			).insert()
			derya_id, emre_id = derya[FIELD], emre[FIELD]

			sdk.link_party_reference(derya_id, PATIENT, "PAT-1201")
			sdk.link_party_reference(derya_id, TICKET, "TCK-1209")
			sdk.link_party_reference(emre_id, PATIENT, "PAT-1202")

			# Closed module refuses new links and hides closed references while keeping stored links.
			self.site_a.conf["closed_app_modules"] = [DESK_APP]
			self.assertEqual([r.link_doctype for r in sdk.party_references(derya_id)], [PATIENT])
			with self.assertRaises(_LinkValidationError):
				sdk.link_party_reference(emre_id, TICKET, "TCK-1209")
			self.site_a.conf.pop("closed_app_modules")

			# Uninstalling CLINIC_APP never deletes Contacts (even Emre, whose only link was PATIENT).
			guard = Mock()
			name = "platform_core.shell.module_data_deletion"
			with patch.dict(sys.modules, {name: _module(name, refuse_unapproved_removal=guard)}):
				self.site_a.uninstall_app(CLINIC_APP)
			guard.assert_called_once_with(CLINIC_APP)
			self.assertEqual(identity_api.find_readable("Contact", derya_id), "Derya Arslan")
			self.assertEqual(identity_api.find_readable("Contact", emre_id), "Emre Koc")
			self.assertEqual([r.link_doctype for r in sdk.party_references(derya_id)], [TICKET])
			self.assertEqual(sdk.party_references(emre_id), ())
			emre_doc = self.site_a.get_doc("Contact", "Emre Koc")
			emre_doc.set("middle_name", "Can")
			emre_doc.save()
			self.assertEqual(party.person_name(emre_doc).display_name("tr"), "Emre Can Koc")

			# Force uninstall without app hooks leaves a dangling row until before_validate cleans it;
			# meanwhile a brand-new link to the uninstalled DocType is still rejected.
			self.site_a.uninstall_app(DESK_APP, run_hooks=False)
			self.assertEqual(sdk.party_references(derya_id), ())
			derya_doc = self.site_a.get_doc("Contact", "Derya Arslan")
			derya_doc.set("middle_name", "Ece")
			derya_doc.save()
			self.assertEqual(party.person_name(derya_doc).display_name("tr"), "Derya Ece Arslan")
			self.assertEqual(self.site_a.tables["Contact"]["Derya Arslan"]["links"], [])
			with self.assertRaises(_LinkValidationError):
				sdk.link_party_reference(derya_id, TICKET, "TCK-1209")
			with self.assertRaises((_DoesNotExistError, _LinkValidationError)):
				bad = self.site_a.get_doc("Contact", "Derya Arslan")
				bad.append("links", {"link_doctype": TICKET, "link_name": "TCK-1209"})
				bad.save()

	def test_company_isolation_and_unauthorized_roles_are_enforced(self):
		with on_site(self.site_a):
			self.site_a.add_app_record(PATIENT, "PAT-1201")
			self.site_a.add_app_record(PATIENT, "PAT-SECRET-99", restricted=True)
			contact_a = self.site_a.get_doc(
				{"doctype": "Contact", "first_name": "Derya", "last_name": "Arslan"}
			).insert()
			id_a = contact_a[FIELD]
			sdk.link_party_reference(id_a, PATIENT, "PAT-1201")

			# Unreadable target record gives the same error as a missing record and never leaks its name.
			with self.assertRaises(_LinkValidationError) as restricted_err:
				sdk.link_party_reference(id_a, PATIENT, "PAT-SECRET-99")
			with self.assertRaises(_LinkValidationError) as missing_err:
				sdk.link_party_reference(id_a, PATIENT, "PAT-MISSING-00")
			self.assertNotIn("PAT-SECRET-99", str(restricted_err.exception))
			self.assertEqual(str(restricted_err.exception), str(missing_err.exception))

			snapshot_a = copy.deepcopy(self.site_a.tables)
			self.site_a.session.user = VIEWER
			with self.assertRaises(_PermissionError):
				sdk.link_party_reference(id_a, PATIENT, "PAT-1201")
			self.assertEqual(len(sdk.party_references(id_a)), 1)

			for unpermitted in (OUTSIDER, "Guest"):
				self.site_a.session.user = unpermitted
				with self.assertRaises(_PermissionError):
					sdk.link_party_reference(id_a, PATIENT, "PAT-1201")
				with self.assertRaises(_PermissionError):
					sdk.party_references(id_a)
				with self.assertRaises((_PermissionError, _LinkValidationError)):
					sdk.parties_for_reference(PATIENT, "PAT-1201")
			self.assertEqual(self.site_a.tables, snapshot_a)

		with on_site(self.site_b):
			self.site_b.add_app_record(PATIENT, "PAT-1201")
			# Company B cannot resolve or link Company A's surrogate_id and sees no links on its own PAT-1201.
			with self.assertRaises(_PermissionError):
				sdk.party_references(id_a)
			with self.assertRaises(_PermissionError):
				sdk.link_party_reference(id_a, PATIENT, "PAT-1201")
			self.assertEqual(sdk.parties_for_reference(PATIENT, "PAT-1201"), ())


if __name__ == "__main__":
	unittest.main()
