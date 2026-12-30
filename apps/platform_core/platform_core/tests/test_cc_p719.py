# SPDX-License-Identifier: MIT
"""CC-P719 (HYB-CUSTOM01): preserve tenant customizations across application upgrades.

Expected behaviour from task CC-P719:

- Trial check: isolated `custom01` trial application in a temporary folder (never installed in
  production), two isolated tenant sites (`custom01-a.localhost` and `custom01-b.localhost`), an
  authorized `Tenant Admin` role and an unauthorized `Custom01 Clerk` role, plus verification of
  the installed Frappe version, compatibility range and MIT license.
- Acceptance A: `Tenant Admin` adds a `Custom Field` and changes a field label with a
  `Property Setter` on only one of the two tenant sites. A compatible application upgrade loses no
  field, no label override and no stored business record on the customized tenant, and leaks no
  customization to the second tenant.
- Acceptance B and boundary: when an incoming application upgrade has a field type conflict with a
  tenant customization, migration stops before schema and customization writes so there is no
  silent data loss on the customized tenant and no change on the other tenant.
"""

from __future__ import annotations

import copy
import json
import tempfile
import tomllib
import unittest
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import frappe
from frappe import migrate
from frappe.custom.doctype.custom_field.custom_field import CustomField
from frappe.custom.doctype.property_setter.property_setter import PropertySetter
from frappe.modules.utils import sync_customizations_for_doctype
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from platform_core import hooks
from platform_core.access import api as access_api
from platform_core.access import customization, tenant_admin, tenant_customizations
from platform_core.site_upgrade import GROUP_DONE, GROUP_FAILED, REASON_INCOMPATIBLE, StagedSiteUpgrade
from platform_core.tests.cc_p719_fake_records import FakeUpgradeRecords

TRIAL_APP = "custom01"
TRIAL_MODULE = "Custom01"
DOCTYPE = "Custom01 Order"
SITE_A = "custom01-a.localhost"
SITE_B = "custom01-b.localhost"
ADMIN_USER = "Administrator"
TENANT_ADMIN_USER = "custom01.admin@example.test"
CLERK_USER = "custom01.clerk@example.test"
CLERK_ROLE = "Custom01 Clerk"
CUSTOM_FIELD_NAME = "custom_delivery_note"
BEFORE_MIGRATE_HOOK = "platform_core.access.tenant_customizations.guard_upgrade_customizations"
AFTER_MIGRATE_HOOK = "platform_core.access.tenant_customizations.restore_upgrade_customizations"

CUSTOM_FIELD_DEFAULTS = {
	"fieldname": None, "label": None, "fieldtype": "Data", "options": None, "insert_after": None,
	"length": 0, "permlevel": 0, "reqd": 0, "hidden": 0, "read_only": 0, "unique": 0,
	"in_list_view": 0, "in_standard_filter": 0, "bold": 0, "default": None, "description": None,
	"fetch_from": None, "depends_on": None, "mandatory_depends_on": None, "read_only_depends_on": None,
	"is_system_generated": 0, "is_virtual": 0, "ignore_xss_filter": 0, "idx": 0,
}

PROPERTY_SETTER_DEFAULTS = {
	"doctype_or_field": "DocField", "doc_type": None, "field_name": None, "row_name": None,
	"property": None, "property_type": "Data", "value": None, "is_system_generated": 0,
}


def _docfield(fieldname: str, fieldtype: str = "Data", **attributes) -> dict:
	"""Build one standard DocField dictionary for the synthetic trial DocType."""
	base = {**CUSTOM_FIELD_DEFAULTS, "fieldname": fieldname, "fieldtype": fieldtype}
	base.update({"label": fieldname.replace("_", " ").title(), "in_list_view": 1, "description": f"Trial field {fieldname}."})
	return {**base, **attributes}


