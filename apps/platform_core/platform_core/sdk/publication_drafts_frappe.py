# SPDX-License-Identifier: MIT
"""CC-P758 (Utopia HYB-GEN05): Frappe adapter storing model publication drafts in ready page sources.

Listing and single drafts become unpublished `Web Page` records (Page Builder). The portal draft becomes a
disabled `Portal Menu Item` row in `Portal Settings`. Site config `public_page_fields` lists public fields.
"""

from __future__ import annotations

from platform_core.sdk import frappe_repository as profile_check
from platform_core.sdk.model_event_tools import ModelContractPort, TenantScopeError
from platform_core.sdk.publication_drafts import approve_publication, derive_publication_drafts

PORTAL_SETTINGS = "Portal Settings"
WEB_PAGE = "Web Page"


def _port(runtime, port: ModelContractPort | None) -> ModelContractPort:
	if port is not None:
		return port
	from platform_core.sdk.model_event_tools_frappe import FrappeModelContractPort

	return FrappeModelContractPort(runtime)


def create_site_publication_drafts(
	doctype: str,
	module_key: str,
	portal_role: str,
	*,
	tenant_id: str | None = None,
	frappe_module=None,
	port: ModelContractPort | None = None,
) -> dict[str, dict[str, object]]:
	"""Create unpublished portal, listing and single drafts for one model on the active site."""
	runtime = profile_check._frappe(frappe_module)
	site = str(runtime.local.site)
	if tenant_id not in (None, site):
		raise TenantScopeError("Tenant does not match the active Frappe site.")
	source = _port(runtime, port).read_model(site, doctype, module_key)
	configured = (runtime.conf.get("public_page_fields") or {}).get(doctype) or ()
	drafts = derive_publication_drafts(source, tuple(configured), portal_role)
	if portal_role not in runtime.get_roles():
		raise PermissionError("Portal role must be one of your roles.")
	created: dict[str, dict[str, object]] = {}
	settings = runtime.get_single(PORTAL_SETTINGS)
	row = settings.append("custom_menu", drafts["portal"]["values"])
	settings.save()
	created["portal"] = {
		"doctype": "Portal Menu Item",
		"name": row.name,
		"fields": drafts["portal"]["fields"],
	}
	for kind in ("listing", "single"):
		page = runtime.get_doc(dict(drafts[kind]["values"])).insert()
		created[kind] = {"doctype": WEB_PAGE, "name": page.name, "fields": drafts[kind]["fields"]}
	return created


def publish_site_draft(
	kind: str, name: str, *, approved_by_human: bool, frappe_module=None
) -> dict[str, object]:
	"""Publish one stored draft only after a permitted human approves it."""
	runtime = profile_check._frappe(frappe_module)
	if kind == "portal":
		target = runtime.get_single(PORTAL_SETTINGS)
		doc = next((r for r in target.custom_menu if r.name == name), None)
		if doc is None:
			raise LookupError("Portal draft not found.")
		can_publish = runtime.has_permission(PORTAL_SETTINGS, "write")
	else:
		target = doc = runtime.get_doc(WEB_PAGE, name)
		can_publish = runtime.has_permission(WEB_PAGE, "write", doc=doc)
	switch = approve_publication(kind, approved_by_human=approved_by_human, can_publish=can_publish)
	for fieldname, flag in switch.items():
		setattr(doc, fieldname, flag)
	target.save()
	return {"kind": kind, "name": name, **switch}
