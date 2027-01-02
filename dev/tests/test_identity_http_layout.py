# SPDX-License-Identifier: MIT
"""The Press identity HTTP suite stays split by responsibility (SIZE-CC-27, CC-P519).

`apps/press_tr/tests/run.sh` discovers `IdentityHttpTest` from
`apps/press_tr/tests/test_identity_http.py`, while `measure_anonymization.py` and
`test_cc_p184.py` import its class, routes and request methods directly.
These checks run in an isolated `size_cc_27` module sandbox without a Frappe site.
"""

import ast
import importlib
import json
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PRESS_PACKAGE = ROOT / "apps" / "press_tr" / "press_tr"
TESTS_DIR = ROOT / "apps" / "press_tr" / "tests"
SUITE_PATH = TESTS_DIR / "test_identity_http.py"
BASELINE_PATH = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
MAX_LINES = 999

PUBLIC_CONSTANTS = (
    "ACCOUNT_ROUTE",
    "DELETION_ROUTE",
    "IDENTITY_INVENTORY_ROUTE",
    "ISSUER",
    "KID",
    "RECOVERY_RESOURCE",
    "RECOVERY_ROUTE",
)

OWN_AND_EXTRACTED_TESTS = frozenset({
    "test_account_deletion_requires_reauthentication",
    "test_account_deletion_timeout_refresh_and_retry",
    "test_account_deletion_waits_for_slow_service_and_sends_only_verified_identity",
    "test_anonymize_rejects_extra_fields",
    "test_anonymize_requires_identity_sync_token",
    "test_anonymize_unknown_identity_is_a_noop",
    "test_anonymize_user_preserves_linked_records_on_retry",
    "test_bulk_remove_disables_owner_and_preserves_team_ownership",
    "test_callback_and_backchannel_logout",
    "test_callback_validates_nonce_and_audience",
    "test_disabling_linked_user_revokes_api_key",
    "test_ensure_team_adds_member_when_recorded_owner_is_disabled",
    "test_first_binding_requires_verified_email_and_rejects_conflicts",
    "test_guest_recovery_request_is_open_rate_limited_and_answers_the_same",
    "test_list_identities_default_page_is_bounded_at_500",
    "test_list_identities_rejects_untrusted_callers_and_parameters",
    "test_list_identities_returns_only_current_issuer_and_public_row_fields",
    "test_logout_token_requires_events_and_accepts_both_selectors",
    "test_only_rejected_logout_tokens_reach_rate_limit",
    "test_pending_trial_returns_to_the_trial_start_page",
    "test_press_guest_post_respects_frappe_request_body_limit",
    "test_press_website_user_cannot_open_frappe_desk",
    "test_reauthentication_links_the_new_keycloak_session",
    "test_recovery_decision_compares_dates_by_value",
    "test_rejects_expired_and_unsigned_service_tokens",
    "test_remove_all_organizations_keeps_the_personal_team",
    "test_remove_team_member_requires_exactly_one_selector",
    "test_service_rejects_wrong_credentials",
    "test_signed_in_user_cannot_call_local_login_or_team_invitation",
    "test_system_user_email_is_not_bound",
    "test_team_and_membership_requests_are_repeatable",
    "test_trial_owner_gets_one_team_in_either_order",
    "test_verified_service_request_with_guest_cookie",
})

OWN_AND_EXTRACTED_SUPPORT = frozenset({
    "call",
    "collect_identity_pages",
    "customer_headers",
    "identity_inventory",
    "open_recovery_reviews",
    "owned_teams",
    "post_logout",
    "reauthenticate_deletion",
    "recovery_reviewer",
    "request_recovery",
    "run_short_jobs",
    "setUpClass",
    "sign_in",
    "start_login",
    "token",
})


def count_lines(path):
    content = path.read_bytes()
    return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


def parse_tree(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def find_class(tree, name):
    return next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)


def class_methods(node):
    return [member.name for member in node.body if isinstance(member, ast.FunctionDef)]


def local_suite_parts():
    """Return `(path, class_node)` for `IdentityHttpTest` and each local mixin in `apps/press_tr/tests`."""
    tree = parse_tree(SUITE_PATH)
    suite_node = find_class(tree, "IdentityHttpTest")
    imported_modules = {
        alias.asname or alias.name: node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module
        for alias in node.names
    }
    parts = [(SUITE_PATH, suite_node)]
    for base in suite_node.bases:
        if isinstance(base, ast.Name) and base.id in imported_modules:
            module_name = imported_modules[base.id]
            candidate = TESTS_DIR / f"{module_name}.py"
            if candidate.is_file() and base.id != "PressHttpClient":
                parts.append((candidate, find_class(parse_tree(candidate), base.id)))
    return parts


