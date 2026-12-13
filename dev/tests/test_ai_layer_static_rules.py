# SPDX-License-Identifier: MIT
"""G-85: static rules of the AI layer, checked by reading files, without a site.

The site test `apps/platform_core/platform_core/ai/tests/test_registry.py` holds the same rules.
CI does not run site tests, so the file scans run here too.
"""

import ast
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = ROOT / "apps" / "platform_core" / "platform_core"
LAYER = APP_ROOT / "ai"
SITE_TEST = LAYER / "tests" / "test_registry.py"
# Each pattern is forbidden in the layer. The file names next to it are the reviewed exceptions.
BYPASS_RULES = {
    r"ignore_permissions": {"store.py"},
    r"frappe\.get_all\(|frappe\.db\.get_all\(": {"store.py"},
    r"frappe\.db\.sql": set(),
    r"frappe\.qb\b": {"agent_token.py", "store.py"},
    r"frappe\.db\.(get_value|set_value|exists|delete)\(": {"store.py"},
    r"\b(eval|exec)\(|subprocess|os\.system|safe_exec|run_server_script": set(),
    r"frappe\.get_attr\(": {"registry.py"},
}
# Modules of the app that the layer may import.
ALLOWED_IMPORTS = {"ai", "model_gateway", "access", "api", "identity", "privacy"}
# Files outside the layer that may name it. The reasons are in the site test.
LAYER_CALLERS = {"ai.py", "test_ai.py", "app_modules.py", "test_app_modules.py"}
LAYER_NAMED_AS_TEXT = {
    "hooks.py",
    "test_shell_hooks.py",
    "test_ai_retention_entries.py",
    "test_guest_probe.py",
}


def python_files(folder, *, tests):
    for path in sorted(folder.rglob("*.py")):
        if tests or "tests" not in path.relative_to(folder).parts:
            yield path


def provider_libraries():
    """Read the library list from the site test, so the names stay in one file."""
    for node in ast.parse(SITE_TEST.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "PROVIDER_LIBRARIES":
            return ast.literal_eval(node.value)
    raise AssertionError("PROVIDER_LIBRARIES is missing in the site test")


def load_policy():
    """Load the real policy module by path. It imports the framework only inside functions."""
    spec = importlib.util.spec_from_file_location("ai_static_rules.policy", LAYER / "policy.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    return policy


class ProviderLibraryTests(unittest.TestCase):
    def test_no_file_of_the_app_imports_a_model_provider_library(self):
        libraries = provider_libraries()
        pattern = re.compile(rf"^\s*(?:import|from)\s+(?:{libraries})\b", re.MULTILINE)
        offenders = [
            str(path.relative_to(ROOT))
            for path in python_files(APP_ROOT, tests=True)
            if pattern.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [])

    def test_the_app_declares_no_model_provider_library(self):
        libraries = provider_libraries()
        pyproject = (APP_ROOT.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(rf'"\s*(?:{libraries})\s*[~=<>!"\[]', pyproject), [])


class PermissionBypassTests(unittest.TestCase):
    def test_layer_code_does_not_bypass_permissions(self):
        offenders = []
        for path in python_files(LAYER, tests=False):
            text = path.read_text(encoding="utf-8")
            for pattern, reviewed in BYPASS_RULES.items():
                if re.search(pattern, text) and path.name not in reviewed:
                    offenders.append(f"{path.name}: {pattern}")
        self.assertEqual(offenders, [])

    def test_every_reviewed_exception_still_exists(self):
        present = {path.name for path in python_files(LAYER, tests=False)}
        reviewed = set().union(*BYPASS_RULES.values())
        self.assertEqual(reviewed - present, set())


class ModuleBoundaryTests(unittest.TestCase):
    imports = re.compile(r"^\s*(?:from|import)\s+platform_core\.(\w+)", re.MULTILINE)

    def test_layer_imports_only_the_allowed_modules(self):
        outward = {
            f"{path.name}: {module}"
            for path in [*python_files(LAYER, tests=True), APP_ROOT / "api" / "ai.py"]
            for module in self.imports.findall(path.read_text(encoding="utf-8"))
            if module not in ALLOWED_IMPORTS
        }
        self.assertEqual(outward, set())

    def test_only_the_reviewed_files_outside_the_layer_name_it(self):
        inward = [
            str(path.relative_to(ROOT))
            for path in python_files(APP_ROOT, tests=True)
            if LAYER not in path.parents
            and not (path.parent == APP_ROOT / "api" and path.name in LAYER_CALLERS)
            and path.name not in LAYER_NAMED_AS_TEXT
            and re.search(r"platform_core\.ai|from platform_core import ai", path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(inward, [])


class SecretFieldNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = load_policy()

    def test_field_names_with_a_guarded_word_are_secret(self):
        for fieldname in ("api_key", "client_secret", "session_token", "otp", "smtp_password", "sid"):
            with self.subTest(fieldname=fieldname):
                self.assertTrue(self.policy.is_secret_fieldname(fieldname))

    def test_a_guarded_word_inside_a_longer_word_is_not_secret(self):
        for fieldname in ("keyboard_layout", "tokenizer", "customer_name", "saltwater", "considered"):
            with self.subTest(fieldname=fieldname):
                self.assertFalse(self.policy.is_secret_fieldname(fieldname))

    def test_missing_field_name_is_not_secret(self):
        self.assertFalse(self.policy.is_secret_fieldname(None))
        self.assertFalse(self.policy.is_secret_fieldname(""))


if __name__ == "__main__":
    unittest.main()
