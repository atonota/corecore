"""Installation grants only the PO-approved identity-field roles."""

import re
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_localization import APP, Document, FrappeFixture


class AddressPermissionTest(FrappeFixture):
    def setUp(self):
        super().setUp()
        self.permissions = [
            Document(role="Sales User", permlevel=0, read=1, write=1, if_owner=0),
            Document(role="System Manager", permlevel=0, read=1, write=1, if_owner=0),
        ]
        self.frappe.log_error = Mock()
        self.frappe.get_meta = Mock(return_value=SimpleNamespace(permissions=self.permissions, fields=[]))
        self.fields = Mock()

        def add_permission(doctype, role, permlevel=0, ptype=None):
            self.assertEqual(doctype, "Address")
            if not any(
                p.role == role and p.permlevel == permlevel and not p.if_owner for p in self.permissions
            ):
                self.permissions.append(
                    Document(role=role, permlevel=permlevel, read=1, write=0, if_owner=0, save=Mock())
                )

        def get_doc(doctype, filters):
            self.assertEqual(doctype, "Custom DocPerm")
            self.assertEqual(filters["parent"], "Address")
            for p in self.permissions:
                if (
                    not p.standard
                    and p.role == filters["role"]
                    and p.permlevel == filters["permlevel"]
                    and p.if_owner == filters["if_owner"]
                ):
                    return p
            raise LookupError("Custom DocPerm not found")

        self.frappe.get_doc.side_effect = get_doc

        def setup_custom_perms(doctype):
            self.assertEqual(doctype, "Address")
            for p in self.permissions:
                p.pop("standard", None)

        self.native = SimpleNamespace(add_permission=add_permission, setup_custom_perms=setup_custom_perms)
        self.patches = patch.dict(
            "sys.modules",
            {
                "frappe.permissions": self.native,
                "frappe.custom.doctype.custom_field.custom_field": SimpleNamespace(
                    create_custom_fields=self.fields
                ),
            },
        )
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def test_install_grants_two_roles_and_keeps_sales_user_at_level_zero(self):
        module = self.load("install")
        module.install_address_fields(first_install=True)
        module.install_address_fields()
        identity = next(
            f
            for f in self.fields.call_args.args[0]["Address"]
            if f["fieldname"] == "custom_trl_identity_number"
        )
        self.assertEqual(identity["permlevel"], 2)
        granted = {(p.role, p.read, p.write) for p in self.permissions if p.permlevel == 2}
        self.assertEqual(granted, {("Accounts Manager", 1, 1), ("System Manager", 1, 1)})
        self.assertEqual(len([p for p in self.permissions if p.permlevel == 2]), 2)
        self.assertFalse(any(p.permlevel == 1 for p in self.permissions))
        self.assertFalse(any(p.role == "Sales User" and p.permlevel == 2 for p in self.permissions))
        self.assertEqual(
            self.permissions[0], Document(role="Sales User", permlevel=0, read=1, write=1, if_owner=0)
        )
        self.assertTrue(all(call.args[0] == "Custom DocPerm" for call in self.frappe.get_doc.call_args_list))

    def test_read_only_level_zero_is_kept_and_reported(self):
        restricted = self.permissions[1]
        restricted.write = 0
        restricted.save = Mock()
        module = self.load("install")
        module.install_address_fields(first_install=True)
        module.install_address_fields()
        self.assertEqual((restricted.read, restricted.write), (1, 0))
        accounts = next(p for p in self.permissions if p.role == "Accounts Manager" and p.permlevel == 0)
        self.assertEqual((accounts.read, accounts.write), (1, 0))
        reported = " ".join(str(call) for call in self.frappe.log_error.call_args_list)
        self.assertIn("System Manager", reported)
        self.assertIn("Accounts Manager", reported)
        self.assertIn("level 0", reported)

    def test_owner_only_level_zero_is_not_widened_and_is_reported(self):
        owned = Document(role="Accounts Manager", permlevel=0, read=1, write=1, if_owner=1)
        self.permissions.append(owned)
        original = [dict(p) for p in self.permissions]
        self.load("install").install_address_fields()
        accounts = [dict(p) for p in self.permissions if p.role == "Accounts Manager"]
        self.assertEqual(accounts, [dict(owned)])
        self.assertEqual(self.permissions[: len(original)], original)
        reported = " ".join(str(call) for call in self.frappe.log_error.call_args_list)
        self.assertIn("Accounts Manager", reported)

    def test_migration_does_not_restore_removed_level_zero_rule(self):
        original = [dict(p) for p in self.permissions]
        self.load("install").install_address_fields()
        self.assertFalse(any(p.role == "Accounts Manager" for p in self.permissions))
        self.assertEqual([dict(p) for p in self.permissions[: len(original)]], original)
        reported = " ".join(str(call) for call in self.frappe.log_error.call_args_list)
        self.assertIn("Accounts Manager", reported)

    def test_migration_reads_standard_level_zero_rule_without_custom_copy(self):
        for p in self.permissions:
            p.standard = 1
        self.load("install").install_address_fields()
        self.assertFalse(any(p.role == "Accounts Manager" for p in self.permissions))
        granted = {(p.role, p.read, p.write) for p in self.permissions if p.permlevel == 2}
        self.assertEqual(granted, {("System Manager", 1, 1)})

    def test_writable_level_zero_is_not_reported(self):
        self.permissions.append(Document(role="Accounts Manager", permlevel=0, read=1, write=1, if_owner=0))
        self.load("install").install_address_fields()
        self.frappe.log_error.assert_not_called()

    def test_owner_only_grant_is_preserved_while_unconditional_grant_is_added(self):
        owned = Document(role="Accounts Manager", permlevel=2, read=1, write=0, if_owner=1)
        self.permissions.append(owned)
        self.load("install").install_address_fields(first_install=True)
        self.assertEqual(owned.write, 0)
        self.assertTrue(
            any(
                p.role == "Accounts Manager" and p.permlevel == 2 and p.write == 1 and not p.if_owner
                for p in self.permissions
            )
        )

    def test_conflicting_level_two_grant_stops_before_creating_personal_field(self):
        self.permissions.append(Document(role="Sales User", permlevel=2, read=1, write=1, if_owner=0))
        original = [dict(p) for p in self.permissions]
        with self.assertRaises(ValueError):
            self.load("install").install_address_fields()
        self.fields.assert_not_called()
        self.assertEqual(self.permissions, original)

    def test_other_level_two_field_stops_before_granting_access(self):
        self.frappe.get_meta.return_value.fields = [Document(fieldname="custom_private_note", permlevel=2)]
        original = [dict(p) for p in self.permissions]
        with self.assertRaises(ValueError):
            self.load("install").install_address_fields()
        self.fields.assert_not_called()
        self.frappe.get_doc.assert_not_called()
        self.assertEqual(self.permissions, original)

    def test_erpnext_level_one_field_and_rules_do_not_stop_installation(self):
        """ERPNext keeps Address level one for its own field (AJA-6592)."""
        self.frappe.get_meta.return_value.fields = [
            Document(fieldname="is_your_company_address", permlevel=1)
        ]
        self.permissions.append(Document(role="Accounts Manager", permlevel=0, read=1, write=1, if_owner=0))
        erpnext_rules = [
            Document(role="System Manager", permlevel=1, read=1, write=1, if_owner=0),
            Document(role="Accounts Manager", permlevel=1, read=1, write=1, if_owner=0),
            Document(role="Accounts User", permlevel=1, read=1, write=0, if_owner=0),
        ]
        self.permissions.extend(erpnext_rules)
        original = [dict(p) for p in erpnext_rules]
        module = self.load("install")
        module.install_address_fields(first_install=True)
        module.install_address_fields()
        self.fields.assert_called()
        self.assertEqual([dict(p) for p in self.permissions if p.permlevel == 1], original)
        granted = {(p.role, p.read, p.write) for p in self.permissions if p.permlevel == 2}
        self.assertEqual(granted, {("Accounts Manager", 1, 1), ("System Manager", 1, 1)})
        self.frappe.log_error.assert_not_called()

    def test_migration_updates_existing_installations(self):
        module = self.load("install")
        hooks = self.load("hooks")
        self.assertEqual(hooks.after_migrate, "tr_localization.install.after_migrate")
        with (
            patch.object(module, "configure_currency") as currency,
            patch.object(module, "install_address_fields") as fields,
            patch.object(module, "apply_basic_financial_profile") as profile,
        ):
            module.after_migrate()
        currency.assert_called_once_with()
        fields.assert_called_once_with()
        profile.assert_called_once_with()

    def test_exempt_category_translation_is_exact(self):
        catalogue = (APP / "tr_localization/locale/tr.po").read_text()
        self.assertRegex(catalogue, re.compile(r'msgid "TRL Exempt"\s+msgstr "İstisna"'))
