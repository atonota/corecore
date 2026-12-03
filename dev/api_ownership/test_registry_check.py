"""Regression tests for the API ownership check (G-126).

Run: python3 -I -m unittest discover -s dev/api_ownership
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent

sys.path.insert(0, str(Path(__file__).resolve().parent))

from registry_check import check  # noqa: E402

ENDPOINT = {
    "endpoint": "demo.api.begin",
    "app": "demo",
    "file": "apps/demo/demo/api/__init__.py",
    "owner_team": "demo-team",
    "status": "new-custom",
    "version": "0.1.0",
    "methods": ["POST"],
    "access": "authenticated",
}
SOURCE = """
import frappe

@frappe.whitelist(methods=["POST"])
def begin():
    return "ok"
"""


class ApiOwnershipCheckTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.backend = Path(directory.name)
        self.write("apps/demo/demo/api/__init__.py", SOURCE)

    def write(self, relative_path, source):
        path = self.backend / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source), encoding="utf-8")

    def registry(self, endpoints, overrides=()):
        self.write(
            "contracts/api-ownership.json",
            json.dumps({"schema": 1, "endpoints": list(endpoints), "overrides": list(overrides)}),
        )

    def assert_fails(self, needle):
        errors = check(self.backend)
        self.assertTrue(any(needle in error for error in errors), errors)

    def test_complete_registry_passes(self):
        self.registry([ENDPOINT])
        self.assertEqual(check(self.backend), [])

    def test_methods_must_list_each_method_separately(self):
        self.write(ENDPOINT["file"], SOURCE.replace('["POST"]', '["GET", "POST"]'))
        self.registry([{**ENDPOINT, "methods": ["GET", "POST"]}])
        self.assertEqual(check(self.backend), [])
        for methods in (["GET, POST"], "GET, POST"):
            with self.subTest(methods=methods):
                self.registry([{**ENDPOINT, "methods": methods}])
                self.assert_fails("demo.api.begin: methods")

    def test_missing_registry_fails(self):
        self.assert_fails("contracts/api-ownership.json")

    def test_endpoint_without_owner_team_fails(self):
        self.registry([{**ENDPOINT, "owner_team": ""}])
        self.assert_fails("demo.api.begin: owner_team")

    def test_endpoint_without_version_fails(self):
        record = dict(ENDPOINT)
        del record["version"]
        self.registry([record])
        self.assert_fails("demo.api.begin: version")

    def test_new_endpoint_missing_from_registry_fails(self):
        self.registry([ENDPOINT])
        self.write(
            "apps/demo/demo/api/extra.py",
            """
            import frappe

            @frappe.whitelist(methods=["GET"])
            def added():
                return "ok"
            """,
        )
        self.assert_fails("demo.api.extra.added is not in the API ownership registry")

    def test_endpoint_with_frappe_imported_inside_a_block_fails(self):
        sources = {
            "try": """
            try:
                import frappe
            except ImportError:
                frappe = None

            @frappe.whitelist()
            def added():
                return "ok"
            """,
            "if": """
            import sys

            if sys:
                import frappe as fr

            @fr.whitelist()
            def added():
                return "ok"
            """,
            "try_from": """
            try:
                from frappe import whitelist
            except ImportError:
                whitelist = None

            @whitelist()
            def added():
                return "ok"
            """,
        }
        for name, source in sources.items():
            with self.subTest(block=name):
                self.registry([ENDPOINT])
                self.write(f"apps/demo/demo/api/block_{name}.py", source)
                self.assert_fails(f"demo.api.block_{name}.added is not in the API ownership registry")
                (self.backend / f"apps/demo/demo/api/block_{name}.py").unlink()

    def test_endpoint_with_frappe_submodule_import_fails(self):
        sources = {
            "plain": """
            import frappe.sessions

            @frappe.whitelist()
            def added():
                return "ok"
            """,
            "list": """
            import json, frappe.utils

            @frappe.whitelist()
            def added():
                return json.dumps(frappe.utils.now())
            """,
            "block": """
            try:
                import frappe.sessions
            except ImportError:
                frappe = None

            @frappe.whitelist()
            def added():
                return "ok"
            """,
        }
        for name, source in sources.items():
            with self.subTest(form=name):
                self.registry([ENDPOINT])
                self.write(f"apps/demo/demo/api/sub_{name}.py", source)
                self.assert_fails(f"demo.api.sub_{name}.added is not in the API ownership registry")
                (self.backend / f"apps/demo/demo/api/sub_{name}.py").unlink()

    def test_submodule_import_with_alias_does_not_bind_frappe(self):
        self.registry([ENDPOINT])
        self.write(
            "apps/demo/demo/api/alias.py",
            """
            import frappe.sessions as sessions

            @sessions.whitelist()
            def helper():
                return "ok"
            """,
        )
        self.assertEqual(check(self.backend), [])

    def test_record_without_endpoint_in_code_fails(self):
        self.registry([ENDPOINT, {**ENDPOINT, "endpoint": "demo.api.removed"}])
        self.assert_fails("demo.api.removed is registered but not whitelisted")

    def test_duplicate_record_fails(self):
        self.registry([ENDPOINT, ENDPOINT])
        self.assert_fails("demo.api.begin is registered twice")

    def test_unknown_status_fails(self):
        self.registry([{**ENDPOINT, "status": "maybe"}])
        self.assert_fails("demo.api.begin: status")

    def test_wrong_file_fails(self):
        self.registry([{**ENDPOINT, "file": "apps/demo/demo/api/other.py"}])
        self.assert_fails("demo.api.begin: file")

    def test_methods_and_access_follow_the_code(self):
        self.registry([{**ENDPOINT, "methods": ["GET"], "access": "guest"}])
        self.assert_fails("demo.api.begin: methods")
        self.assert_fails("demo.api.begin: access")

    def test_override_must_be_registered_with_owner(self):
        self.write(
            "apps/demo/demo/hooks.py",
            'override_whitelisted_methods = {"frappe.core.sign_up": "demo.api.begin"}\n',
        )
        self.registry([ENDPOINT])
        self.assert_fails("frappe.core.sign_up is not in the API ownership registry")

        override = {
            "endpoint": "frappe.core.sign_up",
            "target": "demo.api.begin",
            "app": "demo",
            "owner_team": "demo-team",
            "status": "upstream-patch",
            "version": "0.1.0",
        }
        self.registry([ENDPOINT], [override])
        self.assertEqual(check(self.backend), [])

        self.registry([ENDPOINT], [{**override, "target": "demo.api.other"}])
        self.assert_fails("frappe.core.sign_up: target")

    def test_two_apps_overriding_one_endpoint_fails(self):
        self.write(
            "apps/app_a/app_a/hooks.py",
            'override_whitelisted_methods = {"frappe.client.get": "app_a.api.hidden"}\n',
        )
        self.write(
            "apps/app_b/app_b/hooks.py",
            'override_whitelisted_methods = {"frappe.client.get": "app_b.api.registered"}\n',
        )
        override = {
            "endpoint": "frappe.client.get",
            "target": "app_b.api.registered",
            "app": "app_b",
            "owner_team": "demo-team",
            "status": "upstream-patch",
            "version": "0.1.0",
        }
        self.registry([ENDPOINT], [override])
        self.assert_fails("frappe.client.get is overridden by more than one app: app_a, app_b")

    def test_annotated_override_is_found(self):
        self.write(
            "apps/demo/demo/hooks.py",
            'override_whitelisted_methods: dict[str, str] = {"frappe.core.sign_up": "demo.api.begin"}\n',
        )
        self.registry([ENDPOINT])
        self.assert_fails("frappe.core.sign_up is not in the API ownership registry")

    def test_override_added_by_key_is_found(self):
        self.write(
            "apps/demo/demo/hooks.py",
            """
            override_whitelisted_methods = {}
            override_whitelisted_methods["frappe.core.sign_up"] = "demo.api.begin"
            """,
        )
        self.registry([ENDPOINT])
        self.assert_fails("frappe.core.sign_up is not in the API ownership registry")

    def test_unreadable_override_forms_fail(self):
        unreadable_sources = (
            'override_whitelisted_methods = dict([("frappe.core.sign_up", "demo.api.begin")])\n',
            "override_whitelisted_methods = {}\noverride_whitelisted_methods.update(extra)\n",
            'override_whitelisted_methods = {"frappe.core.sign_up": target_name}\n',
            "override_whitelisted_methods = {**extra}\n",
            'if True:\n    override_whitelisted_methods = {"frappe.core.sign_up": "demo.api.begin"}\n',
        )
        self.registry([ENDPOINT])
        for source in unreadable_sources:
            with self.subTest(source=source):
                self.write("apps/demo/demo/hooks.py", source)
                self.assert_fails("apps/demo/demo/hooks.py: override_whitelisted_methods cannot be read")

    def test_hook_brought_in_without_assignment_fails(self):
        hidden_sources = (
            "from .settings import override_whitelisted_methods\n",
            "from .settings import overrides as override_whitelisted_methods\n",
            "from .settings import *\n",
            'globals()["override_whitelisted_methods"] = {"frappe.core.sign_up": "demo.api.begin"}\n',
            'import sys\nsetattr(sys.modules[__name__], "override_whitelisted_methods", {})\n',
            "def override_whitelisted_methods():\n    return {}\n",
        )
        self.registry([ENDPOINT])
        for source in hidden_sources:
            with self.subTest(source=source):
                self.write("apps/demo/demo/hooks.py", source)
                self.assert_fails("hooks.py: override_whitelisted_methods cannot be read on line")

    def test_hook_name_in_comments_and_docstrings_passes(self):
        self.write(
            "apps/demo/demo/hooks.py",
            '''
            """The overrides live in override_whitelisted_methods below."""
            # override_whitelisted_methods = {"frappe.core.sign_up": "demo.api.begin"}
            from .settings import other_hook
            ''',
        )
        self.registry([ENDPOINT])
        self.assertEqual(check(self.backend), [])

    def test_import_inside_a_function_stays_in_that_function(self):
        self.write(
            "apps/demo/demo/api/local.py",
            """
            from .tools import whitelist

            def helper():
                from frappe import whitelist
                return whitelist

            @whitelist
            def plain():
                return "not an endpoint"
            """,
        )
        self.registry([ENDPOINT])
        self.assertEqual(check(self.backend), [])

    def test_import_inside_a_class_counts_for_that_class(self):
        self.write(
            "apps/demo/demo/api/scoped.py",
            """
            from .tools import whitelist

            class Api:
                from frappe import whitelist

                @whitelist()
                def inside(self):
                    return "endpoint"

            @whitelist
            def outside():
                return "not an endpoint"
            """,
        )
        self.registry([ENDPOINT])
        errors = check(self.backend)
        self.assertTrue(
            any("demo.api.scoped.Api.inside is not in the API ownership registry" in e for e in errors),
            errors,
        )
        self.assertFalse(any("demo.api.scoped.outside" in e for e in errors), errors)

    def test_methods_that_are_not_text_fail_with_the_endpoint_name(self):
        for methods in ([None], [1], ["POST", None]):
            with self.subTest(methods=methods):
                self.registry([{**ENDPOINT, "methods": methods}])
                self.assert_fails("demo.api.begin: methods")

    def test_test_files_are_not_endpoints(self):
        self.write("apps/demo/demo/api/test_extra.py", SOURCE)
        self.registry([ENDPOINT])
        self.assertEqual(check(self.backend), [])


if __name__ == "__main__":
    unittest.main()


class TrialFailureTests(unittest.TestCase):
    def test_trial_failure_shows_ci_turns_red(self):
        self.fail("AJA-6753 trial: this commit is reverted before merge")
