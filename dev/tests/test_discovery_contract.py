# SPDX-License-Identifier: MIT
"""The discovery contract matches the server (G-140, `platform_core.api.discovery`)."""

import re
import unittest
from pathlib import Path

try:
    import jsonschema
    import yaml
except ImportError:  # The schema tests need the packages of `requirements-openapi-tests.txt`.
    jsonschema = yaml = None

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "platform_core-discovery.openapi.yaml"
RULES = ROOT / "apps" / "platform_core" / "platform_core" / "shell" / "discovery_rules.py"
PREFIX = "/platform_core.api.discovery."


def constant(name):
    match = re.search(rf"^{name} = (\d+)$", RULES.read_text(encoding="utf-8"), re.MULTILINE)
    return int(match.group(1))


@unittest.skipUnless(jsonschema and yaml, "jsonschema and PyYAML are not installed")
class DiscoveryContractTests(unittest.TestCase):
    def setUp(self):
        self.contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))

    def validator(self, schema):
        return jsonschema.Draft202012Validator({**schema, "components": self.contract["components"]})

    def response_schema(self, path, method):
        answer = self.contract["paths"][PREFIX + path][method]["responses"]["200"]
        return answer["content"]["application/json"]["schema"]

    def request_schema(self, path):
        body = self.contract["paths"][PREFIX + path]["post"]["requestBody"]
        return body["content"]["application/json"]["schema"]

    def test_methods_match_the_server(self):
        self.assertEqual(
            {path: set(suggestion_item) for path, suggestion_item in self.contract["paths"].items()},
            {
                PREFIX + "list_suggestions": {"post"},
                PREFIX + "dismiss_suggestion": {"post"},
                PREFIX + "get_activation_report": {"get"},
            },
        )

    def test_answer_limit_matches_the_server(self):
        suggestion_list = self.response_schema("list_suggestions", "post")["properties"]["message"]
        self.assertEqual(suggestion_list["maxItems"], constant("MAX_SUGGESTIONS"))

    def test_suggestion_has_no_condition_or_right(self):
        """The answer does not reveal how a rule reads data."""
        suggestion = self.validator(self.response_schema("list_suggestions", "post"))
        suggestion_item = {
            "id": "define-leave-types",
            "app": "hrms_tr",
            "title": "Define leave types",
            "description": "Leave requests need a leave type.",
            "route": "/panel/leave-type/new",
        }
        self.assertTrue(suggestion.is_valid({"message": [suggestion_item]}))
        leaked = {**suggestion_item, "condition": {"type": "no_records"}}
        self.assertFalse(suggestion.is_valid({"message": [leaked]}))

    def test_requests_refuse_what_the_server_refuses(self):
        listing = self.validator(self.request_schema("list_suggestions"))
        self.assertTrue(listing.is_valid({}))
        self.assertFalse(listing.is_valid({"user": "someone@example.test"}))
        dismiss = self.validator(self.request_schema("dismiss_suggestion"))
        self.assertTrue(dismiss.is_valid({"rule_id": "define-leave-types"}))
        foreign = {"rule_id": "define-leave-types", "user": "someone@example.test"}
        refused = ({}, {"rule_id": "Bad Id"}, foreign)
        for body in refused:
            with self.subTest(body=body):
                self.assertFalse(dismiss.is_valid(body))

    def test_report_names_no_user(self):
        report = self.validator(self.response_schema("get_activation_report", "get"))
        row = {
            "rule_id": "define-leave-types",
            "shown": 3,
            "dismissed": 1,
            "completed": 1,
            "activation_rate": 0.3333,
        }
        self.assertTrue(report.is_valid({"message": {"rules": [row]}}))
        self.assertFalse(report.is_valid({"message": {"rules": [{**row, "user": "someone@example.test"}]}}))


if __name__ == "__main__":
    unittest.main()