class FakeCustomizationUpgradePort(FakeUpgradeRecords):
	"""In-memory domain port double for unit testing `CustomizationUpgradeGuard`."""

	def __init__(
		self,
		site: str,
		*,
		fields: list[dict] | None = None,
		properties: list[dict] | None = None,
		existing_fields: dict[tuple[str, str], dict] | None = None,
		incoming: list[dict] | None = None,
		adopted_standard_fields: set[tuple[str, str]] | None = None,
	) -> None:
		self._site = site
		self.stored_fields = [dict(row) for row in (fields or [])]
		self.stored_properties = [dict(row) for row in (properties or [])]
		self.existing_fields = {key: dict(row) for key, row in (existing_fields or {}).items()}
		self.incoming = [dict(row) for row in (incoming or [])]
		self.adopted_standard_fields = set(adopted_standard_fields or set())
		self.snapshots: dict[str, dict] = {}
		self.deleted_duplicates: list[tuple[str, str]] = []
		self.live_setters: dict[tuple[str, str], dict] = {}
		self.standard_doctypes: set[str] = set()

	def site_name(self) -> str:
		"""Return the synthetic tenant site host name."""
		return self._site

	def tenant_fields(self) -> list[dict]:
		"""Return the tenant's own Custom Field definitions; like Frappe, a row of an app is left out."""
		return [dict(row) for row in self.stored_fields if not row.get("is_system_generated")]

	def tenant_properties(self) -> list[dict]:
		"""Return the tenant's unlocked label and hidden Property Setter rows, not the rows of an app."""
		return [dict(row) for row in self.stored_properties if not row.get("is_system_generated")]

	def current_field(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the pre-upgrade field definition on `doctype`."""
		found = self.existing_fields.get((doctype, fieldname))
		return dict(found) if found is not None else None

	def incoming_fields(self, target_doctypes: set[str]) -> list[dict]:
		"""Return incoming application field definitions for `target_doctypes`."""
		return [dict(row) for row in self.incoming if row["dt"] in target_doctypes]

	def save_snapshot(self, snapshot: dict) -> None:
		"""Store the pre-upgrade customization snapshot keyed by site."""
		self.snapshots[self._site] = copy.deepcopy(snapshot)

	def load_snapshot(self) -> dict | None:
		"""Return the unfinished snapshot of this site, or None."""
		return copy.deepcopy(self.snapshots.get(self._site))

	def clear_snapshot(self) -> None:
		"""Delete the snapshot of this site after a successful restore."""
		self.snapshots.pop(self._site, None)

	def field_setters(self, doctype: str, fieldname: str) -> dict:
		"""Return the stored type, options and length setters of one field."""
		return dict(self.live_setters.get((doctype, fieldname), {}))

	def file_backed_doctypes(self, target_doctypes: set[str]) -> set[str]:
		"""Return the target types that an application file defines."""
		return set(target_doctypes) & self.standard_doctypes

	def standard_docfield(self, doctype: str, fieldname: str) -> dict | None:
		"""Return the standard DocField after schema sync if adopted."""
		if (doctype, fieldname) not in self.adopted_standard_fields:
			return None
		matches = (row for row in self.incoming if (row["dt"], row["fieldname"], row.get("source")) == (doctype, fieldname, "doctype"))
		return next((dict(row) for row in matches), None)

	def delete_duplicate_custom_field(self, doctype: str, fieldname: str) -> bool:
		"""Remove a Custom Field row after compatible adoption into a standard DocField."""
		before_count = len(self.stored_fields)
		self.stored_fields = [
			row for row in self.stored_fields if not (row["dt"] == doctype and row["fieldname"] == fieldname)
		]
		removed = len(self.stored_fields) != before_count
		if removed:  # `CustomField.on_trash` deletes every Property Setter of the field too.
			self.live_setters.pop((doctype, fieldname), None)
			self.stored_properties = [row for row in self.stored_properties if (row["doctype"], row["fieldname"]) != (doctype, fieldname)]
			self.deleted_duplicates.append((doctype, fieldname))
		return removed

	def ensure_tenant_custom_field(self, field_row: dict) -> bool:
		"""Restore a tenant Custom Field overwritten during migration."""
		for index, existing in enumerate(self.stored_fields):
			if existing["dt"] == field_row["dt"] and existing["fieldname"] == field_row["fieldname"]:
				if existing == field_row:
					return False
				self.stored_fields[index] = dict(field_row)
				return True
		self.stored_fields.append(dict(field_row))
		return True

	def ensure_tenant_property(self, property_row: dict, level_rule: bool = False) -> bool:
		"""Restore a tenant label or hidden Property Setter overwritten during migration."""
		key = (property_row["doctype"], property_row["fieldname"], property_row["property"])
		for index, existing in enumerate(self.stored_properties):
			if (existing["doctype"], existing["fieldname"], existing["property"]) == key:
				if existing["value"] == property_row["value"] and not existing.get("is_system_generated"):
					return False
				self.stored_properties[index] = dict(property_row)
				return True
		self.stored_properties.append(dict(property_row))
		return True


class _TrialMeta:
	"""Merged DocType metadata for one isolated trial tenant site."""

	def __init__(self, site: TrialTenantSite, doctype_name: str) -> None:
		definition = site.doctypes[doctype_name]
		self.name = doctype_name
		self.module = definition["module"]
		self.istable = 0
		self.issingle = 0
		self.custom = 0
		merged = [frappe._dict({**copy.deepcopy(row), "is_custom_field": 0}) for row in definition["fields"]]
		for custom_row in sorted(site.custom_fields.values(), key=lambda row: (row.get("idx") or 999, row["name"])):
			if custom_row["dt"] == doctype_name:
				merged.append(frappe._dict({**copy.deepcopy(custom_row), "is_custom_field": 1}))
		for setter_row in site.property_setters.values():
			if setter_row["doc_type"] == doctype_name and setter_row["doctype_or_field"] == "DocField":
				for field_entry in merged:
					if field_entry.fieldname == setter_row["field_name"]:
						cast_val: object = setter_row["value"]
						if setter_row.get("property_type") in ("Check", "Int"):
							cast_val = int(str(cast_val or "0"))
						field_entry[setter_row["property"]] = cast_val
						break
		self.fields = merged

	def get_field(self, fieldname: str):
		"""Return the merged field definition for `fieldname`, or None."""
		return next((entry for entry in self.fields if entry.fieldname == fieldname), None)

	def has_field(self, fieldname: str) -> bool:
		"""Return True when `fieldname` exists in the merged definition."""
		return self.get_field(fieldname) is not None


class _StoredDoc:
	"""In-memory Frappe Document adapter running the real platform guards on save and delete."""

	def __init__(self, site: TrialTenantSite, fields: dict, *, is_new_record: bool) -> None:
		self._site = site
		self._unsaved = is_new_record
		defaults = CUSTOM_FIELD_DEFAULTS if fields.get("doctype") == "Custom Field" else PROPERTY_SETTER_DEFAULTS
		merged = {**defaults, **fields}
		self._before_save = None if is_new_record else copy.deepcopy(merged)
		self.flags = frappe._dict()
		for key, attr_value in merged.items():
			setattr(self, key, attr_value)
		setattr(self, "is_new", self._check_unsaved)

	def _check_unsaved(self) -> bool:
		"""Return True before the document has been inserted."""
		return self._unsaved

	def get(self, key: str, default=None):
		"""Read one field attribute with an optional fallback."""
		return getattr(self, key, default)

	def update(self, incoming: dict) -> None:
		"""Merge incoming dictionary keys onto this document."""
		for key, attr_value in incoming.items():
			setattr(self, key, attr_value)

	def get_doc_before_save(self):
		"""Return the stored state prior to in-memory edits."""
		return None if self._before_save is None else frappe._dict(copy.deepcopy(self._before_save))

	def insert(self, ignore_permissions: bool = False):
		"""Run role permissions, autonaming and platform guards, then store the row."""
		if not ignore_permissions:
			self._site.require_doc_permission(self.doctype, "create")
		if self.doctype == "Custom Field":
			CustomField.set_fieldname(self)
			self.name = f"{self.dt}-{self.fieldname}"
			tenant_admin.guard_custom_field(self, "before_insert")
			if not self.flags.get("ignore_validate"):
				if self._site.get_meta(self.dt).has_field(self.fieldname):
					frappe.throw(f"Field {self.fieldname} already exists in {self.dt}", frappe.ValidationError)
				tenant_admin.guard_custom_field(self, "validate")
		elif self.doctype == "Property Setter":
			PropertySetter.autoname(self)
			customization.guard_property_setter(self, "before_insert")
			if not self.flags.get("ignore_validate"):
				customization.guard_property_setter(self, "validate")
				self._site.delete_matching_property_setter(self)
		self.db_insert()
		return self

	def save(self, ignore_permissions: bool = False):
		"""Run write permissions and validation guards, then persist changes."""
		if not ignore_permissions:
			self._site.require_doc_permission(self.doctype, "write")
		if self.doctype == "Custom Field" and not self.flags.get("ignore_validate"):
			from frappe.custom.doctype.customize_form.customize_form import CustomizeForm

			if (
				not self.is_virtual
				and self._before_save is not None
				and self._before_save["fieldtype"] != self.fieldtype
				and not CustomizeForm.allow_fieldtype_change(self._before_save["fieldtype"], self.fieldtype)
			):
				frappe.throw("Incompatible fieldtype change", frappe.ValidationError)
			tenant_admin.guard_custom_field(self, "validate")
		elif self.doctype == "Property Setter" and not self.flags.get("ignore_validate"):
			customization.guard_property_setter(self, "validate")
		self.db_update()
		return self

	def db_insert(self) -> None:
		"""Write the new row directly into the site store."""
		if self.doctype == "Custom Field":
			if not getattr(self, "name", None):
				CustomField.autoname(self)
			self.is_system_generated = int(self.is_system_generated or 0)
			self.owner = getattr(self, "owner", None) or frappe.session.user
			self._site.custom_fields[self.name] = self._as_row()
			self._site.ensure_column(self.dt, self.fieldname, self.fieldtype)
		elif self.doctype == "Property Setter":
			if not getattr(self, "name", None):
				PropertySetter.autoname(self)
			self.is_system_generated = int(self.is_system_generated or 0)
			self._site.property_setters[self.name] = self._as_row()
		self._unsaved = False
		self._before_save = copy.deepcopy(self._as_row())

	def db_update(self) -> None:
		"""Overwrite the stored row in the site store."""
		row = self._as_row()
		if self.doctype == "Custom Field":
			self._site.custom_fields[self.name] = row
			self._site.ensure_column(self.dt, self.fieldname, self.fieldtype)
		elif self.doctype == "Property Setter":
			self._site.property_setters[self.name] = row
		self._before_save = copy.deepcopy(row)

	def _as_row(self) -> dict:
		excluded = {"_site", "_unsaved", "_before_save", "flags", "is_new"}
		return {key: copy.deepcopy(val) for key, val in self.__dict__.items() if key not in excluded}


class TrialBench:
	"""Isolated temporary bench holding the synthetic `custom01` app on disk."""

	def __init__(self, test_case: unittest.TestCase) -> None:
		directory = tempfile.TemporaryDirectory(prefix="cc-p719-")
		test_case.addCleanup(directory.cleanup)
		self.root = Path(directory.name)
		self.app_root = self.root / "apps" / TRIAL_APP / TRIAL_APP
		(self.app_root / "doctype" / "custom01_order").mkdir(parents=True)
		(self.app_root / "modules.txt").write_text(f"{TRIAL_MODULE}\n", encoding="utf-8")
		self.version = "1.0.0"
		self.write_release(
			"1.0.0",
			fields=[
				_docfield("title", "Data", label="Title", reqd=1),
				_docfield("reference", "Data", label="Reference"),
			],
		)

	def write_release(
		self,
		release_version: str,
		*,
		fields: list[dict],
		synced_custom_fields: list[dict] | None = None,
		synced_property_setters: list[dict] | None = None,
	) -> None:
		"""Write the `custom01` release files onto the temporary bench."""
		self.version = release_version
		doctype_file = self.app_root / "doctype" / "custom01_order" / "custom01_order.json"
		doctype_payload = {
			"doctype": "DocType",
			"name": DOCTYPE,
			"module": TRIAL_MODULE,
			"custom": 0,
			"istable": 0,
			"issingle": 0,
			"fields": fields,
		}
		doctype_file.write_text(json.dumps(doctype_payload), encoding="utf-8")
		custom_folder = self.app_root / "custom"
		custom_file = custom_folder / "custom01_order.json"
		if synced_custom_fields is not None or synced_property_setters is not None:
			custom_folder.mkdir(exist_ok=True)
			custom_payload = {
				"doctype": DOCTYPE,
				"sync_on_migrate": 1,
				"custom_fields": synced_custom_fields or [],
				"property_setters": synced_property_setters or [],
				"custom_perms": [],
				"links": [],
			}
			custom_file.write_text(json.dumps(custom_payload), encoding="utf-8")
		elif custom_file.exists():
			custom_file.unlink()

	def app_path(self, app_name: str, *parts: str) -> str:
		"""Return a path inside `custom01` or an isolated empty app folder."""
		if app_name == TRIAL_APP:
			return str(self.app_root.joinpath(*parts))
		other_root = self.root / "apps" / app_name / app_name
		other_root.mkdir(parents=True, exist_ok=True)
		return str(other_root.joinpath(*parts))


class TrialTenantSite:
	"""One isolated tenant site with its own schema, custom fields, property setters and records."""

	def __init__(self, name: str, bench: TrialBench) -> None:
		self.name = name
		self.bench = bench
		self.installed_version = bench.version
		self.roles_by_user = {
			ADMIN_USER: ["System Manager"],
			TENANT_ADMIN_USER: [tenant_admin.ROLE],
			CLERK_USER: [CLERK_ROLE],
		}
		doctype_doc = json.loads(
			(bench.app_root / "doctype" / "custom01_order" / "custom01_order.json").read_text(encoding="utf-8")
		)
		self.doctypes: dict[str, dict] = {DOCTYPE: doctype_doc}
		self.custom_fields: dict[str, dict] = {}
		self.property_setters: dict[str, dict] = {}
		self.column_types: dict[tuple[str, str], str] = {
			(DOCTYPE, row["fieldname"]): row["fieldtype"] for row in doctype_doc["fields"]
		}
		self.records: dict[str, dict[str, object]] = {}

	def snapshot_state(self) -> dict:
		"""Capture a deep copy of the site's entire state for rollback or comparison."""
		return copy.deepcopy(
			{
				key: getattr(self, key)
				for key in ("installed_version", "doctypes", "custom_fields", "property_setters", "column_types", "records")
			}
		)

	def restore_state(self, saved_state: dict) -> None:
		"""Restore a previously captured state snapshot."""
		for key, state_slice in copy.deepcopy(saved_state).items():
			setattr(self, key, state_slice)

	def ensure_column(self, doctype: str, fieldname: str, fieldtype: str) -> None:
		"""Simulate Frappe's `updatedb` column creation and SQL type coercion on records."""
		previous_type = self.column_types.get((doctype, fieldname))
		self.column_types[(doctype, fieldname)] = fieldtype
		if previous_type and previous_type != fieldtype and fieldtype in ("Int", "Check"):
			for record in self.records.values():
				if fieldname in record and not str(record[fieldname]).isdigit():
					record[fieldname] = 0

	def save_order(self, record_name: str, **field_values: object) -> dict[str, object]:
		"""Insert or update a business record using the site's current merged fields."""
		meta = self.get_meta(DOCTYPE)
		for fieldname in field_values:
			if not meta.has_field(fieldname):
				frappe.throw(f"Unknown field {fieldname} on {DOCTYPE}", frappe.ValidationError)
		stored = {**self.records.get(record_name, {"name": record_name}), **field_values}
		self.records[record_name] = stored
		return dict(stored)

	def get_meta(self, doctype: str, cached: bool = True) -> _TrialMeta:
		"""Build merged metadata for `doctype` on this tenant site."""
		if doctype not in self.doctypes:
			raise frappe.DoesNotExistError(doctype)
		return _TrialMeta(self, doctype)

	def require_doc_permission(self, doctype: str, permtype: str) -> None:
		"""Enforce Frappe role grants on `Custom Field` and `Property Setter`."""
		user = frappe.session.user
		roles = set(self.roles_by_user.get(user, ()))
		if user == ADMIN_USER or "System Manager" in roles:
			return
		if doctype == "Custom Field" and tenant_admin.ROLE in roles and permtype in tenant_admin.GRANTS["Custom Field"]:
			return
		frappe.throw("No permission", frappe.PermissionError)

	def delete_matching_property_setter(self, doc: _StoredDoc) -> None:
		"""Mirror `PropertySetter.validate`, which deletes prior setters for the same target."""
		for name in [
			key
			for key, row in self.property_setters.items()
			if row["doc_type"] == doc.doc_type
			and row.get("field_name") == doc.field_name
			and row["property"] == doc.property
			and row.get("doctype_or_field") == doc.doctype_or_field
		]:
			self.property_setters.pop(name, None)

	def validate_unique_fieldnames(self, doctype: str) -> None:
		"""Mirror Frappe's `validate_fields_for_doctype` duplicate fieldname check."""
		seen: set[str] = set()
		for entry in self.get_meta(doctype, cached=False).fields:
			if entry.fieldname in seen:
				frappe.throw(f"Duplicate fieldname {entry.fieldname} in {doctype}", frappe.ValidationError)
			seen.add(entry.fieldname)

	def enter(self, user: str = ADMIN_USER) -> ExitStack:
		"""Patch Frappe's site boundary to point at this isolated tenant site."""
		stack = ExitStack()
		local = frappe._dict(
			site=self.name,
			site_path=str(self.bench.root / "sites" / self.name),
			lang="en",
			flags=frappe._dict(mute_messages=True),
			message_log=[],
			request_cache=defaultdict(dict),
			app_modules={TRIAL_APP: ["custom01"], "platform_core": ["platform_core"], "frappe": []},
		)
		database = frappe._dict(
			after_commit=frappe.utils.CallbackManager(),
			exists=self._db_exists,
			get_value=self._db_get_value,
			count=self._db_count,
			commit=lambda: frappe.db.after_commit.run(),
			rollback=lambda: frappe.db.after_commit.reset(),
			updatedb=self._updatedb,
		)
		stack.enter_context(patch.object(frappe, "local", local, create=True))
		stack.enter_context(patch.object(frappe, "flags", local.flags, create=True))
		stack.enter_context(patch.object(frappe, "session", frappe._dict(user=user), create=True))
		stack.enter_context(patch.object(frappe, "conf", frappe._dict(), create=True))
		stack.enter_context(patch.object(frappe, "db", database, create=True))
		stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
		stack.enter_context(patch.object(frappe, "get_meta", self.get_meta))
		stack.enter_context(patch.object(frappe, "get_all", self._get_all))
		stack.enter_context(patch.object(frappe, "get_doc", self._get_doc))
		stack.enter_context(patch.object(frappe, "delete_doc", self._delete_doc))
		stack.enter_context(patch.object(frappe, "clear_cache", lambda *args, **kwargs: None))
		stack.enter_context(
			patch.object(
				frappe,
				"get_roles",
				lambda target_user=None: list(self.roles_by_user.get(target_user or frappe.session.user, [])),
			)
		)
		stack.enter_context(
			patch.object(frappe, "get_installed_apps", lambda *args, **kwargs: ["frappe", "platform_core", TRIAL_APP])
		)
		stack.enter_context(patch.object(frappe, "get_app_path", self.bench.app_path))
		stack.enter_context(patch.object(frappe, "get_hooks", self._get_hooks))
		stack.enter_context(
			patch.object(
				tenant_admin,
				"get_module_app",
				lambda module_name: TRIAL_APP if module_name == TRIAL_MODULE else "frappe",
			)
		)
		return stack

	def run_migration(self) -> None:
		"""Run Frappe's real `SiteMigration.run` lifecycle against this isolated tenant site."""
		with self.enter(ADMIN_USER) as stack:
			stack.enter_context(patch.object(migrate, "DBQueryProgressMonitor", MagicMock()))
			stack.enter_context(patch("frappe.utils.synchronization.filelock", MagicMock()))
			stack.enter_context(patch.object(frappe, "destroy", lambda: None))
			stack.enter_context(
				patch.object(migrate.SiteMigration, "setUp", lambda migration: setattr(frappe.flags, "in_migrate", True))
			)
			stack.enter_context(
				patch.object(migrate.SiteMigration, "tearDown", lambda migration: setattr(frappe.flags, "in_migrate", False))
			)
			stack.enter_context(patch.object(migrate.SiteMigration, "required_services_running", lambda migration: True))
			stack.enter_context(patch("frappe.installer.sync_module_defs", return_value=[]))
			stack.enter_context(
				patch.object(migrate.SiteMigration, "run_schema_updates", lambda migration: self._sync_schema_from_bench())
			)
			stack.enter_context(
				patch.object(migrate.SiteMigration, "post_schema_updates", lambda migration: self._post_schema_from_bench())
			)
			migrate.SiteMigration().run(site=None)

	def _sync_schema_from_bench(self) -> None:
		doctype_file = self.bench.app_root / "doctype" / "custom01_order" / "custom01_order.json"
		self.doctypes[DOCTYPE] = json.loads(doctype_file.read_text(encoding="utf-8"))
		self._updatedb(DOCTYPE)

	def _post_schema_from_bench(self) -> None:
		custom_folder = self.bench.app_root / "custom"
		custom_file = custom_folder / "custom01_order.json"
		if custom_file.is_file():
			payload = json.loads(custom_file.read_text(encoding="utf-8"))
			if payload.get("sync_on_migrate"):
				with patch(
					"frappe.core.doctype.doctype.doctype.validate_fields_for_doctype",
					self.validate_unique_fieldnames,
				):
					sync_customizations_for_doctype(payload, str(custom_folder), custom_file.name)
		self.installed_version = self.bench.version
		for app_name in frappe.get_installed_apps():
			for hook_path in frappe.get_hooks("after_migrate", app_name=app_name):
				frappe.get_attr(hook_path)()
		frappe.db.commit()  # `SiteMigration.post_schema_updates` is `@atomic`.

	def _updatedb(self, doctype: str, meta=None) -> None:
		for field_entry in (meta or self.get_meta(doctype, cached=False)).fields:
			self.ensure_column(doctype, field_entry.fieldname, field_entry.fieldtype)

	def _get_hooks(self, hook: str | None = None, default=None, app_name: str | None = None):
		if hook in ("before_migrate", "after_migrate"):
			if app_name == "platform_core":
				return [entry for entry in getattr(hooks, hook) if "tenant_customizations" in entry]
			return []
		if hook in ("app_module_fields", "override_doctype_class"):
			return {}
		return default if default is not None else []

	def _db_exists(self, doctype: str, filters=None, cache: bool = False):
		if doctype == "DocType":
			name = filters if isinstance(filters, str) else (filters or {}).get("name")
			return name if name in self.doctypes else None
		if doctype == "DocField" and isinstance(filters, dict):
			parent, fieldname = filters.get("parent"), filters.get("fieldname")
			if parent in self.doctypes and any(row["fieldname"] == fieldname for row in self.doctypes[parent]["fields"]):
				return f"{parent}-{fieldname}"
			return None
		return self._db_get_value(doctype, filters, "name")

	def _db_get_value(self, doctype: str, filters=None, fieldname="name", as_dict: bool = False):
		if doctype == "DocField" and isinstance(filters, dict):
			parent, target_name = filters.get("parent"), filters.get("fieldname")
			matched = next(
				(row for row in self.doctypes.get(parent, {}).get("fields", ()) if row["fieldname"] == target_name),
				None,
			)
		else:
			store = self._store_for(doctype)
			matched = (
				store.get(filters)
				if isinstance(filters, str)
				else next((row for row in store.values() if self._matches(row, filters or {})), None)
			)
		if matched is None:
			return None
		if isinstance(fieldname, list | tuple):
			return (
				frappe._dict({key: matched.get(key) for key in fieldname})
				if as_dict
				else tuple(matched.get(key) for key in fieldname)
			)
		return frappe._dict({fieldname: matched.get(fieldname)}) if as_dict else matched.get(fieldname)

	def _db_count(self, doctype: str, filters: dict | None = None) -> int:
		return len([row for row in self._store_for(doctype).values() if self._matches(row, filters or {})])

	def _get_all(self, doctype: str, filters: dict | None = None, fields=None, pluck: str | None = None, **kwargs):
		rows = [row for row in self._store_for(doctype).values() if self._matches(row, filters or {})]
		if pluck:
			return [row.get(pluck) for row in rows]
		if fields and fields != "*":
			return [frappe._dict({key: row.get(key) for key in fields}) for row in rows]
		return [frappe._dict(copy.deepcopy(row)) for row in rows]

	def _get_doc(self, arg1, arg2: str | None = None) -> _StoredDoc:
		if isinstance(arg1, dict):
			return _StoredDoc(self, copy.deepcopy(arg1), is_new_record=True)
		store = self._store_for(arg1)
		if arg2 not in store:
			raise frappe.DoesNotExistError(f"{arg1}: {arg2}")
		return _StoredDoc(self, copy.deepcopy(store[arg2]), is_new_record=False)

	def _delete_doc(self, doctype: str, name: str, ignore_permissions: bool = False, force: bool = False) -> None:
		if not ignore_permissions:
			self.require_doc_permission(doctype, "delete")
		store = self._store_for(doctype)
		row = store.get(name)
		if row is None:
			return
		doc = _StoredDoc(self, copy.deepcopy(row), is_new_record=False)
		if doctype == "Custom Field":
			tenant_admin.guard_custom_field(doc, "on_trash")
			for setter_name in [
				key
				for key, setter_row in self.property_setters.items()
				if setter_row["doc_type"] == doc.dt and setter_row.get("field_name") == doc.fieldname
			]:
				self.property_setters.pop(setter_name, None)
			store.pop(name, None)
		elif doctype == "Property Setter":
			customization.guard_property_setter(doc, "on_trash")
			store.pop(name, None)

	def _store_for(self, doctype: str) -> dict[str, dict]:
		if doctype == "DocType":
			return self.doctypes
		if doctype == "Custom Field":
			return self.custom_fields
		if doctype == "Property Setter":
			return self.property_setters
		raise KeyError(doctype)

	@staticmethod
	def _matches(row: dict, filters: dict) -> bool:
		for key, expected in filters.items():
			actual = row.get(key)
			if isinstance(expected, tuple | list) and len(expected) == 2:
				operator, operand = expected
				if operator == "like" and isinstance(operand, str) and operand.endswith("%"):
					if not str(actual or "").startswith(operand[:-1]):
						return False
				elif operator == "in" and actual not in operand:
					return False
				elif operator == "!=" and actual == operand:
					return False
			elif actual != expected:
				return False
		return True


class TrialClusterSiteProvider:
	"""`SiteProvider` adapter driving two isolated `TrialTenantSite` instances for `StagedSiteUpgrade`."""

	def __init__(self, sites: dict[str, TrialTenantSite]) -> None:
		self.sites = sites
		self._backups: dict[str, dict] = {}

	def version(self, site: str) -> str:
		"""Return the currently installed `custom01` version on `site`."""
		return self.sites[site].installed_version

	def is_compatible(self, site: str, target_version: str) -> bool:
		"""Check tenant customization compatibility on `site` before any site in the group upgrades."""
		with self.sites[site].enter(ADMIN_USER):
			return access_api.check_customization_upgrade()["compatible"]

	def upgrade(self, site: str, target_version: str) -> None:
		"""Back up `site` and run `SiteMigration` to `target_version`."""
		self._backups[site] = self.sites[site].snapshot_state()
		self.sites[site].run_migration()

	def is_healthy(self, site: str) -> bool:
		"""Verify that merged metadata on `site` has no duplicate field names after migration."""
		with self.sites[site].enter(ADMIN_USER):
			self.sites[site].validate_unique_fieldnames(DOCTYPE)
		return True

	def restore(self, site: str, previous_version: str) -> None:
		"""Restore `site` from its pre-upgrade snapshot when a rollout group fails."""
		if site in self._backups:
			self.sites[site].restore_state(self._backups[site])
		self.sites[site].installed_version = previous_version


class TestCustomizationUpgradeDomainPort(unittest.TestCase):
	"""Unit tests of the upgrade compatibility rules through `FakeCustomizationUpgradePort`."""

	def setUp(self) -> None:
		patcher = patch("frappe.translate.get_all_translations", return_value={})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_environment_frappe_version_compatibility_range_and_mit_license(self) -> None:
		"""Verify installed Frappe version, `platform_core` range, MIT license and trial app isolation."""
		pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
		manifest = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
		declared_range = manifest["tool"]["bench"]["frappe-dependencies"]["frappe"]
		self.assertTrue(SpecifierSet(declared_range).contains(Version(frappe.__version__), prereleases=True))
		license_text = (Path(frappe.__file__).resolve().parents[1] / "LICENSE").read_text(encoding="utf-8")
		self.assertIn("MIT License", license_text)
		production_dockerfile = (
			Path(__file__).resolve().parents[4] / "deploy" / "images" / "tenant.Dockerfile"
		).read_text(encoding="utf-8")
		self.assertNotIn(TRIAL_APP, production_dockerfile)

	def test_fieldtype_compatibility_accepts_widening_and_rejects_lossy_changes(self) -> None:
		"""Compatible transitions preserve values; shrinking or incompatible types are rejected."""
		for current_field, incoming_field in (
			({"fieldtype": "Data"}, {"fieldtype": "Data"}),
			({"fieldtype": "Data", "length": 140}, {"fieldtype": "Data", "length": 240}),
			({"fieldtype": "Data"}, {"fieldtype": "Small Text"}),
			({"fieldtype": "Data"}, {"fieldtype": "Text"}),
			({"fieldtype": "Small Text"}, {"fieldtype": "Long Text"}),
			({"fieldtype": "Float"}, {"fieldtype": "Currency"}),
			({"fieldtype": "Link", "options": "Customer"}, {"fieldtype": "Link", "options": "Customer"}),
			({"fieldtype": "Select", "options": "Draft\nSent"}, {"fieldtype": "Select", "options": "Draft\nSent\nPaid"}),
		):
			with self.subTest(current=current_field, incoming=incoming_field):
				self.assertTrue(tenant_customizations.is_compatible_fieldtype_change(current_field, incoming_field))

		for current_field, incoming_field in (
			({"fieldtype": "Data"}, {"fieldtype": "Int"}),
			({"fieldtype": "Data"}, {"fieldtype": "Date"}),
			({"fieldtype": "Data"}, {"fieldtype": "Check"}),
			({"fieldtype": "Text"}, {"fieldtype": "Data"}),
			({"fieldtype": "Float"}, {"fieldtype": "Int"}),
			({"fieldtype": "Data", "length": 200}, {"fieldtype": "Data", "length": 140}),
			({"fieldtype": "Link", "options": "Customer"}, {"fieldtype": "Link", "options": "Supplier"}),
			({"fieldtype": "Select", "options": "Draft\nSent"}, {"fieldtype": "Select", "options": "Draft"}),
		):
			with self.subTest(current=current_field, incoming=incoming_field):
				self.assertFalse(tenant_customizations.is_compatible_fieldtype_change(current_field, incoming_field))

	def test_domain_guard_uses_fake_port_for_conflict_and_compatible_promotion(self) -> None:
		"""`CustomizationUpgradeGuard` refuses a fake port conflict and reconciles compatible adoption."""
		conflicting_port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[{"dt": DOCTYPE, "fieldname": CUSTOM_FIELD_NAME, "fieldtype": "Data", "label": "Gate Note"}],
			incoming=[
				{
					"app": TRIAL_APP,
					"source": "doctype",
					"dt": DOCTYPE,
					"fieldname": CUSTOM_FIELD_NAME,
					"fieldtype": "Int",
					"label": "Delivery Number",
				}
			],
		)
		conflicting_guard = tenant_customizations.CustomizationUpgradeGuard(conflicting_port)
		with self.assertRaises(tenant_customizations.CustomizationUpgradeConflictError) as conflict_ctx:
			conflicting_guard.before_migrate()
		self.assertEqual(conflict_ctx.exception.conflicts[0]["reason"], "fieldtype_conflict")
		self.assertEqual(conflicting_port.snapshots, {})

		compatible_port = FakeCustomizationUpgradePort(
			SITE_A,
			fields=[{"dt": DOCTYPE, "fieldname": CUSTOM_FIELD_NAME, "fieldtype": "Data", "label": "Gate Note"}],
			incoming=[
				{
					"app": TRIAL_APP,
					"source": "doctype",
					"dt": DOCTYPE,
					"fieldname": CUSTOM_FIELD_NAME,
					"fieldtype": "Text",
					"label": "Delivery Note",
				}
			],
			adopted_standard_fields={(DOCTYPE, CUSTOM_FIELD_NAME)},
		)
		compatible_guard = tenant_customizations.CustomizationUpgradeGuard(compatible_port)
		self.assertTrue(compatible_guard.before_migrate()["compatible"])
		reconciled = compatible_guard.after_migrate()
		self.assertEqual(reconciled["promoted_fields"], 1)
		self.assertEqual(compatible_port.deleted_duplicates, [(DOCTYPE, CUSTOM_FIELD_NAME)])
		self.assertIn(
			{"doctype": DOCTYPE, "fieldname": CUSTOM_FIELD_NAME, "property": "label", "value": "Gate Note"},
			compatible_port.stored_properties,
		)


