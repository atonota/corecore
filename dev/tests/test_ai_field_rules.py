# SPDX-License-Identifier: MIT
"""G-85: field rules of the AI data tools (read, write, filter, mask), without a site."""

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
TABLE_TYPES = ("Table", "Table MultiSelect")


class MissingDocType(Exception):
    pass


def load_fields():
    """Import the real field rules with a stand-in `frappe`, then restore the module table."""
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text, context=None: text
    frappe.DoesNotExistError = MissingDocType
    frappe.get_meta = None
    frappe.clear_messages = None
    with patch.dict(sys.modules, {"frappe": frappe}), patch.object(sys, "path", [str(APP), *sys.path]):
        for loaded_name in [name for name in sys.modules if name.split(".")[0] == "platform_core"]:
            del sys.modules[loaded_name]
        return importlib.import_module("platform_core.ai.fields")


fields = load_fields()


def docfield(fieldname, fieldtype="Data", options=None, permlevel=0):
    return SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, options=options, permlevel=permlevel)


class FakeMeta:
    """Answers the permission questions of the field rules from fixed lists."""

    def __init__(self, name, docfields, *, hidden=(), open_levels=(0,), istable=False):
        self.name = name
        self.fields = list(docfields)
        self.istable = istable
        self.hidden = set(hidden)
        self.open_levels = open_levels
        self.asked_parents = []

    def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
        self.asked_parents.append(parenttype)
        return [
            field.fieldname
            for field in self.fields
            if field.fieldtype not in TABLE_TYPES and field.fieldname not in self.hidden
        ]

    def get_permlevel_access(self, permission_type="read"):
        return list(self.open_levels)

    def get_table_fields(self):
        return [field for field in self.fields if field.fieldtype in TABLE_TYPES]

    def get_field(self, fieldname):
        return next((field for field in self.fields if field.fieldname == fieldname), None)


def customer_meta(**options):
    return FakeMeta(
        "Customer",
        [
            docfield("title"),
            docfield("notes", "Small Text"),
            docfield("email", "Data", "Email"),
            docfield("iban"),
            docfield("api_key"),
            docfield("portal_login", "Password"),
            docfield("lines", "Table", "Customer Line"),
            docfield("audit_rows", "Table", "Customer Audit", permlevel=1),
        ],
        **options,
    )


class FieldRuleTests(unittest.TestCase):
    def denial_code(self, check, *arguments):
        with self.assertRaises(fields.ToolDenied) as caught:
            check(*arguments)
        return caught.exception.code


class ReadAndWriteTests(FieldRuleTests):
    def test_readable_fields_are_the_permitted_ones_without_secrets_plus_standard_fields(self):
        expected = {"title", "notes", "email", "iban", "lines", *fields.STANDARD_FIELDS}
        self.assertEqual(fields.readable(customer_meta()), expected)

    def test_field_that_the_user_may_not_read_is_left_out(self):
        self.assertNotIn("notes", fields.readable(customer_meta(hidden={"notes"})))

    def test_table_field_follows_its_permission_level(self):
        self.assertIn("audit_rows", fields.readable(customer_meta(open_levels=(0, 1))))
        self.assertNotIn("audit_rows", fields.readable(customer_meta()))

    def test_writable_fields_have_no_secrets_and_no_standard_fields(self):
        self.assertEqual(fields.writable(customer_meta()), {"title", "notes", "email", "iban", "lines"})


class ReadCheckTests(FieldRuleTests):
    def test_standard_and_readable_fields_pass(self):
        fields.check_readable(customer_meta(), "modified")
        fields.check_readable(customer_meta(), "title")

    def test_unknown_field_is_refused_as_invalid_arguments(self):
        self.assertEqual(self.denial_code(fields.check_readable, customer_meta(), "nickname"), "invalid_arguments")

    def test_secret_field_is_refused_by_type_and_by_name(self):
        for fieldname in ("portal_login", "api_key"):
            with self.subTest(fieldname=fieldname):
                self.assertEqual(self.denial_code(fields.check_readable, customer_meta(), fieldname), "secret_field")

    def test_field_without_read_permission_is_refused(self):
        meta = customer_meta(hidden={"notes"})
        self.assertEqual(self.denial_code(fields.check_readable, meta, "notes"), "field_not_permitted")


