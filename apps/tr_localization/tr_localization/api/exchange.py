"""Manual, permission-checked TCMB import. The request owns the transaction."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import frappe
from frappe import _

from tr_localization.exchange import MAX_BULLETIN_BYTES, parse_rates


def bulletin_today():
    return datetime.now(ZoneInfo("Europe/Istanbul")).date()


def fetch_rates() -> list[dict]:
    import requests

    try:
        with requests.get(
            "https://www.tcmb.gov.tr/kurlar/today.xml", timeout=(3, 10), allow_redirects=False, stream=True
        ) as response:
            if response.status_code != 200:
                frappe.throw(_("The currency bulletin is unavailable."))
            payload = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                payload.extend(chunk)
                if len(payload) > MAX_BULLETIN_BYTES:
                    frappe.throw(_("The currency bulletin is too large."))
        return parse_rates(bytes(payload), today=bulletin_today())
    except (requests.RequestException, ValueError) as error:
        raise frappe.ValidationError(_("The currency bulletin could not be imported.")) from error


IMPORT_SAVEPOINT = "tr_localization_rate_import"


def matches_existing_rate(rate: dict, *, for_update: bool = False) -> bool:
    """Return whether a native record already holds this quote; reject a different rate."""
    filters = {key: field for key, field in rate.items() if key != "exchange_rate"}
    matched = False
    # Native lookups also match a combined Selling-Buying record.
    combined = {**filters, "for_buying": 1, "for_selling": 1}
    for candidate in (filters, combined):
        # A plain read may use an older snapshot; a locking read sees a parallel request's commit.
        if not for_update and not frappe.db.exists("Currency Exchange", candidate):
            continue
        existing = frappe.db.get_value("Currency Exchange", candidate, "exchange_rate", for_update=for_update)
        if existing is None:
            if for_update and candidate is filters:
                return False
            continue
        if Decimal(str(existing)) != rate["exchange_rate"]:
            frappe.throw(_("An existing exchange rate conflicts with the bulletin."))
        matched = True
    return matched


@frappe.whitelist(methods=["POST"])
def import_rates() -> dict:
    """Import into the authenticated site's native Currency Exchange records."""
    check_import_role()
    if not frappe.has_permission("Currency Exchange", ptype="create"):
        frappe.throw(_("Currency Exchange create permission is required."), frappe.PermissionError)
    rates = fetch_rates()
    clean_transaction = frappe.db.transaction_writes == 0
    try:
        return store_rates(rates)
    except frappe.QueryDeadlockError as error:
        # MariaDB 1020 rolls back the whole transaction, including its savepoints.
        if not clean_transaction or not error.__cause__ or error.__cause__.args[:1] != (1020,):
            raise
        frappe.db.rollback()
        check_import_role()
        if not frappe.has_permission("Currency Exchange", ptype="create"):
            frappe.throw(_("Currency Exchange create permission is required."), frappe.PermissionError)
        return store_rates(rates)


def check_import_role() -> None:
    if frappe.session.user == "Guest":
        frappe.throw(_("Sign in to import exchange rates."), frappe.PermissionError)
    if not frappe.db.table_exists("Currency Exchange"):
        frappe.throw(_("Currency Exchange is not installed."))
    frappe.only_for(("System Manager", "Accounts Manager"))


def store_rates(rates: list[dict]) -> dict:
    pending, unchanged = [], 0
    skipped_currencies = set()
    for rate in rates:
        if not frappe.db.exists("Currency", rate["from_currency"]):
            skipped_currencies.add(rate["from_currency"])
            continue
        if matches_existing_rate(rate):
            unchanged += 1
        else:
            pending.append(rate)
    inserted = 0
    for rate in pending:
        # Native autoname makes a parallel import of the same bulletin a duplicate key.
        frappe.db.savepoint(IMPORT_SAVEPOINT)
        doc = frappe.get_doc({"doctype": "Currency Exchange", **rate})
        try:
            doc.insert()
        except frappe.DuplicateEntryError as error:
            frappe.db.rollback(save_point=IMPORT_SAVEPOINT)
            if not doc.name or error.args[:2] != ("Currency Exchange", doc.name):
                raise
            if not matches_existing_rate(rate, for_update=True):
                raise
            unchanged += 1
        else:
            inserted += 1
    return {
        "date": rates[0]["date"],
        "inserted": inserted,
        "unchanged": unchanged,
        "skipped_currencies": sorted(skipped_currencies),
        "skipped_currency_count": len(skipped_currencies),
    }