class TestTenantCustomizationAppUpgrade(unittest.TestCase):
	"""End-to-end product entry-point tests across two isolated tenants and two roles."""

	def setUp(self) -> None:
		self.bench = TrialBench(self)
		self.site_a = TrialTenantSite(SITE_A, self.bench)
		self.site_b = TrialTenantSite(SITE_B, self.bench)
		self.provider = TrialClusterSiteProvider({SITE_A: self.site_a, SITE_B: self.site_b})

	def _customize_site_a_only(self) -> None:
		with self.site_a.enter(CLERK_USER):
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(
					{
						"doctype": "Custom Field",
						"dt": DOCTYPE,
						"fieldname": CUSTOM_FIELD_NAME,
						"label": "Clerk Note",
						"fieldtype": "Data",
					}
				).insert()
			with self.assertRaises(frappe.PermissionError):
				access_api.set_field_property(DOCTYPE, "reference", "label", "Clerk Reference")

		with self.site_a.enter(TENANT_ADMIN_USER):
			frappe.get_doc(
				{
					"doctype": "Custom Field",
					"dt": DOCTYPE,
					"fieldname": CUSTOM_FIELD_NAME,
					"label": "Gate Delivery Note",
					"fieldtype": "Data",
					"description": "Instructions for delivery at the company gate.",
				}
			).insert()
			access_api.set_field_property(DOCTYPE, "reference", "label", "Customer Order Number")
			self.site_a.save_order(
				"ORD-A-001",
				title="First Tenant Order",
				reference="PO-100",
				custom_delivery_note="Gate 3 before noon",
			)

		with self.site_b.enter(TENANT_ADMIN_USER):
			self.site_b.save_order("ORD-B-001", title="Second Tenant Order", reference="PO-200")

	def test_cc_p719_a_compatible_app_upgrade_preserves_one_tenant_field_label_and_records(self) -> None:
		"""Acceptance A: compatible upgrades keep Tenant A's Custom Field, label and data, and keep Tenant B clean."""
		self.assertIn(BEFORE_MIGRATE_HOOK, hooks.before_migrate)
		self.assertIn(AFTER_MIGRATE_HOOK, hooks.after_migrate)
		self._customize_site_a_only()

		self.bench.write_release(
			"1.1.0",
			fields=[
				_docfield("title", "Data", label="Title", reqd=1),
				_docfield("reference", "Data", label="External Reference"),
				_docfield("priority", "Select", label="Priority", options="Normal\nHigh"),
			],
			synced_property_setters=[
				{
					"doctype_or_field": "DocField",
					"doc_type": DOCTYPE,
					"field_name": "reference",
					"property": "label",
					"property_type": "Data",
					"value": "Default Synced Reference",
					"is_system_generated": 0,
				}
			],
		)
		rollout = StagedSiteUpgrade(self.provider, "custom01-110", "1.1.0", [SITE_A, SITE_B], group_size=2)
		outcome = rollout.run_next_group()
		self.assertEqual(outcome["status"], GROUP_DONE)
		self.assertEqual(outcome["upgraded"], [SITE_A, SITE_B])

		with self.site_a.enter(TENANT_ADMIN_USER):
			meta_a = frappe.get_meta(DOCTYPE)
			self.assertTrue(meta_a.has_field("priority"))
			self.assertTrue(meta_a.has_field(CUSTOM_FIELD_NAME))
			self.assertEqual(meta_a.get_field(CUSTOM_FIELD_NAME).label, "Gate Delivery Note")
			self.assertEqual(meta_a.get_field("reference").label, "Customer Order Number")
			exported_a = access_api.export_tenant_customizations(DOCTYPE)
			self.assertEqual([row["fieldname"] for row in exported_a["fields"]], [CUSTOM_FIELD_NAME])
			self.assertIn(
				{"doctype": DOCTYPE, "fieldname": "reference", "property": "label", "value": "Customer Order Number"},
				exported_a["properties"],
			)
			self.assertEqual(
				self.site_a.records["ORD-A-001"],
				{
					"name": "ORD-A-001",
					"title": "First Tenant Order",
					"reference": "PO-100",
					"custom_delivery_note": "Gate 3 before noon",
				},
			)

		with self.site_b.enter(TENANT_ADMIN_USER):
			meta_b = frappe.get_meta(DOCTYPE)
			self.assertTrue(meta_b.has_field("priority"))
			self.assertFalse(meta_b.has_field(CUSTOM_FIELD_NAME))
			self.assertEqual(meta_b.get_field("reference").label, "Default Synced Reference")
			self.assertEqual(access_api.export_tenant_customizations(DOCTYPE)["fields"], [])
			self.assertEqual(self.site_b.records["ORD-B-001"], {"name": "ORD-B-001", "title": "Second Tenant Order", "reference": "PO-200"})

		self.bench.write_release(
			"1.1.5",
			fields=[_docfield("title", "Data", label="Title", reqd=1), _docfield("reference", "Data", label="External Reference"), _docfield("priority", "Select", label="Priority", options="Normal\nHigh")],
			synced_custom_fields=[{"dt": DOCTYPE, "fieldname": CUSTOM_FIELD_NAME, "fieldtype": "Small Text", "label": "Synced Delivery Note"}],
		)
		self.assertEqual(StagedSiteUpgrade(self.provider, "custom01-115", "1.1.5", [SITE_A]).run_next_group()["status"], GROUP_DONE)
		with self.site_a.enter(TENANT_ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(CUSTOM_FIELD_NAME).fieldtype, "Small Text")
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(CUSTOM_FIELD_NAME).label, "Gate Delivery Note")

		self.bench.write_release(
			"1.2.0",
			fields=[
				_docfield("title", "Data", label="Title", reqd=1),
				_docfield("reference", "Data", label="External Reference"),
				_docfield("priority", "Select", label="Priority", options="Normal\nHigh"),
				_docfield(CUSTOM_FIELD_NAME, "Text", label="Standard Delivery Note"),
			],
		)
		second_outcome = StagedSiteUpgrade(
			self.provider, "custom01-120", "1.2.0", [SITE_A, SITE_B], group_size=2
		).run_next_group()
		self.assertEqual(second_outcome["status"], GROUP_DONE)

		with self.site_a.enter(TENANT_ADMIN_USER):
			self.site_a.validate_unique_fieldnames(DOCTYPE)
			meta_a_promoted = frappe.get_meta(DOCTYPE)
			self.assertEqual(meta_a_promoted.get_field(CUSTOM_FIELD_NAME).fieldtype, "Text")
			self.assertEqual(meta_a_promoted.get_field(CUSTOM_FIELD_NAME).label, "Gate Delivery Note")
			self.assertEqual(self.site_a.records["ORD-A-001"]["custom_delivery_note"], "Gate 3 before noon")

		with self.site_b.enter(TENANT_ADMIN_USER):
			self.assertEqual(frappe.get_meta(DOCTYPE).get_field(CUSTOM_FIELD_NAME).label, "Standard Delivery Note")

	def test_cc_p719_b_fieldtype_conflict_prevents_silent_data_loss_and_leaves_other_tenant_unchanged(self) -> None:
		"""Acceptance B: conflicting field types stop before data loss and leave the second tenant unchanged."""
		self._customize_site_a_only()
		site_a_before = self.site_a.snapshot_state()
		site_b_before = self.site_b.snapshot_state()

		self.bench.write_release(
			"2.0.0",
			fields=[_docfield("title", "Data", label="Title", reqd=1), _docfield("reference", "Data", label="Reference"), _docfield(CUSTOM_FIELD_NAME, "Int", label="Delivery Slot Number")],
		)
		with self.site_a.enter(ADMIN_USER):
			report = tenant_customizations.upgrade_report()
			field_entry = next(row for row in report["fields"] if row["fieldname"] == CUSTOM_FIELD_NAME)
			self.assertIn("fieldtype_conflict", field_entry["problems"])

		with self.assertRaises(tenant_customizations.CustomizationUpgradeConflictError):
			self.site_a.run_migration()
		self.assertEqual(self.site_a.snapshot_state(), site_a_before)
		self.assertEqual(self.site_a.records["ORD-A-001"]["custom_delivery_note"], "Gate 3 before noon")

		outcome = StagedSiteUpgrade(self.provider, "custom01-200", "2.0.0", [SITE_B, SITE_A], group_size=2).run_next_group()
		self.assertEqual((outcome["status"], outcome["reason"], outcome["failed_sites"], outcome["upgraded"]), (GROUP_FAILED, REASON_INCOMPATIBLE, [SITE_A], []))
		self.assertEqual(self.site_a.snapshot_state(), site_a_before)
		self.assertEqual(self.site_b.snapshot_state(), site_b_before)

		self.bench.write_release("2.1.0", fields=[_docfield("title", "Data", label="Title", reqd=1), _docfield("reference", "Int", label="Numeric Reference")])
		second_outcome = StagedSiteUpgrade(self.provider, "custom01-210", "2.1.0", [SITE_A, SITE_B], group_size=2).run_next_group()
		self.assertEqual((second_outcome["status"], second_outcome["failed_sites"]), (GROUP_FAILED, [SITE_A]))
		self.assertEqual(self.site_a.snapshot_state(), site_a_before)
		self.assertEqual(self.site_b.snapshot_state(), site_b_before)


if __name__ == "__main__":
	unittest.main()
