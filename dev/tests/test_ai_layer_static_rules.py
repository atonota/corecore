# SPDX-License-Identifier: MIT
"""G-85: static rules of the AI layer, checked by reading files, without a site.

The site test `apps/platform_core/platform_core/ai/tests/test_registry.py` holds the same rules.
CI does not run site tests, so the file scans run here too.
"""

import ast
import importlib.util
import re
import tomllib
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


def imported_names(source_text):
    """Yield every module a file imports, and every name it takes from a module."""
    for node in ast.walk(ast.parse(source_text)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def provider_imports(source_text, libraries):
    """Return the imported names that are a listed library or a part of one."""
    pattern = re.compile(rf"(?:{libraries})(?:\.|$)")
    return sorted({name for name in imported_names(source_text) if pattern.match(name)})


def declared_distributions(pyproject_text):
    """Yield the distribution name of every dependency entry in a pyproject file."""
    manifest = tomllib.loads(pyproject_text)
    project = manifest.get("project", {})
    entry_lists = [
        project.get("dependencies", []),
        manifest.get("build-system", {}).get("requires", []),
        *project.get("optional-dependencies", {}).values(),
        *manifest.get("dependency-groups", {}).values(),
    ]
    for entries in entry_lists:
        for entry in entries:
            if isinstance(entry, str):
                yield re.split(r"[\s~=<>!\[;@(]", entry.strip(), maxsplit=1)[0]
    # The bench tool reads this table. Its keys are distribution names.
    yield from manifest.get("tool", {}).get("bench", {}).get("dev-dependencies", {})


def provider_distributions(pyproject_text, libraries):
    """Return the declared distributions whose name starts with a listed library."""
    names = libraries.replace("\\.", "_")
    pattern = re.compile(rf"(?:{names})(?:_|$)")
    return sorted(
        distribution
        for distribution in declared_distributions(pyproject_text)
        if pattern.match(re.sub(r"[-_.]+", "_", distribution.lower()))
    )


def sample_libraries():
    """Pick one dotted and one plain name from the list, so no library name is spelled here."""
    names = provider_libraries().split("|")
    dotted = next(name for name in names if "\\." in name).replace("\\.", ".")
    plain = next(name for name in names if name.isalpha())
    return dotted, plain


def load_policy():
    """Load the real policy module by path. It imports the framework only inside functions."""
    spec = importlib.util.spec_from_file_location("ai_static_rules.policy", LAYER / "policy.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    return policy


class ProviderLibraryTests(unittest.TestCase):
    def test_no_file_of_the_app_imports_a_model_provider_library(self):
        libraries = provider_libraries()
        offenders = [
            str(path.relative_to(ROOT))
            for path in python_files(APP_ROOT, tests=True)
            if provider_imports(path.read_text(encoding="utf-8"), libraries)
        ]
        self.assertEqual(offenders, [])

    def test_the_app_declares_no_model_provider_library(self):
        libraries = provider_libraries()
        pyproject = (APP_ROOT.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertEqual(provider_distributions(pyproject, libraries), [])

    def test_import_scan_sees_every_import_form(self):
        libraries = provider_libraries()
        dotted, plain = sample_libraries()
        parent, _, child = dotted.partition(".")
        flagged = (
            f"from {parent} import {child}\n",
            f"import os, {plain}\n",
            f"import {plain}.types as provider_types\n",
            f"from {plain}.types import Message\n",
            f"def late_import():\n    import {plain}\n",
        )
        for source_text in flagged:
            with self.subTest(source_text=source_text):
                self.assertNotEqual(provider_imports(source_text, libraries), [])
        ignored = (
            f"from . import {plain}\n",
            f"from platform_core.ai import {plain}\n",
            f"import {plain}_like\n",
        )
        for source_text in ignored:
            with self.subTest(source_text=source_text):
                self.assertEqual(provider_imports(source_text, libraries), [])

    def test_dependency_scan_reads_every_quote_style_and_list(self):
        libraries = provider_libraries()
        dotted, plain = sample_libraries()
        dashed = dotted.replace(".", "-")
        flagged = (
            f"[project]\ndependencies = ['{plain}>=1']\n",
            f'[project]\ndependencies = ["{plain}>=1"]\n',
            f'[project]\ndependencies = ["{dashed}[extra] ~= 2.0"]\n',
            f'[project.optional-dependencies]\nextra = ["{plain}"]\n',
            f'[build-system]\nrequires = ["{plain}"]\n',
            f'[tool.bench.dev-dependencies]\n{plain} = "1.0"\n',
        )
        for pyproject_text in flagged:
            with self.subTest(pyproject_text=pyproject_text):
                self.assertNotEqual(provider_distributions(pyproject_text, libraries), [])
        ignored = (
            f'[project]\nname = "{plain}"\ndependencies = ["frappe"]\n',
            f'[project]\ndependencies = ["{plain}like>=1"]\n',
        )
        for pyproject_text in ignored:
            with self.subTest(pyproject_text=pyproject_text):
                self.assertEqual(provider_distributions(pyproject_text, libraries), [])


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
