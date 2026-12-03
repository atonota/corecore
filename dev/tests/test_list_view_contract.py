"""The saved list view contract accepts and refuses the bodies the server tests use (G-70).

The server side is `apps/platform_core/platform_core/api/test_list_view.py`.
"""

import unittest
from pathlib import Path

try:
    import jsonschema
    import yaml
except ImportError:  # The schema tests need the packages of `requirements-openapi-tests.txt`.
    jsonschema = yaml = None

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "platform_core-list-view.openapi.yaml"
SAVE = "/platform_core.api.list_view.save_saved_view"
READ = "/platform_core.api.list_view.get_saved_views"


def view(**query):
    return {"label": "Open tickets", "query": query}


@unittest.skipUnless(jsonschema and yaml, "jsonschema and PyYAML are not installed")
class SavedViewSchemaTests(unittest.TestCase):
    def setUp(self):
        self.contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))

    def validator(self, schema):
        # The schema points to shared parts of the contract.
        return jsonschema.Draft202012Validator({**schema, "components": self.contract["components"]})

    def test_save_accepts_a_new_view_a_change_and_a_delete(self):
        schema = self.contract["paths"][SAVE]["post"]["requestBody"]["content"]["application/json"]["schema"]
        check = self.validator(schema)
        for body in (
            {"doctype": "ToDo", "view": view(filter="status", value="Open")},
            {"doctype": "ToDo", "view": {**view(sort="modified", direction="desc"), "id": "3f2a9c1b7e"}},
            {"doctype": "ToDo", "view": view()},
            {"doctype": "ToDo", "delete": "3f2a9c1b7e"},
        ):
            with self.subTest(body=body):
                self.assertTrue(check.is_valid(body))

    def test_save_refuses_what_the_server_refuses(self):
        schema = self.contract["paths"][SAVE]["post"]["requestBody"]["content"]["application/json"]["schema"]
        check = self.validator(schema)
        for body in (
            {"doctype": "ToDo"},
            {"doctype": "ToDo", "view": view(), "delete": "3f2a9c1b7e"},
            {"doctype": "ToDo", "view": view(), "user": "someone@example.test"},
            {"doctype": "ToDo", "view": {**view(), "user": "someone@example.test"}},
            {"doctype": "ToDo", "view": view(user="someone@example.test")},
            {"doctype": "ToDo", "view": view(direction="up")},
            {"doctype": "ToDo", "view": {"label": "", "query": {}}},
            {"doctype": "ToDo", "view": view(sort="status, name")},
            {"doctype": "ToDo", "delete": "../x"},
            {"doctype": "ToDo", "view": view(), "delete": None},
            {"doctype": "ToDo", "view": None, "delete": "3f2a9c1b7e"},
        ):
            with self.subTest(body=body):
                self.assertFalse(check.is_valid(body))

    def test_the_answer_carries_every_query_part(self):
        answer = self.contract["paths"][READ]["get"]["responses"]["200"]
        schema = answer["content"]["application/json"]["schema"]
        check = self.validator(schema)
        stored = {
            "id": "3f2a9c1b7e",
            "label": "Open tickets",
            "query": {"search": "", "sort": "name", "direction": "asc", "filter": "status", "value": "Open"},
        }
        self.assertTrue(check.is_valid({"message": {"views": [stored]}}))
        partial = {**stored, "query": {"filter": "status"}}
        self.assertFalse(check.is_valid({"message": {"views": [partial]}}))


if __name__ == "__main__":
    unittest.main()
