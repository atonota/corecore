"""The tour contract accepts what the server accepts (G-139, `platform_core.api.tour`)."""

import unittest
from pathlib import Path

try:
    import jsonschema
    import yaml
except ImportError:  # The schema tests need the packages of `requirements-openapi-tests.txt`.
    jsonschema = yaml = None

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts" / "platform_core-tour.openapi.yaml"
SAVE = "/platform_core.api.tour.save_tour_progress"


def progress(**changes):
    body = {
        "tour_id": "leave-application",
        "version": 2,
        "status": "active",
        "current_step": "dates",
        "seen_steps": ["intro"],
    }
    body.update(changes)
    return body


@unittest.skipUnless(jsonschema and yaml, "jsonschema and PyYAML are not installed")
class SaveTourProgressSchemaTests(unittest.TestCase):
    def setUp(self):
        contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        schema = contract["paths"][SAVE]["post"]["requestBody"]["content"]["application/json"]["schema"]
        # The schema points to shared parts of the contract.
        whole = {**schema, "components": contract["components"]}
        self.validator = jsonschema.Draft202012Validator(whole)

    def test_schema_accepts_a_save_without_restart(self):
        self.assertTrue(self.validator.is_valid(progress()))
        self.assertTrue(self.validator.is_valid(progress(current_step=None)))

    def test_schema_accepts_restart(self):
        for restart in (True, False):
            with self.subTest(restart=restart):
                self.assertTrue(self.validator.is_valid(progress(restart=restart)))

    def test_schema_refuses_what_the_server_refuses(self):
        missing_step = progress()
        del missing_step["current_step"]
        cases = [progress(user="someone@example.test"), progress(restart="yes"), missing_step]
        for body in cases:
            with self.subTest(body=body):
                self.assertFalse(self.validator.is_valid(body))


if __name__ == "__main__":
    unittest.main()
