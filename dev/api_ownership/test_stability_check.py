# SPDX-License-Identifier: MIT
"""Regression tests for the stable API contract check (G-173).

Run: python3 -I -m unittest discover -s dev/api_ownership
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stability_check import (  # noqa: E402
    RUNTIME_FILE,
    check,
    current_signatures,
    incompatibilities,
    runtime_deprecations,
)

FILE = "apps/demo/demo/api/__init__.py"
SOURCE = """
import frappe

@frappe.whitelist(methods=["POST"])
def begin(name, note=None):
    return "ok"

@frappe.whitelist(methods=["GET"])
def peek():
    return "ok"
"""
SIGNATURE = {
    "params": [{"name": "name", "required": True}, {"name": "note", "required": False}],
    "var_keyword": False,
    "methods": ["POST"],
    "access": "authenticated",
}


def record(endpoint, version="1.0.0", stability="stable", methods=("POST",)):
    entry = {
        "endpoint": endpoint,
        "app": "demo",
        "file": FILE,
        "owner_team": "demo-team",
        "status": "new-custom",
        "version": version,
        "methods": list(methods),
        "access": "authenticated",
    }
    if stability is not None:
        entry["stability"] = stability
    return entry


class StabilityCheckTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backend = Path(directory.name)
        self.write(FILE, SOURCE)
        self.write("docs/api-changelog.md", "# API changes\n")
        self.peek = record("demo.api.peek", version="0.1.0", stability="experimental", methods=("GET",))

    def write(self, relative_path, text):
        path = self.backend / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(text), encoding="utf-8")

    def setup_contract(self, endpoints, history, runtime=None):
        self.write(
            "contracts/api-ownership.json",
            json.dumps({"schema": 1, "endpoints": [*endpoints, self.peek], "overrides": []}),
        )
        self.write("contracts/api-stability.json", json.dumps({"schema": 1, "endpoints": history}))
        self.write(RUNTIME_FILE, json.dumps(runtime or {}))

    def assert_fails(self, needle):
        errors = check(self.backend)
        self.assertTrue(any(needle in error for error in errors), errors)

    def test_signature_comes_from_the_code(self):
        self.setup_contract([record("demo.api.begin")], {})
        signatures = current_signatures(self.backend)
        self.assertEqual(signatures["demo.api.begin"], SIGNATURE)

    def test_matching_stable_contract_passes(self):
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}]}}
        self.setup_contract([record("demo.api.begin")], history)
        self.assertEqual(check(self.backend), [])

    def test_missing_stability_means_experimental(self):
        self.setup_contract([record("demo.api.begin", version="0.1.0", stability=None)], {})
        self.assertEqual(check(self.backend), [])

    def test_unknown_stability_fails(self):
        self.setup_contract([record("demo.api.begin", stability="beta")], {})
        self.assert_fails("demo.api.begin: stability must be one of stable, experimental")

    def test_stable_endpoint_needs_major_version_one(self):
        history = {"demo.api.begin": {"history": [{"version": "0.2.0", "signature": SIGNATURE}]}}
        self.setup_contract([record("demo.api.begin", version="0.2.0")], history)
        self.assert_fails("demo.api.begin: a stable endpoint needs version 1.0.0 or higher")

    def test_stable_endpoint_without_contract_fails(self):
        self.setup_contract([record("demo.api.begin")], {})
        self.assert_fails("demo.api.begin is stable but has no signature in contracts/api-stability.json")

    def test_contract_for_experimental_endpoint_fails(self):
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}]}}
        self.setup_contract([record("demo.api.begin", stability="experimental")], history)
        self.assert_fails("demo.api.begin has a stable contract but is not stable in the registry")

    def test_changed_code_without_new_contract_entry_fails(self):
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}]}}
        self.setup_contract([record("demo.api.begin")], history)
        self.write(FILE, SOURCE.replace("def begin(name, note=None)", "def begin(name, note=None, tag=None)"))
        self.assert_fails("demo.api.begin: the code signature differs from the last contract entry")

    def test_registry_version_must_match_last_contract_entry(self):
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}]}}
        self.setup_contract([record("demo.api.begin", version="1.1.0")], history)
        self.assert_fails("demo.api.begin: version is 1.1.0 in the registry but 1.0.0 in the last contract entry")

    def test_compatible_change_with_minor_bump_passes(self):
        newer = {**SIGNATURE, "params": [*SIGNATURE["params"], {"name": "tag", "required": False}]}
        history = {
            "demo.api.begin": {
                "history": [
                    {"version": "1.0.0", "signature": SIGNATURE},
                    {"version": "1.1.0", "signature": newer},
                ]
            }
        }
        self.write(FILE, SOURCE.replace("def begin(name, note=None)", "def begin(name, note=None, tag=None)"))
        self.setup_contract([record("demo.api.begin", version="1.1.0")], history)
        self.assertEqual(check(self.backend), [])

    def test_incompatible_change_without_major_bump_fails(self):
        newer = {**SIGNATURE, "params": [{"name": "name", "required": True}]}
        history = {
            "demo.api.begin": {
                "history": [
                    {"version": "1.0.0", "signature": SIGNATURE},
                    {"version": "1.1.0", "signature": newer},
                ]
            }
        }
        self.write(FILE, SOURCE.replace("def begin(name, note=None)", "def begin(name)"))
        self.setup_contract([record("demo.api.begin", version="1.1.0")], history)
        self.assert_fails("demo.api.begin 1.1.0 breaks 1.0.0 without a major version: parameter note was removed")

    def test_incompatible_change_with_major_bump_passes(self):
        newer = {**SIGNATURE, "params": [{"name": "name", "required": True}]}
        history = {
            "demo.api.begin": {
                "history": [
                    {"version": "1.0.0", "signature": SIGNATURE},
                    {"version": "2.0.0", "signature": newer},
                ]
            }
        }
        self.write(FILE, SOURCE.replace("def begin(name, note=None)", "def begin(name)"))
        self.setup_contract([record("demo.api.begin", version="2.0.0")], history)
        self.assertEqual(check(self.backend), [])

    def test_versions_must_grow(self):
        history = {
            "demo.api.begin": {
                "history": [
                    {"version": "1.1.0", "signature": SIGNATURE},
                    {"version": "1.0.0", "signature": SIGNATURE},
                ]
            }
        }
        self.setup_contract([record("demo.api.begin")], history)
        self.assert_fails("demo.api.begin: contract version 1.0.0 must be higher than 1.1.0")

    def test_incompatibility_rules(self):
        cases = {
            "a new required parameter": (
                {**SIGNATURE, "params": [*SIGNATURE["params"], {"name": "tag", "required": True}]},
                "parameter tag is new and required",
            ),
            "an optional parameter becomes required": (
                {**SIGNATURE, "params": [{"name": "name", "required": True}, {"name": "note", "required": True}]},
                "parameter note became required",
            ),
            "a method is removed": ({**SIGNATURE, "methods": ["GET"]}, "method POST was removed"),
            "guest access is removed": (
                {**SIGNATURE, "access": "authenticated"},
                "access changed from guest to authenticated",
            ),
            "extra keyword arguments are no longer accepted": (
                {**SIGNATURE, "var_keyword": False},
                "extra keyword arguments are no longer accepted",
            ),
        }
        older_by_case = {
            "guest access is removed": {**SIGNATURE, "access": "guest"},
            "extra keyword arguments are no longer accepted": {**SIGNATURE, "var_keyword": True},
        }
        for case, (newer, reason) in cases.items():
            with self.subTest(case=case):
                older = older_by_case.get(case, SIGNATURE)
                self.assertIn(reason, incompatibilities(older, newer))

    def test_compatible_changes_have_no_incompatibility(self):
        newer = {
            **SIGNATURE,
            "params": [{"name": "name", "required": False}, {"name": "note", "required": False}],
            "methods": ["GET", "POST"],
            "var_keyword": True,
        }
        self.assertEqual(incompatibilities(SIGNATURE, newer), [])

    def test_removing_a_stable_endpoint_needs_deprecation_and_major_bump(self):
        self.write(FILE, SOURCE.split("@frappe.whitelist(methods=[\"POST\"])")[0] + SOURCE.split("return \"ok\"", 1)[1])
        removed = {"version": "2.0.0", "removed": True}
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}, removed]}}
        self.setup_contract([], history)
        self.assert_fails("demo.api.begin was removed without a deprecation notice")

        deprecated = {
            "since": "1.0.0",
            "date": "2026-12-22",
            "removal": "2.0.0",
            "replacement": "demo.api.peek",
        }
        history["demo.api.begin"]["deprecated"] = deprecated
        self.setup_contract([], history)
        self.assertEqual(check(self.backend), [])

        history["demo.api.begin"]["history"][1] = {"version": "1.1.0", "removed": True}
        self.setup_contract([], history)
        self.assert_fails("demo.api.begin 1.1.0 breaks 1.0.0 without a major version: the endpoint was removed")

    def test_stable_endpoint_missing_from_registry_needs_removal_entry(self):
        history = {"demo.api.begin": {"history": [{"version": "1.0.0", "signature": SIGNATURE}]}}
        self.setup_contract([], history)
        self.assert_fails("demo.api.begin has a stable contract but is not stable in the registry")

    def deprecated_history(self, **overrides):
        deprecated = {
            "since": "1.1.0",
            "date": "2026-12-22",
            "removal": "2.0.0",
            "replacement": "demo.api.peek",
            **overrides,
        }
        return {
            "demo.api.begin": {
                "history": [
                    {"version": "1.0.0", "signature": SIGNATURE},
                    {"version": "1.1.0", "signature": SIGNATURE},
                ],
                "deprecated": deprecated,
            }
        }

    def test_deprecation_must_be_in_the_changelog_and_runtime(self):
        history = self.deprecated_history()
        self.setup_contract([record("demo.api.begin", version="1.1.0")], history)
        self.assert_fails("demo.api.begin is deprecated but docs/api-changelog.md does not name it")
        self.assert_fails(f"{RUNTIME_FILE} must equal the deprecations in contracts/api-stability.json")

        self.write("docs/api-changelog.md", "# API changes\n\n- `demo.api.begin` removal 2.0.0\n")
        self.write(RUNTIME_FILE, json.dumps(runtime_deprecations(history)))
        self.assertEqual(check(self.backend), [])

    def test_runtime_file_lists_active_deprecations(self):
        history = self.deprecated_history()
        self.assertEqual(
            runtime_deprecations(history),
            {
                "demo.api.begin": {
                    "since": "1.1.0",
                    "date": "2026-12-22",
                    "removal": "2.0.0",
                    "replacement": "demo.api.peek",
                }
            },
        )
        history["demo.api.begin"]["history"].append({"version": "2.0.0", "removed": True})
        self.assertEqual(runtime_deprecations(history), {})

    def test_deprecation_removal_needs_a_later_major_version(self):
        self.setup_contract([record("demo.api.begin", version="1.1.0")], self.deprecated_history(removal="1.2.0"))
        self.assert_fails("demo.api.begin: removal version 1.2.0 must be a higher major version than 1.1.0")

    def test_deprecation_needs_a_date(self):
        self.setup_contract([record("demo.api.begin", version="1.1.0")], self.deprecated_history(date="22.12.2026"))
        self.assert_fails("demo.api.begin: deprecation date must look like 2026-12-22")

    def test_missing_contract_file_fails(self):
        self.setup_contract([], {})
        (self.backend / "contracts/api-stability.json").unlink()
        self.assert_fails("contracts/api-stability.json is missing")


if __name__ == "__main__":
    unittest.main()
