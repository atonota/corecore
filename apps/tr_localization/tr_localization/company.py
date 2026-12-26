"""Use ERPNext's verified Turkish chart without changing existing ledgers."""

from collections.abc import Callable, Iterable
from typing import Any

import frappe
from frappe import _

# ERPNext v16.55.0 verified/tr_chart_of_accounts.json supplies these tax leaves.
TAX_ACCOUNTS = {20: "04", 10: "05", 1: "03"}
TURKISH_COUNTRY = "Türkiye"
TURKISH_CHART = "Turkey - Chart of Accounts"
TEMPLATE_SPECS = (
    ("Sales Taxes and Charges Template", "391"),
    ("Purchase Taxes and Charges Template", "191"),
    ("Item Tax Template", None),
)


class TaxTemplateInstaller:
    """Install missing Turkish VAT templates when ERPNext is active on the site."""

    def __init__(
        self,
        runtime: Any = None,
        translate: Callable[[str], str] | None = None,
        installed_apps: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        active_runtime = frappe if runtime is None else runtime
        self._runtime = active_runtime
        self._translate = _ if translate is None else translate
        self._installed_apps = installed_apps or active_runtime.get_installed_apps

    def is_erpnext_installed(self) -> bool:
        return "erpnext" in set(self._installed_apps() or ())

    def install_for_company(self, doc: Any) -> None:
        """Add only missing templates after native Company.on_update creates accounts."""
        if not self.is_erpnext_installed():
            return
        if doc.country != TURKISH_COUNTRY or doc.get("chart_of_accounts") != TURKISH_CHART:
            return
        missing = []
        for rate in TAX_ACCOUNTS:
            for doctype, prefix in TEMPLATE_SPECS:
                if not self._runtime.db.exists(doctype, {"company": doc.name, "title": f"TRL VAT {rate}"}):
                    missing.append((doctype, prefix, rate))
        if not missing:
            return
        required = set()
        for _doctype, prefix, rate in missing:
            required.update(
                (account_prefix, rate) for account_prefix in ((prefix,) if prefix else ("191", "391"))
            )
        accounts = {}
        for prefix, rate in sorted(required):
            account = self._runtime.db.get_value(
                "Account",
                {
                    "company": doc.name,
                    "account_number": f"{prefix}.01.{TAX_ACCOUNTS[rate]}",
                    "is_group": 0,
                    "account_type": "Tax",
                    "disabled": 0,
                },
            )
            if not account:
                self._runtime.throw(
                    self._translate(
                        "The Turkish chart tax accounts must exist before installing tax templates."
                    )
                )
            accounts[prefix, rate] = account
        # Resolve all required accounts before inserting any template.
        for doctype, prefix, rate in missing:
            template: dict[str, Any] = {
                "doctype": doctype,
                "company": doc.name,
                "title": f"TRL VAT {rate}",
            }
            if prefix:
                row: dict[str, Any] = {
                    "charge_type": "On Net Total",
                    "account_head": accounts[prefix, rate],
                    "description": self._translate("VAT {0}%").format(rate),
                    "rate": rate,
                }
                if prefix == "191":
                    row.update(category="Total", add_deduct_tax="Add")
                template.update(is_default=0, taxes=[row])
            else:
                template["taxes"] = [
                    {"tax_type": accounts[account_prefix, rate], "tax_rate": rate}
                    for account_prefix in ("191", "391")
                ]
            self._runtime.get_doc(template).insert()

    def install_for_existing_companies(self) -> None:
        """Install missing templates for every Turkish company when ERPNext is installed."""
        if not self.is_erpnext_installed():
            return
        company_names = self._runtime.get_all("Company", filters={"country": TURKISH_COUNTRY}, pluck="name")
        for company_name in company_names:
            self.install_for_company(self._runtime.get_doc("Company", company_name))


def install_tax_templates(doc, method=None) -> None:
    """Add only missing templates after native Company.on_update creates accounts."""
    TaxTemplateInstaller().install_for_company(doc)
