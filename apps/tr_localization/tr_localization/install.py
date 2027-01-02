"""Idempotent installation through native Frappe document operations."""

from collections.abc import Callable

import frappe
from frappe import _

from tr_localization.company import TaxTemplateInstaller
from tr_localization.e_invoice_status import install_status_fields
from tr_localization.financial_profile import apply_basic_financial_profile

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

    roles = ("System Manager",)
    if frappe.db.exists("Role", "Accounts Manager"):
        roles += ("Accounts Manager",)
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


class LocalizationInstaller:
    """Run installation and migration steps with injected site services."""

    def __init__(
        self,
        currency_installer: Callable[[], None] | None = None,
        address_field_installer: Callable[..., None] | None = None,
        tax_installer: TaxTemplateInstaller | None = None,
        status_field_installer: Callable[[], None] | None = None,
        profile_installer: Callable[[], None] | None = None,
    ) -> None:
        self._configure_currency = currency_installer or configure_currency
        self._install_address_fields = address_field_installer or install_address_fields
        self._tax_installer = tax_installer
        self._install_status_fields = status_field_installer or install_status_fields
        self._apply_profile = profile_installer or apply_basic_financial_profile

    def after_migrate(self) -> None:
        self._configure_currency()
        self._install_address_fields()
        self._install_status_fields()
        self._apply_profile()

    def after_install(self) -> None:
        self._configure_currency()
        self._install_address_fields(first_install=True)
        self._install_status_fields()
        self._apply_profile()
        # Installation is an administrator operation. No caller-selected company is queried.
        active_tax_installer = self._tax_installer or TaxTemplateInstaller()
        active_tax_installer.install_for_existing_companies()


def after_migrate() -> None:
    """Apply the field permissions and currency correction to existing installations."""
    LocalizationInstaller().after_migrate()


def after_install() -> None:
    LocalizationInstaller().after_install()
