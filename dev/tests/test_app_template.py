# SPDX-License-Identifier: MIT
"""G-102 (UY1): bench-free tests for the neutral backend application template.

Written before `tools/app_template/` (D-2). Covers UY1.1 through UY1.6 and checks that an app
generated from the template carries no sector-specific logic and passes the static platform gates.
"""

from __future__ import annotations

import ast
import csv
import importlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = ROOT / "tools" / "app_template"
SECTOR_WORDS = re.compile(
    r"\b(?:hrms|hrms_tr|employee|leave_application|leave_balance|payroll|salary|attendance)\b",
    re.IGNORECASE,
)


def load_scaffold_module():
    module_path = TEMPLATE_DIR / "scaffold.py"
    if not module_path.is_file():
        raise AssertionError(f"Template generator is missing: {module_path.relative_to(ROOT)}")
    spec = importlib.util.spec_from_file_location("app_template_scaffold", module_path)
    if spec is None or spec.loader is None:
        raise AssertionError("Could not load tools/app_template/scaffold.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_module_from_path(module_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"Could not load {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def parse_po_catalogue(po_path: Path) -> dict[tuple[str, str], str]:
    entries: dict[tuple[str, str], str] = {}
    current: dict[str, str] = {}
    active_key: str | None = None
    for raw_line in [*po_path.read_text(encoding="utf-8").splitlines(), ""]:
        line = raw_line.strip()
        if not line:
            if current.get("msgid"):
                entries[(current.get("msgctxt", ""), current["msgid"])] = current.get("msgstr", "")
            current = {}
            active_key = None
        elif line.startswith('"') and active_key is not None:
            current[active_key] += json.loads(line)
        elif not line.startswith("#"):
            active_key, _sep, quoted = line.partition(" ")
            current[active_key] = json.loads(quoted)
    return entries


def read_csv_catalogue(csv_path: Path) -> list[list[str]]:
    with csv_path.open(encoding="utf-8", newline="") as stream:
        return [row for row in csv.reader(stream, strict=True) if row]


def make_fake_frappe(translations: dict[tuple[str, str, str], str], language: str = "en"):
    records: dict[tuple[str, str], dict] = {}
    frappe_mod = ModuleType("frappe")
    frappe_mod.local = SimpleNamespace(lang=language, flags=SimpleNamespace(in_install=False))
    frappe_mod.ValidationError = ValueError
    frappe_mod.PermissionError = PermissionError
    frappe_mod.DuplicateEntryError = RuntimeError

    def translate(message: str, context: str | None = None) -> str:
        active_lang = frappe_mod.local.lang
        key = (active_lang, context or "", message)
        if key in translations:
            return translations[key]
        fallback = (active_lang, "", message)
        return translations.get(fallback, message)

    def db_exists(doctype: str, name: str) -> bool:
        return (doctype, name) in records

    def get_doc(fields: dict):
        doctype = fields["doctype"]
        record_name = fields.get("name") or fields.get("role_name")
        stored = dict(fields, name=record_name)

        def insert():
            key = (doctype, str(record_name))
            if key in records:
                raise frappe_mod.DuplicateEntryError(f"Duplicate record: {key}")
            records[key] = stored
            return SimpleNamespace(**stored)

        return SimpleNamespace(**stored, insert=insert)

    frappe_mod._ = translate
    frappe_mod.db = SimpleNamespace(exists=db_exists)
    frappe_mod.get_doc = get_doc
    return frappe_mod, records


class AppTemplateTest(unittest.TestCase):
    def setUp(self):
        workspace_dir = tempfile.TemporaryDirectory()
        self.addCleanup(workspace_dir.cleanup)
        self.workspace = Path(workspace_dir.name)

    def generate_sample_app(self, **overrides) -> Path:
        scaffold = load_scaffold_module()
        params = {
            "target_dir": self.workspace,
            "app_name": "sample_catalog",
            "app_title": "Sample Catalog",
            "app_prefix": "SMC",
            "app_description": "Neutral catalog application generated from the platform template.",
            "app_title_tr": "Örnek Katalog",
        }
        params.update(overrides)
        return scaffold.scaffold_app(**params)

    def test_uy1_1_template_declares_dependencies_and_app_structure(self):
        app_root = self.generate_sample_app()
        manifest = tomllib.loads((app_root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["project"]["name"], "sample_catalog")
        self.assertEqual(manifest["project"]["license"], "MIT")
        self.assertEqual(manifest["project"]["dependencies"], [])
        self.assertRegex(manifest["project"]["requires-python"], r"^>=3\.14")
        self.assertEqual(manifest["build-system"]["build-backend"], "flit_core.buildapi")

        frappe_bounds = manifest["tool"]["bench"]["frappe-dependencies"]
        self.assertEqual(set(frappe_bounds), {"frappe"})
        self.assertRegex(frappe_bounds["frappe"], r"^>=16\.\d+\.\d+,<17\.0\.0$")

        hooks_path = app_root / "sample_catalog" / "hooks.py"
        hooks_tree = ast.parse(hooks_path.read_text(encoding="utf-8"))
        imports = [node for node in hooks_tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertEqual(imports, [])
        literals = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in hooks_tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        }
        self.assertEqual(literals["app_name"], "sample_catalog")
        self.assertEqual(literals["app_title"], "Sample Catalog")
        self.assertEqual(literals["required_apps"], ["platform_core"])
        self.assertNotIn("scheduler_events", literals)

        modules = (app_root / "sample_catalog" / "modules.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(modules, ["Sample Catalog"])
        patches_text = (app_root / "sample_catalog" / "patches.txt").read_text(encoding="utf-8")
        self.assertIn("[pre_model_sync]", patches_text)
        self.assertIn("[post_model_sync]", patches_text)
        self.assertTrue((app_root / "license.txt").is_file())
        self.assertTrue((app_root / "LICENSE-CONTENT").is_file())

    def test_uy1_1_generator_validates_names_and_refuses_overwrite(self):
        scaffold = load_scaffold_module()
        self.generate_sample_app()
        with self.assertRaises(FileExistsError):
            self.generate_sample_app()
        for bad_name in ("Invalid-Name", "123app", "frappe", "class", "izin_uygulamasi"):
            with self.subTest(app_name=bad_name), self.assertRaises(ValueError):
                scaffold.scaffold_app(
                    target_dir=self.workspace,
                    app_name=bad_name,
                    app_title="Sample Title",
                    app_prefix="SMP",
                    app_title_tr="Örnek Başlık",
                )

    def test_uy1_2_post_install_step_is_idempotent(self):
        app_root = self.generate_sample_app()
        hooks_text = (app_root / "sample_catalog" / "hooks.py").read_text(encoding="utf-8")
        hooks_tree = ast.parse(hooks_text)
        literals = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in hooks_tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        }
        self.assertEqual(literals["after_install"], ["sample_catalog.install.after_install"])
        self.assertEqual(literals["after_migrate"], ["sample_catalog.install.after_migrate"])

        fake_frappe, records = make_fake_frappe({})
        install_path = app_root / "sample_catalog" / "install.py"
        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            install_mod = load_module_from_path("sample_catalog.install", install_path)
            install_mod.after_install()
            self.assertEqual(len(records), 1)
            created_role = records[("Role", "SMC Member")]
            self.assertEqual(created_role["desk_access"], 0)

            install_mod.after_install()
            install_mod.after_migrate()
            install_mod.after_migrate()
            self.assertEqual(len(records), 1)

    def test_uy1_3_translation_files_translate_sample_app_label(self):
        app_root = self.generate_sample_app()
        csv_path = app_root / "sample_catalog" / "translations" / "tr.csv"
        po_path = app_root / "sample_catalog" / "locale" / "tr.po"
        self.assertTrue(csv_path.is_file())
        self.assertTrue(po_path.is_file())

        rows = read_csv_catalogue(csv_path)
        self.assertTrue(rows)
        po_entries = parse_po_catalogue(po_path)
        translations: dict[tuple[str, str, str], str] = {}
        for row in rows:
            self.assertEqual(len(row), 3)
            source_text, translated_text, context_name = row
            self.assertEqual(po_entries.get((context_name, source_text)), translated_text)
            translations[("tr", context_name, source_text)] = translated_text
        self.assertEqual(len(po_entries), len(rows))

        sys.path.insert(0, str(ROOT / "dev" / "ai_readiness"))
        try:
            ai_translations = importlib.import_module("translations")
        finally:
            sys.path.pop(0)
        findings: list[tuple] = []
        conflict = ai_translations.check_csv(
            csv_path,
            None,
            lambda path, line, rule, msg: findings.append((path, line, rule, msg)),
        )
        self.assertFalse(conflict)
        self.assertEqual(findings, [])

        fake_frappe, _records = make_fake_frappe(translations, language="tr")
        install_path = app_root / "sample_catalog" / "install.py"
        with patch.dict(sys.modules, {"frappe": fake_frappe}):
            install_mod = load_module_from_path("sample_catalog.install_tr", install_path)
            self.assertEqual(install_mod.get_app_label(), "Örnek Katalog")
            fake_frappe.local.lang = "en"
            self.assertEqual(install_mod.get_app_label(), "Sample Catalog")

    def test_uy1_4_sample_test_file_runs_and_passes(self):
        app_root = self.generate_sample_app()
        test_file = app_root / "sample_catalog" / "tests" / "test_scaffold.py"
        self.assertTrue(test_file.is_file())

        sys.path.insert(0, str(app_root))
        try:
            suite = unittest.defaultTestLoader.discover(
                start_dir=str(app_root / "sample_catalog" / "tests"),
                pattern="test_*.py",
                top_level_dir=str(app_root),
            )
            stream = io.StringIO()
            run_outcome = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        finally:
            sys.path.remove(str(app_root))
            for mod_name in [
                name for name in sys.modules if name == "sample_catalog" or name.startswith("sample_catalog.")
            ]:
                del sys.modules[mod_name]

        self.assertGreaterEqual(run_outcome.testsRun, 1, stream.getvalue())
        self.assertTrue(run_outcome.wasSuccessful(), stream.getvalue())

    def test_uy1_5_format_check_accepts_clean_app_and_rejects_bad_code(self):
        app_root = self.generate_sample_app()
        manifest = tomllib.loads((app_root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["tool"]["ruff"]["line-length"], 110)
        self.assertEqual(manifest["tool"]["ruff"]["format"]["indent-style"], "space")
        self.assertEqual(manifest["tool"]["ruff"]["format"]["quote-style"], "double")

        checker_path = app_root / "sample_catalog" / "format_check.py"
        self.assertTrue(checker_path.is_file())
        checker = load_module_from_path("sample_catalog.format_check", checker_path)

        self.assertEqual(checker.check_app_format(app_root), [])
        self.assertEqual(checker.main([str(app_root)]), 0)

        bad_samples = {
            "missing_assignment_spaces": (
                '# SPDX-License-Identifier: MIT\n"""Bad spacing."""\n\ncount=1\n'
            ),
            "semicolon_statements": (
                '# SPDX-License-Identifier: MIT\n"""Semicolon."""\n\nfirst = 1; second = 2\n'
            ),
            "tab_indentation": (
                '# SPDX-License-Identifier: MIT\n"""Tabs."""\n\n\n'
                "def read_count() -> int:\n\treturn 1\n"
            ),
            "missing_comma_space": (
                '# SPDX-License-Identifier: MIT\n"""Comma."""\n\n\n'
                "def add(left: int,right: int) -> int:\n    return left + right\n"
            ),
            "trailing_spaces": '# SPDX-License-Identifier: MIT\n"""Trailing space."""\n\ncount = 1   \n',
            "single_quotes": "# SPDX-License-Identifier: MIT\n\"\"\"Quotes.\"\"\"\n\nLABEL = 'single'\n",
        }
        bad_file = app_root / "sample_catalog" / "bad_sample.py"
        for case_name, bad_source in bad_samples.items():
            with self.subTest(case=case_name):
                bad_file.write_text(bad_source, encoding="utf-8")
                stderr_buffer = io.StringIO()
                with patch("sys.stderr", stderr_buffer):
                    exit_code = checker.main([str(app_root)])
                self.assertEqual(exit_code, 1, f"{case_name} should fail format check")
                self.assertIn("bad_sample.py", stderr_buffer.getvalue())
        bad_file.unlink()
        self.assertEqual(checker.main([str(app_root)]), 0)

    def test_uy1_6_changelog_exists_and_names_current_version(self):
        app_root = self.generate_sample_app()
        init_mod = load_module_from_path(
            "sample_catalog_init", app_root / "sample_catalog" / "__init__.py"
        )
        changelog_path = app_root / "CHANGELOG.md"
        self.assertTrue(changelog_path.is_file())
        changelog_text = changelog_path.read_text(encoding="utf-8")
        self.assertRegex(changelog_text, rf"(?m)^## {re.escape(init_mod.__version__)}\b")

    def test_cli_generates_sample_app_and_reports_errors(self):
        scaffold = load_scaffold_module()
        stdout_buffer = io.StringIO()
        with patch("sys.stdout", stdout_buffer):
            exit_code = scaffold.main(
                [
                    "--target-dir",
                    str(self.workspace),
                    "--app-name",
                    "neutral_records",
                    "--app-title",
                    "Neutral Records",
                    "--app-prefix",
                    "NTR",
                    "--app-title-tr",
                    "Nötr Kayıtlar",
                ]
            )
        self.assertEqual(exit_code, 0)
        created_dir = self.workspace / "neutral_records"
        self.assertTrue((created_dir / "pyproject.toml").is_file())
        self.assertTrue((created_dir / "CHANGELOG.md").is_file())

        stderr_buffer = io.StringIO()
        with patch("sys.stderr", stderr_buffer):
            duplicate_code = scaffold.main(
                [
                    "--target-dir",
                    str(self.workspace),
                    "--app-name",
                    "neutral_records",
                    "--app-title",
                    "Neutral Records",
                    "--app-prefix",
                    "NTR",
                ]
            )
        self.assertEqual(duplicate_code, 1)
        self.assertIn("already exists", stderr_buffer.getvalue())

    def test_template_carries_no_sector_terms_and_passes_repository_gates(self):
        self.assertTrue(TEMPLATE_DIR.is_dir(), "tools/app_template directory is missing")
        for path in sorted(TEMPLATE_DIR.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(
                    SECTOR_WORDS.search(text),
                    f"Sector-specific word in template file {path.relative_to(ROOT)}",
                )

        apps_dir = self.workspace / "apps"
        apps_dir.mkdir()
        app_root = self.generate_sample_app(target_dir=apps_dir)
        for path in sorted(app_root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(
                    SECTOR_WORDS.search(text),
                    f"Sector-specific word in generated file {path.relative_to(app_root)}",
                )

        boundaries = load_module_from_path("check_boundaries_mod", ROOT / "dev" / "check_boundaries.py")
        policy = json.loads((ROOT / "dev" / "module-boundaries.json").read_text(encoding="utf-8"))
        self.assertEqual(boundaries.check(self.workspace, policy), [])

        spdx = load_module_from_path("check_spdx_mod", ROOT / "dev" / "licenses" / "check_spdx.py")
        spdx_baseline = self.workspace / spdx.BASELINE_NAME
        spdx_baseline.parent.mkdir(parents=True, exist_ok=True)
        spdx_baseline.write_text("", encoding="utf-8")
        self.assertEqual(spdx.check(self.workspace), [])

        sys.path.insert(0, str(ROOT / "tools" / "press-ai"))
        try:
            press_workspace = importlib.import_module("press_ai.workspace").Workspace(str(self.workspace))
            press_static = importlib.import_module("press_ai.app_static")
            report = press_static.check(press_workspace, "apps/sample_catalog", "v16")
        finally:
            sys.path.remove(str(ROOT / "tools" / "press-ai"))
        self.assertEqual(report["findings"], [])
        self.assertTrue(
            all(rule["result"] == "ok" for rule in report["version_rules"]), report["version_rules"]
        )


if __name__ == "__main__":
    unittest.main()