@contextmanager
def isolated_size_cc_27_sandbox():
    """Provide isolated `size_cc_27` stubs so `test_identity_http` loads without a live bench."""
    asymmetric_stub = ModuleType("cryptography.hazmat.primitives.asymmetric")
    asymmetric_stub.rsa = ModuleType("size_cc_27_rsa")
    stubs = {
        "frappe": ModuleType("frappe"),
        "jwt": ModuleType("jwt"),
        "cryptography": ModuleType("cryptography"),
        "cryptography.hazmat": ModuleType("cryptography.hazmat"),
        "cryptography.hazmat.primitives": ModuleType("cryptography.hazmat.primitives"),
        "cryptography.hazmat.primitives.asymmetric": asymmetric_stub,
    }
    for package_name, folder in (
        ("press_tr", PRESS_PACKAGE),
        ("press_tr.api", PRESS_PACKAGE / "api"),
        ("press_tr.mcp", PRESS_PACKAGE / "mcp"),
    ):
        package_stub = ModuleType(package_name)
        package_stub.__path__ = [str(folder)]
        stubs[package_name] = package_stub

    previous_path = list(sys.path)
    with patch.dict(sys.modules, stubs):
        for cached_name in list(sys.modules):
            if cached_name == "test_identity_http" or cached_name.endswith("_tests"):
                sys.modules.pop(cached_name, None)
        sys.path.insert(0, str(TESTS_DIR))
        try:
            yield
        finally:
            sys.path[:] = previous_path


class IdentityHttpLayoutTests(unittest.TestCase):
    def test_suite_and_responsibility_parts_stay_within_line_limit(self):
        parts = local_suite_parts()
        for path, class_node in parts:
            relative = path.relative_to(ROOT).as_posix()
            with self.subTest(path=relative, class_name=class_node.name):
                self.assertLessEqual(count_lines(path), MAX_LINES)
        # Responsibility mixins beyond TeamMembershipTests keep the suite modular.
        self.assertGreaterEqual(len(parts), 5)
        baseline_files = json.loads(BASELINE_PATH.read_text(encoding="utf-8")).get("files", {})
        self.assertNotIn("apps/press_tr/tests/test_identity_http.py", baseline_files)

    def test_split_preserves_every_method_without_duplicates(self):
        parts = local_suite_parts()
        seen = {}
        own_and_extracted = set()
        for path, class_node in parts:
            if path != SUITE_PATH:
                self.assertFalse(
                    path.name.startswith("test_"),
                    f"{path.name} would be discovered separately by unittest discover",
                )
            for method_name in class_methods(class_node):
                self.assertNotIn(
                    method_name,
                    seen,
                    f"{method_name} is defined in both {seen.get(method_name)} and {path.name}",
                )
                seen[method_name] = path.name
                if path.name != "team_membership_tests.py":
                    own_and_extracted.add(method_name)

        defined_tests = {name for name in own_and_extracted if name.startswith("test_")}
        defined_support = {name for name in own_and_extracted if not name.startswith("test_")}
        self.assertEqual(defined_tests, OWN_AND_EXTRACTED_TESTS)
        self.assertEqual(defined_support, OWN_AND_EXTRACTED_SUPPORT)

    def test_runtime_discovery_and_public_exports_stay_unchanged(self):
        parts = local_suite_parts()
        with isolated_size_cc_27_sandbox():
            suite_module = importlib.import_module("test_identity_http")
            for constant_name in PUBLIC_CONSTANTS:
                with self.subTest(constant=constant_name):
                    self.assertTrue(getattr(suite_module, constant_name))

            suite_class = suite_module.IdentityHttpTest
            self.assertTrue(issubclass(suite_class, unittest.TestCase))
            self.assertEqual(suite_class.token_issuer, suite_module.ISSUER)

            # Callers in measure_anonymization.py and test_cc_p184.py access these directly.
            self.assertTrue(callable(suite_class.setUpClass.__func__))
            for attribute_name in (
                "token",
                "call",
                "identity_inventory",
                "sign_in",
                "customer_headers",
                "post_logout",
                "test_anonymize_user_preserves_linked_records_on_retry",
            ):
                with self.subTest(attribute=attribute_name):
                    self.assertTrue(callable(getattr(suite_class, attribute_name)))

            loader = unittest.defaultTestLoader
            discovered = loader.loadTestsFromModule(suite_module)
            case_names = loader.getTestCaseNames(suite_class)
            self.assertEqual(discovered.countTestCases(), len(case_names))
            self.assertEqual(len(case_names), len(set(case_names)))
            self.assertTrue(OWN_AND_EXTRACTED_TESTS.issubset(set(case_names)))
            self.assertGreaterEqual(len(case_names), 169)

            for mixin_path, class_node in parts[1:]:
                mixin_module = importlib.import_module(mixin_path.stem)
                mixin_class = getattr(mixin_module, class_node.name)
                self.assertFalse(issubclass(mixin_class, unittest.TestCase))
                self.assertEqual(loader.loadTestsFromModule(mixin_module).countTestCases(), 0)


if __name__ == "__main__":
    unittest.main()
