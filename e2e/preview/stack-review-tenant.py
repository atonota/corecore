"""Give the local review accounts their tenant roles. Runs in the stack's tenant-web container.

Input on stdin: issuer, accounts (email, subject, first_name, last_name, tenant_roles, employee,
an optional user_type and an optional role_profile) and the sample reseller_links.
Creates or updates each Frappe user, links it to its Keycloak identity as the first sign-in would,
adds the listed roles and, for an employee account, one synthetic Employee record.
An account with user_type "Website User" keeps only its listed roles (G-53). An earlier run gave
the tenant administrator "System Manager"; this run takes that role away again.
An account with a role_profile gets that Role Profile, and the profile gives its role (G-168,
G-169, G-170). The four panel role accounts work this way. None of them holds "System Manager".
Each sample reseller link becomes one "PLT Reseller Customer Link" row, found by its customer tenant.
A second run finds the same rows and changes nothing.
Every listed role and profile must already exist on the tenant, and so must the link type.
A missing one stops the run before any change.
Output on stdout: the users it prepared. No password reaches the tenant: sign-in goes through Keycloak.
"""

import json
import os
import sys

import frappe
from frappe.utils import add_days, today

SITE = "tenant1.localhost"
COMPANY = "Review Synthetic"
LINK = "PLT Identity Link"
RESELLER_LINK = "PLT Reseller Customer Link"
RESELLER_FIELDS = ("reseller_tenant", "customer_name", "site_status")


def insert(doctype, **fields):
    return frappe.get_doc({"doctype": doctype, **fields}).insert()


def ensure_company():
    if frappe.db.exists("Company", COMPANY):
        return COMPANY
    if not frappe.db.exists("Warehouse Type", "Transit"):
        insert("Warehouse Type", name="Transit")
    return insert(
        "Company", company_name=COMPANY, abbr="REVS", default_currency="TRY", country="Türkiye"
    ).name


def ensure_user(issuer, account):
    from platform_core.identity import sign_in

    email = account["email"]
    if frappe.db.exists("User", email):
        user = frappe.get_doc("User", email)
    else:
        user = frappe.new_doc("User")
        user.update({"email": email, "send_welcome_email": 0})
        user.flags.no_welcome_mail = True
    user.update({"first_name": account["first_name"], "last_name": account["last_name"], "enabled": 1})
    website = account.get("user_type") == "Website User"
    if account.get("role_profile"):
        user.set("role_profiles", [{"role_profile": account["role_profile"]}])
    if website:
        wanted = account["tenant_roles"]
        user.roles[:] = [row for row in user.roles if row.role in wanted]
        for role in wanted:
            if role not in {row.role for row in user.roles}:
                user.append("roles", {"role": role})
        user.user_type = "Website User"
    user.save()
    linked = frappe.db.get_value(LINK, {"issuer": issuer, "subject": account["subject"]}, "user")
    if linked and linked != email:
        raise SystemExit(f"The Keycloak identity of {email} is linked to another user.")
    if not linked:
        sign_in.create_link(issuer, account["subject"], email)
    missing = [role for role in account["tenant_roles"] if role not in frappe.get_roles(email)]
    if missing and not website:
        user.add_roles(*missing)
    if account.get("employee") and not frappe.db.exists("Employee", {"user_id": email}):
        if not frappe.db.exists("Gender", "Other"):
            insert("Gender", gender="Other")
        insert(
            "Employee",
            first_name=account["first_name"],
            last_name=account["last_name"],
            company=ensure_company(),
            status="Active",
            gender="Other",
            date_of_birth="1990-01-01",
            date_of_joining=add_days(today(), -30),
            user_id=email,
            create_user_permission=0,
        )
    return email


def require_roles(accounts, links):
    """Stop before any change when a listed role, profile or the link type is not on the tenant.
    No other role stands in."""
    missing = sorted(
        {role for account in accounts for role in account["tenant_roles"] if not frappe.db.exists("Role", role)}
        | {
            account["role_profile"]
            for account in accounts
            if account.get("role_profile") and not frappe.db.exists("Role Profile", account["role_profile"])
        }
    )
    if links and not frappe.db.exists("DocType", RESELLER_LINK):
        missing.append(RESELLER_LINK)
    if missing:
        raise SystemExit(
            "These do not exist on " + SITE + ": " + ", ".join(missing) + ". "
            "Migrate the tenant so its apps create them (platform_core creates the panel roles, "
            "their role profiles and the PLT Reseller Customer Link type), "
            "then run review-accounts again. No account was changed."
        )


def ensure_reseller_link(link):
    """One row per sample customer. The row is updated only when the file says something else."""
    wanted = {field: link[field] for field in RESELLER_FIELDS}
    row = frappe.db.get_value(
        RESELLER_LINK, {"customer_tenant": link["customer_tenant"]}, ["name", *RESELLER_FIELDS], as_dict=True
    )
    if row is None:
        frappe.get_doc(
            {"doctype": RESELLER_LINK, "customer_tenant": link["customer_tenant"], **wanted}
        ).insert()
    elif any(row[field] != value for field, value in wanted.items()):
        frappe.db.set_value(RESELLER_LINK, row["name"], wanted)
    return link["customer_tenant"]


def main():
    payload = json.load(sys.stdin)
    os.chdir("sites")
    frappe.init(site=SITE, sites_path=".")
    try:
        frappe.connect()
        frappe.set_user("Administrator")
        links = payload.get("reseller_links", [])
        require_roles(payload["accounts"], links)
        users = [ensure_user(payload["issuer"], account) for account in payload["accounts"]]
        customers = [ensure_reseller_link(link) for link in links]
        frappe.db.commit()
    finally:
        frappe.destroy()
    print(json.dumps({"users": users, "reseller_customers": customers}))


if __name__ == "__main__":
    main()
