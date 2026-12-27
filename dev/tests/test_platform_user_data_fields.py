# SPDX-License-Identifier: MIT
"""G-97 KVKK: platform_core declares its personal data records in the `user_data_fields` hook (AJA-2493).

Frappe builds the personal data download file from this hook (personal_data_download_request.get_user_data).
The account deletion step reads the same hook (identity/anonymization_scope.py).
The checks read the source and the DocType files, so they need no Frappe site:
- every platform_core record bound to a person is listed, or is left out with a written reason,
- each `filter_by` field exists and points to the person,
- the download file does not carry live session ids or device tokens.
"""

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core" / "platform_core"

# Records that hold a person's e-mail in a Data field instead of a Link to User.
DATA_USER_FIELDS = {
    "PLT Terms Acceptance": "user",
    "PLT Age Consent Status": "user",
    "PLT Parental Consent": "user",
}

# Records bound to a person that stay out of the hook, with the reason.
LEFT_OUT = {
    "PLT Service Key": "Site credentials link to a service account. Never export a credential digest.",
    "PLT AI Action Proposal": (
        "args, preview and revert JSON copy other records; the AI Action Log row of each step is in the file"
    ),
    "PLT Enterprise IdP Exception": "organization approval record; the person is only requester or approver",
    "PLT Help Topic": "help content record; content_owner names the editor, not personal data",
    "PLT Legal Hold": (
        "legal hold record (CC-P323); it must outlive the deletion it stops, the person is only its scope"
    ),
    "PLT Mobile Installation": (
        "live session id and notification token; revoke_user_installations deletes the rows"
    ),
    "PLT Web Push Subscription": (
        "browser push endpoint and keys; delete_web_push_subscription and User on_trash delete the rows"
    ),
    "PLT Reseller Customer Request": "reseller business record; the person is only requester or approver",
    "PLT Upload Incident": "security evidence of a deleted infected upload; the person is only the uploader",
    "PLT Translation Job": "translation approval record; the person is only reviewer or approver",
    "PLT Legal Hold": (
        "CC-P348 legal hold; account deletion must not change it and its legal reason stays with the company"
    ),
}

# Fields that must never reach a download file.
SECRET_FIELDS = {"notification_token", "session_key"}

EXPECTED = [
    {"doctype": "PLT Discovery State", "filter_by": "user"},
    {
        "doctype": "PLT AI Action Log",
        "filter_by": "user",
        "redact_fields": ["ip", "client_info"],
        "clear_fields": ["ip", "client_info"],
    },
    {
        "doctype": "PLT Saved List View",
        "filter_by": "user",
        "redact_fields": ["label", "search", "filter_value"],
        "clear_fields": ["search", "filter_value"],
    },
    {"doctype": "PLT Tour Progress", "filter_by": "user"},
    {"doctype": "PLT Terms Acceptance", "filter_by": "user"},
    {"doctype": "PLT Role Change", "filter_by": "member", "redact_fields": ["changed_by"]},
    {"doctype": "PLT Organization Membership", "filter_by": "user"},
    {"doctype": "PLT Identity Link", "filter_by": "user"},
    {"doctype": "PLT Mobile Account State", "filter_by": "account"},
    {"doctype": "PLT AI Usage Log", "filter_by": "user"},
    {"doctype": "PLT Consent Preference", "filter_by": "user"},
    {"doctype": "PLT Translation Report", "filter_by": "reported_by"},
    {
        "doctype": "PLT Age Consent Status",
        "filter_by": "user",
        "redact_fields": ["pending_guardian_email"],
        "clear_fields": ["pending_guardian_email"],
    },
    {
        "doctype": "PLT Parental Consent",
        "filter_by": "user",
        "redact_fields": ["guardian_email"],
    },
]


def doctype_definitions() -> dict[str, dict]:
    definitions = {}
    for path in APP.rglob("doctype/*/*.json"):
        definition = json.loads(path.read_text(encoding="utf-8"))
        if definition.get("doctype") == "DocType":
            definitions[definition["name"]] = definition
    return definitions


def fields_of(definition: dict) -> dict[str, dict]:
    return {field["fieldname"]: field for field in definition["fields"]}


def hook_value() -> list[dict]:
    tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["user_data_fields"]:
            return ast.literal_eval(node.value)
    raise AssertionError("platform_core hooks.py does not set user_data_fields")


class PlatformUserDataFieldsTest(unittest.TestCase):
    def test_hook_lists_the_platform_records_of_the_person(self):
        self.assertEqual(hook_value(), EXPECTED)

    def test_every_person_record_is_listed_or_left_out_with_a_reason(self):
        listed = {spec["doctype"] for spec in hook_value()}
        for name, definition in doctype_definitions().items():
            if definition.get("istable"):
                continue
            links_user = any(
                field["fieldtype"] == "Link" and field.get("options") == "User"
                for field in definition["fields"]
            )
            if links_user or name in DATA_USER_FIELDS:
                with self.subTest(doctype=name):
                    self.assertTrue(
                        name in listed or name in LEFT_OUT, f"{name} is neither listed nor left out"
                    )
        self.assertFalse(listed & LEFT_OUT.keys())
        for name, reason in LEFT_OUT.items():
            self.assertIn(name, doctype_definitions())
            self.assertTrue(reason.strip())

    def test_filter_field_points_to_the_person(self):
        definitions = doctype_definitions()
        for spec in hook_value():
            with self.subTest(doctype=spec["doctype"]):
                field = fields_of(definitions[spec["doctype"]])[spec["filter_by"]]
                if DATA_USER_FIELDS.get(spec["doctype"]) == spec["filter_by"]:
                    self.assertEqual(field["fieldtype"], "Data")
                else:
                    self.assertEqual((field["fieldtype"], field.get("options")), ("Link", "User"))

    def test_listed_records_carry_no_live_secret(self):
        definitions = doctype_definitions()
        for spec in hook_value():
            with self.subTest(doctype=spec["doctype"]):
                self.assertFalse(SECRET_FIELDS & fields_of(definitions[spec["doctype"]]).keys())


if __name__ == "__main__":
    unittest.main()
