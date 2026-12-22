"""Idempotent installation through native Frappe document operations."""

import frappe
from frappe import _

# ERPNext keeps Address level one for its own "is_your_company_address" field, with its own
# roles. The identity number therefore owns level two (PO decision, AJA-6592).
IDENTITY_LEVEL = 2


def configure_currency() -> None:
    currency = frappe.get_doc("Currency", "TRY")
    currency.symbol = "₺"
    currency.symbol_on_right = 0
    currency.number_format = "#.###,##"
    currency.fraction = "Kuruş"
    currency.fraction_units = 100
    currency.smallest_currency_fraction_value = 0.01
    # platform_core.config.turkey_setup (G-41) enables TRY and owns the system number format.
    currency.save()


def install_address_fields(first_install: bool = False) -> None:
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    install_identity_permissions(first_install)
    create_custom_fields(
        {
            "Address": [
                {
                    "fieldname": "custom_trl_district",
                    "label": "District",
                    "fieldtype": "Data",
                    "insert_after": "state",
                    "description": "District in the installed Turkish province catalogue.",
                },
                {
                    "fieldname": "custom_trl_tax_office",
                    "label": "Tax Office",
                    "fieldtype": "Data",
                    "insert_after": "custom_trl_district",
                    "description": "Turkish tax office for this address.",
                },
                {
                    "fieldname": "custom_trl_tax_id",
                    "label": "Tax Identification Number",
                    "fieldtype": "Data",
                    "insert_after": "custom_trl_tax_office",
                    "description": "Ten ASCII digits. Not an identity verification.",
                },
                {
                    "fieldname": "custom_trl_identity_number",
                    "label": "Identity Number",
                    "fieldtype": "Data",
                    "insert_after": "custom_trl_tax_id",
                    "description": "Optional eleven ASCII digits. Not an identity verification.",
                    "permlevel": IDENTITY_LEVEL,
                },
            ]
        }
    )


def install_identity_permissions(first_install: bool = False) -> None:
    """Reserve the identity level of Address for the approved roles without replacing other permissions.

    Other levels, for example level one of ERPNext, are neither checked nor changed.

    Only the first installation may add a missing level zero rule. A migration never restores
    a level zero rule that an administrator removed.
    """
    from frappe.permissions import add_permission, setup_custom_perms

    roles = ("Accounts Manager", "System Manager")
    meta = frappe.get_meta("Address")
    if any(
        f.permlevel == IDENTITY_LEVEL and f.fieldname != "custom_trl_identity_number" for f in meta.fields
    ):
        frappe.throw(
            _("Address permission level {0} is already used by another field.").format(IDENTITY_LEVEL)
        )
    permissions = meta.permissions
    if any(
        p.permlevel == IDENTITY_LEVEL and p.role not in roles and (p.read or p.write) for p in permissions
    ):
        frappe.throw(
            _("Address permission level {0} is already granted to another role.").format(IDENTITY_LEVEL)
        )
    missing = []
    custom_rules_ready = False
    for role in roles:
        # Frappe requires the same role at level zero before allowing a higher level.
        # An existing level zero rule is the administrator's decision and is never widened.
        # Level zero is read from the merged metadata because it may still be a standard DocPerm.
        role_rules = [p for p in permissions if p.role == role and p.permlevel == 0]
        general_rules = [p for p in role_rules if not p.if_owner]
        if general_rules:
            if not any(p.read and p.write for p in general_rules):
                missing.append(role)
        elif first_install and not role_rules:
            # The new rule is read only, so the role still needs an administrator decision.
            add_permission("Address", role, permlevel=0)
            missing.append(role)
        else:
            # A removed or owner-only rule must not become access to every address.
            missing.append(role)
            continue
        if not custom_rules_ready:
            # Rules above level zero are stored as Custom DocPerm records.
            setup_custom_perms("Address")
            custom_rules_ready = True
        if not any(p.role == role and p.permlevel == IDENTITY_LEVEL and not p.if_owner for p in permissions):
            add_permission("Address", role, permlevel=IDENTITY_LEVEL)
        identity = frappe.get_doc(
            "Custom DocPerm",
            {"parent": "Address", "role": role, "permlevel": IDENTITY_LEVEL, "if_owner": 0},
        )
        if not identity.read or not identity.write:
            identity.read = 1
            identity.write = 1
            identity.save()
    if missing:
        message = _(
            "Address level 0 read and write permission for all addresses is missing for: {0}. Installation does not widen level 0 permissions. These roles cannot edit the identity number until an administrator grants this permission on Address."  # noqa: E501
        ).format(", ".join(missing))
        frappe.log_error(title=_("Turkish localization: identity field permission"), message=message)
        print(message)


def after_migrate() -> None:
    """Apply the field permissions and currency correction to existing installations."""
    configure_currency()
    install_address_fields()


def after_install() -> None:
    configure_currency()
    install_address_fields(first_install=True)
    if not frappe.db.exists("Tax Category", "TRL Exempt"):
        frappe.get_doc({"doctype": "Tax Category", "title": "TRL Exempt"}).insert()
    # Installation is an administrator operation. No caller-selected company is queried.
    from tr_localization.company import install_tax_templates

    # list-limit: every Turkish company needs its tax templates. A site has a few companies.
    for company in frappe.get_all("Company", filters={"country": "Türkiye"}, pluck="name"):
        install_tax_templates(frappe.get_doc("Company", company))
