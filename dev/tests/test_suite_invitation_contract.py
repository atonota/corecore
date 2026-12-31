# SPDX-License-Identifier: MIT
"""User Invitation actions share Frappe's document dispatcher and need a record."""

import unittest
from pathlib import Path

import jsonschema
import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "suite_modules.openapi.yaml"


class SuiteInvitationContractTests(unittest.TestCase):
    def test_dispatcher_names_and_request_are_consistent(self):
        paths = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]
        self.assertFalse(any("EnglishInvitation." in path for path in paths))
        operation = paths["/api/method/run_doc_method"]["post"]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        validator = jsonschema.Draft202012Validator(schema)
        methods = {"cancel_invite", "expire"}
        self.assertEqual(set(schema["properties"]["method"]["enum"]), methods)
        self.assertEqual(
            set(operation["x-frappe-document-methods"]),
            {f"suite_modules.account_mail.EnglishInvitation.{method}" for method in methods},
        )
        record = {"dt": "User Invitation", "dn": "INV-1"}
        for method in methods:
            validator.validate({"method": method, **record})
        for invalid in (
            {"method": "cancel_invite"},
            {"method": "expire", "dt": record["dt"]},
            {"method": "expire", "dn": record["dn"]},
            {"method": "expire", "dt": "User", "dn": "INV-1"},
            {"method": "expire", "docs": {"doctype": "User Invitation", "name": "INV-1", "modified": "1"}},
            {"method": "expire", **record, "docs": {}},
            {"method": "other", **record},
        ):
            with self.subTest(invalid=invalid):
                self.assertFalse(validator.is_valid(invalid))