class PersonalFieldTests(FieldRuleTests):
    def test_personal_field_cannot_filter_or_sort(self):
        fields.check_filterable(customer_meta(), "title")
        for fieldname in ("email", "iban"):
            with self.subTest(fieldname=fieldname):
                code = self.denial_code(fields.check_filterable, customer_meta(), fieldname)
                self.assertEqual(code, "field_not_permitted")

    def test_mask_marker_cannot_be_written_into_a_personal_field(self):
        meta = customer_meta()
        marker = fields.masking.REDACTED
        self.assertEqual(self.denial_code(fields.check_not_masked, meta.get_field("iban"), marker), "invalid_arguments")
        fields.check_not_masked(meta.get_field("iban"), "TR00 0000")
        fields.check_not_masked(meta.get_field("title"), marker)

    def test_list_row_masks_personal_fields_and_keeps_the_rest(self):
        row = {"title": "Acme", "email": "a@example.com", "iban": "", "count": 3}
        masked = fields.mask_row(row, customer_meta())
        self.assertEqual(masked, {"title": "Acme", "email": fields.masking.REDACTED, "iban": "", "count": 3})


class CleanRecordTests(FieldRuleTests):
    def child_metas(self):
        metas = {"Customer Line": FakeMeta("Customer Line", [docfield("label"), docfield("iban")], istable=True)}
        patcher = patch.object(fields.frappe, "get_meta", metas.__getitem__)
        patcher.start()
        self.addCleanup(patcher.stop)
        return metas

    def test_record_loses_internal_secret_and_unreadable_keys_and_masks_personal_fields(self):
        record = {
            "name": "CUST-1",
            "doctype": "Customer",
            "title": "Acme",
            "notes": "private",
            "email": "a@example.com",
            **dict.fromkeys(("api_key", "session_token"), "hidden"),
            "_user_tags": "x",
        }
        cleaned = fields.clean(record, customer_meta(hidden={"notes"}))
        expected = {"name": "CUST-1", "doctype": "Customer", "title": "Acme", "email": fields.masking.REDACTED}
        self.assertEqual(cleaned, expected)

    def test_child_rows_are_cleaned_with_the_child_rules_and_the_parent_name(self):
        metas = self.child_metas()
        record = {"lines": [{"label": "first", "iban": "TR00", "_idx": 1}, "kept-as-is"]}
        cleaned = fields.clean(record, customer_meta())
        self.assertEqual(cleaned, {"lines": [{"label": "first", "iban": fields.masking.REDACTED}, "kept-as-is"]})
        self.assertEqual(metas["Customer Line"].asked_parents, ["Customer"])

    def test_child_table_of_a_read_blocked_doctype_is_removed(self):
        meta = FakeMeta("Hook Owner", [docfield("title"), docfield("headers", "Table", "Webhook Header")])
        self.assertEqual(fields.clean({"title": "t", "headers": [{"a": 1}]}, meta), {"title": "t"})


class MetaLookupTests(FieldRuleTests):
    def test_unknown_doctype_is_refused_and_the_framework_message_is_cleared(self):
        cleared = []

        def missing(doctype):
            raise MissingDocType(doctype)

        for patcher in (
            patch.object(fields.frappe, "get_meta", missing),
            patch.object(fields.frappe, "clear_messages", lambda: cleared.append(True)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(self.denial_code(fields.get_meta, "No Such Type"), "unknown_doctype")
        self.assertEqual(cleared, [True])


if __name__ == "__main__":
    unittest.main()
