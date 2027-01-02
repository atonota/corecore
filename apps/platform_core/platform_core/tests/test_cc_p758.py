# SPDX-License-Identifier: MIT
"""CC-P758 (Utopia HYB-GEN05): separate portal, listing and single drafts derived from one model."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core.sdk.frappe_repository import verify_ddd10_trial_profile
from platform_core.sdk.model_event_tools import (
	ModelContractSource,
	ModelFieldSpec,
	ModelSchemaPermissionError,
	TenantScopeError,
)
from platform_core.sdk.publication_drafts_frappe import create_site_publication_drafts, publish_site_draft

TENANT_A, TENANT_B = "gen05-a.localhost", "gen05-b.localhost"
DOCTYPE, MODULE_KEY = "GEN05 Course", "gen05.courses"
PERMITTED_ROLE, UNPERMITTED_ROLE = "GEN05 Editor", "GEN05 Viewer"
FIELDS = (
	ModelFieldSpec("title", "Data", reqd=True),
	ModelFieldSpec("summary", "Small Text"),
	ModelFieldSpec("internal_note", "Small Text"),
	ModelFieldSpec("contact_email", "Data", sensitive=True),
)


class FakeModelPort:
	"""Stands in for the shared field policy adapter of one tenant."""

	def __init__(self, site: str, roles: set[str]) -> None:
		self.site, self.roles = site, roles

	def read_model(self, tenant_id: str, doctype: str, module_key: str) -> ModelContractSource:
		if tenant_id != self.site:
			raise TenantScopeError("Tenant scope mismatch.")
		if PERMITTED_ROLE not in self.roles:
			raise ModelSchemaPermissionError(f"Missing read permission on {doctype}.")
		return ModelContractSource(tenant_id, doctype, "v7", None, FIELDS, (), ())


class FakeDoc(dict):
	def __init__(self, store: dict, values: dict) -> None:
		super().__init__(values)
		self._store = store

	def insert(self):
		self.setdefault("name", f"{self['doctype']}-{len(self._store) + 1}")
		self._store[self["name"]] = self
		return self

	def save(self):
		self._store[self["name"]] = self
		return self

	def append(self, table, row):
		return self._append(table, row)

	def __getattr__(self, key):
		if key not in self:
			raise AttributeError(key)
		return self[key]

	def __setattr__(self, key, new_entry):
		if key.startswith("_"):
			super().__setattr__(key, new_entry)
		else:
			self[key] = new_entry


class FakeFrappe:
	"""Minimal Frappe runtime for one tenant site."""

	def __init__(self, site: str, roles: set[str], public_fields=None) -> None:
		self.local = SimpleNamespace(site=site)
		self.conf = {"public_page_fields": {DOCTYPE: list(public_fields or ())}}
		self.roles, self.store = roles, {}
		self.session = SimpleNamespace(user=f"editor@{site}")

	__version__ = "16.68.0"

	def get_hooks(self, hook, app_name=None):
		return ["MIT"]

	def get_roles(self, user=None):
		return list(self.roles)

	def has_permission(self, doctype, ptype="read", doc=None):
		return PERMITTED_ROLE in self.roles

	def get_doc(self, values, name=None):
		if isinstance(values, str):
			return self.store[name]
		return FakeDoc(self.store, values)

	def get_single(self, doctype):
		settings = self.store.setdefault(
			doctype, FakeDoc({}, {"doctype": doctype, "name": doctype, "custom_menu": []})
		)

		def append(table, row):
			settings[table].append(FakeDoc(self.store, {"doctype": "Portal Menu Item", **row}).insert())
			return settings[table][-1]

		settings._append = append
		return settings


def _create(runtime: FakeFrappe, site: str | None = None) -> dict:
	port = FakeModelPort(runtime.local.site, runtime.roles)
	return create_site_publication_drafts(
		DOCTYPE, MODULE_KEY, PERMITTED_ROLE, tenant_id=site, frappe_module=runtime, port=port
	)


class TestGen05PublicationDrafts(unittest.TestCase):
	def test_cc_p758_a_permitted_tenant_gets_separate_unpublished_drafts(self):
		runtime_a = FakeFrappe(
			TENANT_A, {PERMITTED_ROLE}, public_fields=("title", "summary", "contact_email")
		)
		runtime_b = FakeFrappe(TENANT_B, {PERMITTED_ROLE})
		profile = verify_ddd10_trial_profile(runtime_a, ensure_compatible=True)
		self.assertEqual(
			(profile["license"], profile["frappe_range"], profile["sdk_range"]),
			("MIT", ">=16.0.0,<17.0.0", ">=1.0.0,<2.0.0"),
		)
		drafts = {kind: entry["name"] for kind, entry in _create(runtime_a).items()}
		self.assertEqual(set(drafts), {"portal", "listing", "single"})
		portal, listing, single = (runtime_a.store[drafts[k]] for k in ("portal", "listing", "single"))
		self.assertIs(runtime_a.store["Portal Settings"]["custom_menu"][0], portal)
		self.assertEqual(
			(portal["enabled"], portal["role"], portal["reference_doctype"]), (0, PERMITTED_ROLE, DOCTYPE)
		)
		for page in (listing, single):
			self.assertEqual(
				(page["doctype"], page["published"], page["content_type"]), ("Web Page", 0, "Page Builder")
			)
			self.assertEqual(page["page_blocks"][0]["web_template"], "Markdown")
		self.assertNotEqual(listing["route"], single["route"])
		shown = json.loads(single["page_blocks"][0]["web_template_values"])["content"]
		self.assertIn("summary", shown)
		self.assertNotIn("contact_email", shown)
		self.assertNotIn("Portal Settings", runtime_b.store)
		with self.assertRaises(TenantScopeError):
			_create(runtime_a, site=TENANT_B)
		with self.assertRaises(PermissionError):
			publish_site_draft("single", drafts["single"], approved_by_human=False, frappe_module=runtime_a)
		self.assertEqual(runtime_a.store[drafts["single"]]["published"], 0)
		publish_site_draft("single", drafts["single"], approved_by_human=True, frappe_module=runtime_a)
		self.assertEqual(runtime_a.store[drafts["single"]]["published"], 1)
		publish_site_draft("portal", drafts["portal"], approved_by_human=True, frappe_module=runtime_a)
		self.assertEqual((portal["enabled"], portal["role"]), (1, PERMITTED_ROLE))

	def test_cc_p758_b_fields_stay_private_and_portal_never_becomes_public(self):
		runtime = FakeFrappe(TENANT_A, {PERMITTED_ROLE})
		created = _create(runtime)
		drafts = {kind: entry["name"] for kind, entry in created.items()}
		self.assertEqual(created["portal"]["fields"], ["title", "summary", "internal_note"])
		self.assertEqual((created["listing"]["fields"], created["single"]["fields"]), ([], []))
		for kind in ("listing", "single"):
			content = json.loads(runtime.store[drafts[kind]]["page_blocks"][0]["web_template_values"])[
				"content"
			]
			for fieldname in ("title", "summary", "internal_note", "contact_email"):
				self.assertNotIn(fieldname, content)
		for unsafe_role in ("Guest", "All", ""):
			with self.assertRaises(PermissionError):
				create_site_publication_drafts(
					DOCTYPE,
					MODULE_KEY,
					unsafe_role,
					frappe_module=runtime,
					port=FakeModelPort(TENANT_A, runtime.roles),
				)
		viewer = FakeFrappe(TENANT_A, {UNPERMITTED_ROLE}, public_fields=("title",))
		with self.assertRaises(ModelSchemaPermissionError):
			_create(viewer)
		self.assertEqual(viewer.store, {})
		viewer.store = runtime.store
		with self.assertRaises(PermissionError):
			publish_site_draft("listing", drafts["listing"], approved_by_human=True, frappe_module=viewer)
		self.assertEqual(runtime.store[drafts["listing"]]["published"], 0)


if __name__ == "__main__":
	unittest.main()
