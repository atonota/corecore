# SPDX-License-Identifier: MIT
"""CC-P381: the basic financial profile keeps ERPNext stock, CRM and support screens closed.

The project owner decided on 27 December 2026 that the basic financial profile has no stock.
Item, Price List and Item Price stay open: they live in the Stock module and sales and purchase
documents use them. A new item does not keep stock and an invoice does not update stock.
Frappe CRM and Helpdesk do the CRM and support work, so the ERPNext screens for it close.

Closing uses settings and permissions only: field defaults (Property Setter), zeroed permission
rows (Custom DocPerm) and hidden workspaces. ERPNext source is not changed and no record is deleted.
A site leaves the profile only with a stock profile in the site config key `trl_erpnext_profile`,
for example `logistics` on a separate trial site (CC-P684). An unknown value keeps stock closed.
While the profile is active, a `validate` doc event refuses every stock movement, so a direct
endpoint, an AI write or a re-granted permission cannot move stock either (CC-P684).
The rule runs only when ERPNext is installed on the site.
"""

from typing import Any

import frappe

PROFILE_KEY = "trl_erpnext_profile"
BASIC_PROFILE = "basic_financial"
# Profiles that keep ERPNext stock open. Every other value means the basic financial profile.
STOCK_PROFILES = ("logistics",)
# Documents that write the stock ledger. Their `validate` doc event refuses them in the profile.
STOCK_MOVEMENT_DOCTYPES = (
    "Stock Entry", "Stock Reconciliation", "Stock Ledger Entry", "Delivery Note", "Purchase Receipt",
)
# Defaults written as settings. The doc events below also hold them for API writes.
FIELD_DEFAULTS = (
    ("Item", "is_stock_item", "0"),
    ("Sales Invoice", "update_stock", "0"),
    ("Purchase Invoice", "update_stock", "0"),
)
# Stock screens except Item, Price List and Item Price, then ERPNext CRM and support screens.
CLOSED_DOCTYPES = (
    "Warehouse", "Stock Entry", "Stock Ledger Entry", "Stock Reconciliation", "Delivery Note",
    "Purchase Receipt", "Material Request", "Pick List", "Packing Slip", "Bin", "Batch",
    "Serial No", "Serial and Batch Bundle", "Landed Cost Voucher", "Quality Inspection",
    "Delivery Trip", "Shipment", "Stock Settings",
    "Lead", "Opportunity", "Prospect", "Appointment", "CRM Settings",
    "Issue", "Issue Type", "Issue Priority", "Warranty Claim", "Maintenance Schedule",
    "Maintenance Visit", "Support Settings",
)
CLOSED_WORKSPACES = ("Stock", "CRM", "Support")
RIGHTS = (
    "select", "read", "write", "create", "delete", "submit", "cancel", "amend", "report",
    "export", "import", "share", "print", "email",
)


class FrappeProfileGateway:
    """Site settings written through Frappe's own customization and permission API."""

    def installed_apps(self) -> list[str]:
        return frappe.get_installed_apps()

    def profile(self) -> str | None:
        return frappe.conf.get(PROFILE_KEY)

    def doctype_exists(self, doctype: str) -> bool:
        return bool(frappe.db.exists("DocType", doctype))

    def set_field_default(self, doctype: str, fieldname: str, default: str) -> None:
        from frappe.custom.doctype.property_setter.property_setter import make_property_setter

        make_property_setter(doctype, fieldname, "default", default, "Text", validate_fields_for_doctype=False)
        make_property_setter(doctype, fieldname, "read_only", "1", "Check", validate_fields_for_doctype=False)

    def close_doctype(self, doctype: str) -> None:
        from frappe.core.doctype.custom_docperm.custom_docperm import update_custom_docperm
        from frappe.permissions import setup_custom_perms

        # Custom rows replace the standard rows. Every right on them becomes zero.
        setup_custom_perms(doctype)
        # list-limit: one DocType holds only a few permission rows.
        for name in frappe.get_all("Custom DocPerm", filters={"parent": doctype}, pluck="name"):
            update_custom_docperm(name, dict.fromkeys(RIGHTS, 0))

    def hide_workspace(self, name: str) -> None:
        if frappe.db.exists("Workspace", name):
            frappe.db.set_value("Workspace", name, "is_hidden", 1)


class BasicFinancialProfile:
    """Apply and hold the basic financial profile on an ERPNext site."""

    def __init__(self, gateway: Any = None) -> None:
        self._gateway = gateway or FrappeProfileGateway()

    def is_active(self) -> bool:
        if "erpnext" not in set(self._gateway.installed_apps() or ()):
            return False
        return self._gateway.profile() not in STOCK_PROFILES

    def apply(self) -> None:
        if not self.is_active():
            return
        for doctype, fieldname, default in FIELD_DEFAULTS:
            if self._gateway.doctype_exists(doctype):
                self._gateway.set_field_default(doctype, fieldname, default)
        for doctype in CLOSED_DOCTYPES:
            if self._gateway.doctype_exists(doctype):
                self._gateway.close_doctype(doctype)
        for name in CLOSED_WORKSPACES:
            self._gateway.hide_workspace(name)

    def hold_item(self, doc: Any) -> None:
        if self.is_active():
            doc.is_stock_item = 0

    def hold_invoice(self, doc: Any) -> None:
        if self.is_active():
            doc.update_stock = 0

    def refuse_stock_movement(self, doc: Any) -> None:
        if self.is_active():
            message = frappe._("Stock is closed on this site. {0} cannot move stock.")
            frappe.throw(message.format(frappe._(doc.doctype)), frappe.PermissionError)


def apply_basic_financial_profile() -> None:
    """Install step: write the profile settings and permissions."""
    BasicFinancialProfile(FrappeProfileGateway()).apply()


def keep_item_without_stock(doc, method=None) -> None:
    """`Item.before_insert`: a new item does not keep stock."""
    BasicFinancialProfile(FrappeProfileGateway()).hold_item(doc)


def keep_invoice_without_stock(doc, method=None) -> None:
    """Invoice `before_validate`: the invoice never updates stock."""
    BasicFinancialProfile(FrappeProfileGateway()).hold_invoice(doc)


def refuse_stock_movement(doc, method=None) -> None:
    """Stock document `validate`: no path moves stock while the profile is active."""
    BasicFinancialProfile(FrappeProfileGateway()).refuse_stock_movement(doc)
