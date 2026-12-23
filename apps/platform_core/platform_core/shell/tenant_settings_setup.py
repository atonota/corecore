# SPDX-License-Identifier: MIT
"""Seed initial single rows and Tenant Admin permissions for PLT Tenant Settings and PLT Tenant Branding.

REST PUT optimistic concurrency checks require a `modified` timestamp.
Seeding missing single rows ensures a freshly installed site returns a `modified`
value on the very first GET without overwriting existing tenant values.

Permissions are granted here (after `panel_roles.ensure`) rather than in the DocType
JSON so DocType sync never auto-creates the `Tenant Admin` role with `desk_access=1`
on a fresh site install. Inserting `Custom DocPerm` directly avoids `setup_custom_perms`
adding a default `System Manager` row, keeping both DocTypes restricted strictly to the
`Tenant Admin` role.
"""

import frappe
from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
from frappe.core.doctype.doctype.doctype import validate_permissions_for_doctype

from platform_core.shell.doctype.plt_tenant_settings.plt_tenant_settings import (
	DEFAULT_SESSION_EXPIRY,
	SYNCED_FIELDS,
	parse_session_expiry_minutes,
	read_only_email_values,
)

TENANT_ADMIN_ROLE = "Tenant Admin"
TENANT_SETTING_DOCTYPES = ("PLT Tenant Settings", "PLT Tenant Branding")

DEFAULT_SETTINGS = {
	"language": "tr",
	"time_zone": "Europe/Istanbul",
	"date_format": "dd.mm.yyyy",
	"time_format": "HH:mm",
	"number_format": "#.###,##",
	"session_expiry": DEFAULT_SESSION_EXPIRY,
}
# G-63: an empty value means the product default. The seeded record carries no logo and no color,
# so the shell bootstrap keeps returning null until the tenant saves a brand.
DEFAULT_BRANDING = {
	"logo": "",
	"primary_color": "",
	"accent_color": "",
}


def _clamped_session_expiry(saved_expiry: object) -> str:
	if isinstance(saved_expiry, str) and parse_session_expiry_minutes(saved_expiry) is not None:
		return saved_expiry
	return DEFAULT_SESSION_EXPIRY


def _ensure_tenant_admin_permissions() -> None:
	"""Grant read and write on both single DocTypes to Tenant Admin only."""
	if not frappe.db.exists("Role", TENANT_ADMIN_ROLE):
		return
	changed = False
	for doctype in TENANT_SETTING_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		row = {"parent": doctype, "role": TENANT_ADMIN_ROLE, "permlevel": 0, "if_owner": 0}
		if not frappe.db.exists("Custom DocPerm", row):
			frappe.get_doc(
				{
					"doctype": "Custom DocPerm",
					"parent": doctype,
					"parenttype": "DocType",
					"parentfield": "permissions",
					"role": TENANT_ADMIN_ROLE,
					"permlevel": 0,
					"if_owner": 0,
					"read": 1,
					"write": 1,
				}
			).insert()
			validate_permissions_for_doctype(doctype)
			changed = True
		else:
			name = frappe.db.get_value("Custom DocPerm", row)
			missing = {
				ptype: 1
				for ptype in ("read", "write")
				if not frappe.db.get_value("Custom DocPerm", name, ptype)
			}
			if missing:
				update_custom_docperm(name, missing)
				changed = True
	if changed:
		frappe.clear_cache()


def ensure() -> None:
	"""Seed missing single records, clamp O-25 expiry and ensure Tenant Admin permissions."""
	_ensure_tenant_admin_permissions()
	if frappe.db.exists("DocType", "PLT Tenant Settings"):
		existing = frappe.db.get_singles_dict("PLT Tenant Settings")
		system_values = frappe.db.get_singles_dict("System Settings")
		if not existing:
			email_domain, email_account = read_only_email_values()
			values = {field: system_values.get(field) or DEFAULT_SETTINGS[field] for field in SYNCED_FIELDS}
			values["session_expiry"] = _clamped_session_expiry(values["session_expiry"])
			values["email_domain"] = email_domain
			values["email_account"] = email_account
			frappe.db.set_single_value("PLT Tenant Settings", values)
		else:
			updates = {}
			for field in SYNCED_FIELDS:
				if field == "session_expiry":
					clamped = _clamped_session_expiry(existing.get(field))
					if existing.get(field) != clamped:
						updates[field] = clamped
				elif not existing.get(field):
					updates[field] = system_values.get(field) or DEFAULT_SETTINGS[field]
			if updates:
				frappe.db.set_single_value("PLT Tenant Settings", updates)

	if frappe.db.exists("DocType", "PLT Tenant Branding") and not frappe.db.get_singles_dict(
		"PLT Tenant Branding"
	):
		frappe.db.set_single_value("PLT Tenant Branding", DEFAULT_BRANDING)
