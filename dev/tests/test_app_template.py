# SPDX-License-Identifier: MIT
"""G-102 (UY1): bench-free tests for the neutral backend application template.

Covers UY1.1 through UY1.6 (bench-free checks), CLI invocation from the repository root, module
collision validation, YAML glossary quoting, contextless translation lookup, Ruff format/lint
verification, license parameterization, and repository static gates.
"""

from __future__ import annotations

import ast
import asyncio
import csv
import importlib
import importlib.util
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import tomllib
import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = ROOT / "tools" / "app_template"
SECTOR_WORDS = re.compile(
    r"\b(?:hrms|hrms_tr|employee|leave_application|leave_balance|payroll|salary|attendance)\b",
    re.IGNORECASE,
)
LICENSE_MARKERS = {
    "MIT": "Permission is hereby granted, free of charge",
    "GPL-3.0": "GNU GENERAL PUBLIC LICENSE",
    "AGPL-3.0": "GNU AFFERO GENERAL PUBLIC LICENSE",
    "Apache-2.0": "Apache License\n                           Version 2.0",
}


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


async def _exec_process(program: str, *args: str, cwd: Path) -> tuple[int, str, str]:
    child = await asyncio.create_subprocess_exec(
        program,
        *args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, stderr_bytes = await child.communicate()
    exit_code = 0 if child.returncode is None else child.returncode
    return exit_code, stdout_bytes.decode("utf-8"), stderr_bytes.decode("utf-8")


def run_process(program: str, *args: str, cwd: Path) -> tuple[int, str, str]:
    return asyncio.run(_exec_process(program, *args, cwd=cwd))


def resolve_ruff_command() -> tuple[str, ...]:
    ruff_on_path = shutil.which("ruff")
    if ruff_on_path:
        return (ruff_on_path,)
    sibling_ruff = Path(sys.executable).with_name("ruff")
    if sibling_ruff.is_file():
        return (str(sibling_ruff),)
    if importlib.util.find_spec("ruff") is not None:
        return (sys.executable, "-m", "ruff")
    raise AssertionError("ruff is missing; install dev/requirements-contract-tests.txt")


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


def build_frappe_translation_map(entries: list[tuple[str, str, str]]) -> dict[str, str]:
    """Mirror Frappe 16 `get_translation_dict_from_file` / `get_translations_from_mo` keys."""
    mapping: dict[str, str] = {}
    for source_text, translated_text, context_name in entries:
        if context_name:
            mapping[f"{source_text}:{context_name}"] = translated_text
        else:
            mapping[source_text] = translated_text
    return mapping


def make_fake_frappe(
    translations_by_lang: dict[str, dict[str, str]],
    language: str = "en",
    installed_apps: list[str] | None = None,
):
    records: dict[tuple[str, str], dict] = {}
    frappe_mod = ModuleType("frappe")
    frappe_mod.local = SimpleNamespace(lang=language, flags=SimpleNamespace(in_install=False))
    frappe_mod.ValidationError = ValueError
    frappe_mod.PermissionError = PermissionError
    frappe_mod.DuplicateEntryError = RuntimeError

    def translate(message: str, lang: str | None = None, context: str | None = None) -> str:
        active_lang = lang or frappe_mod.local.lang
        lang_table = translations_by_lang.get(active_lang, {})
        if context:
            contextual = lang_table.get(f"{message}:{context}")
            if contextual:
                return contextual
        return lang_table.get(message, message)

    def db_exists(doctype: str, name: str) -> bool:
        return (doctype, name) in records

    def db_rollback() -> None:
        return None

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

    def get_all(doctype: str, filters: dict | None = None, pluck: str | None = None, **kwargs):
        matched = [
            rec
            for (rec_doctype, _rec_name), rec in records.items()
            if rec_doctype == doctype
            and all(rec.get(field) == expected for field, expected in (filters or {}).items())
        ]
        if pluck:
            return [rec[pluck] for rec in matched]
        return matched

    frappe_mod._ = translate
    frappe_mod.db = SimpleNamespace(exists=db_exists, rollback=db_rollback)
    frappe_mod.get_doc = get_doc
    frappe_mod.get_all = get_all
    frappe_mod.set_user = lambda _user: None
    frappe_mod.get_installed_apps = lambda: list(installed_apps or [])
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

    def test_readme_command_runs_from_repository_root_in_subprocess(self):
        readme_text = (TEMPLATE_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("python3 -m tools.app_template", readme_text)
        self.assertNotIn("python3 -I -m tools.app_template", readme_text)

        python3_bin = shutil.which("python3") or sys.executable
        exit_code, stdout_text, stderr_text = run_process(
            python3_bin,
            "-m",
            "tools.app_template",
            "--target-dir",
            str(self.workspace),
            "--app-name",
            "root_cli_sample",
            "--app-title",
            "Root CLI Sample",
            "--app-prefix",
            "RCS",
            "--app-title-tr",
            "Kök Komut Örneği",
            cwd=ROOT,
        )
        self.assertEqual(exit_code, 0, stderr_text)
        created_path = Path(stdout_text.strip())
        self.assertEqual(created_path, (self.workspace / "root_cli_sample").resolve())
        self.assertTrue((created_path / "pyproject.toml").is_file())
        self.assertTrue((created_path / "root_cli_sample" / "hooks.py").is_file())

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
        self.assertEqual(literals["app_license"], "MIT")
        self.assertEqual(literals["required_apps"], ["platform_core"])
        self.assertNotIn("scheduler_events", literals)

        modules = (app_root / "sample_catalog" / "modules.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(modules, ["Sample Catalog"])
        patches_text = (app_root / "sample_catalog" / "patches.txt").read_text(encoding="utf-8")
        self.assertIn("[pre_model_sync]", patches_text)
        self.assertIn("[post_model_sync]", patches_text)
        self.assertTrue((app_root / "license.txt").is_file())
        self.assertTrue((app_root / "LICENSE-CONTENT").is_file())

    def test_uy1_1_generator_validates_names_and_rejects_module_collisions(self):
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

        for index, colliding_title in enumerate(("Install", "Hooks", "Format Check", "Patches", "Tests")):
            candidate_app = f"collision_check_{index}"
            with self.subTest(app_title=colliding_title), self.assertRaises(ValueError):
                scaffold.scaffold_app(
                    target_dir=self.workspace,
                    app_name=candidate_app,
                    app_title=colliding_title,
                    app_prefix="CLC",
                    app_title_tr="Çakışma Denemesi",
                )
            self.assertFalse(
                (self.workspace / candidate_app).exists(),
                f"Files were written before rejecting colliding title {colliding_title!r}",
            )

    def test_glossary_quotes_term_tr_values_with_colon(self):
        app_root = self.generate_sample_app(
            app_name="catalog_summary",
            app_title="Catalog Summary",
            app_prefix="CSM",
            app_title_tr="Katalog: Özet",
        )
        glossary_path = app_root / "docs" / "glossary.yaml"
        glossary_text = glossary_path.read_text(encoding="utf-8")
        self.assertIn('- term_tr: "Katalog: Özet"\n', glossary_text)
        self.assertIn('- term_tr: "Katalog: Özet modülü"\n', glossary_text)

        entries = yaml.safe_load(glossary_text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["term_tr"], "Katalog: Özet")
        self.assertEqual(entries[0]["code"], "catalog_summary")
        self.assertEqual(entries[1]["term_tr"], "Katalog: Özet modülü")
        self.assertEqual(entries[1]["code"], "catalog_summary")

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

    def test_uy1_3_translation_files_translate_contextless_app_title_lookup(self):
        app_root = self.generate_sample_app()
        csv_path = app_root / "sample_catalog" / "translations" / "tr.csv"
        po_path = app_root / "sample_catalog" / "locale" / "tr.po"
        self.assertTrue(csv_path.is_file())
        self.assertTrue(po_path.is_file())

        rows = read_csv_catalogue(csv_path)
        self.assertIn(["Sample Catalog", "Örnek Katalog", ""], rows)
        po_entries = parse_po_catalogue(po_path)
        self.assertEqual(po_entries.get(("", "Sample Catalog")), "Örnek Katalog")

        csv_entries: list[tuple[str, str, str]] = []
        for row in rows:
            self.assertEqual(len(row), 3)
            source_text, translated_text, context_name = row
            self.assertEqual(po_entries.get((context_name, source_text)), translated_text)
            csv_entries.append((source_text, translated_text, context_name))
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

        po_as_rows = [(msgid, msgstr, msgctxt) for (msgctxt, msgid), msgstr in po_entries.items()]
        install_path = app_root / "sample_catalog" / "install.py"
        for catalogue_kind, entries in (("csv", csv_entries), ("po", po_as_rows)):
            with self.subTest(catalogue=catalogue_kind):
                tr_map = build_frappe_translation_map(entries)
                fake_frappe, _records = make_fake_frappe({"tr": tr_map}, language="tr")
                with patch.dict(sys.modules, {"frappe": fake_frappe}):
                    # Frappe 16 translates app titles without context (`_(title)` / `__(app.app_title)`).
                    self.assertEqual(fake_frappe._("Sample Catalog"), "Örnek Katalog")
                    install_mod = load_module_from_path(
                        f"sample_catalog.install_{catalogue_kind}", install_path
                    )
                    self.assertEqual(install_mod.get_app_label(), "Örnek Katalog")
                    fake_frappe.local.lang = "en"
                    self.assertEqual(fake_frappe._("Sample Catalog"), "Sample Catalog")
                    self.assertEqual(install_mod.get_app_label(), "Sample Catalog")

    def test_uy1_4_sample_test_file_is_compact_and_checks_role_before_manual_after_install(self):
        app_root = self.generate_sample_app()
        test_file = app_root / "sample_catalog" / "tests" / "test_scaffold.py"
        self.assertTrue(test_file.is_file())
        test_source = test_file.read_text(encoding="utf-8")
        for forbidden_helper in ("_build_frappe_double", "_read_po_entries", "ModuleType", "format_check"):
            self.assertNotIn(forbidden_helper, test_source)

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

        # Verify the site test checks the role exists BEFORE calling `after_install()` manually.
        fake_frappe, records = make_fake_frappe(
            {"tr": {"Sample Catalog": "Örnek Katalog"}},
            language="en",
            installed_apps=["platform_core", "sample_catalog"],
        )
        fake_tests_mod = ModuleType("frappe.tests")
        fake_tests_mod.IntegrationTestCase = unittest.TestCase
        fake_installer_mod = ModuleType("frappe.installer")
        fake_installer_mod.install_app = lambda _app: None

        sys.path.insert(0, str(app_root))
        try:
            with patch.dict(
                sys.modules,
                {
                    "frappe": fake_frappe,
                    "frappe.tests": fake_tests_mod,
                    "frappe.installer": fake_installer_mod,
                },
            ):
                test_mod = load_module_from_path("sample_catalog.tests.test_scaffold_site", test_file)
                method_name = "test_second_install_does_not_duplicate_records"
                missing_role_case = test_mod.AppSiteInstallTest(method_name)
                missing_outcome = unittest.TestResult()
                missing_role_case.run(missing_outcome)
                self.assertEqual(
                    len(missing_outcome.failures),
                    1,
                    "Site test must fail if the role is absent before manual after_install()",
                )

                records.clear()
                records[("Role", "SMC Member")] = {
                    "doctype": "Role",
                    "name": "SMC Member",
                    "role_name": "SMC Member",
                    "desk_access": 0,
                }
                installed_case = test_mod.AppSiteInstallTest(method_name)
                installed_outcome = unittest.TestResult()
                installed_case.run(installed_outcome)
                self.assertTrue(
                    installed_outcome.wasSuccessful(),
                    installed_outcome.failures or installed_outcome.errors,
                )
        finally:
            sys.path.remove(str(app_root))
            for mod_name in [
                name for name in sys.modules if name == "sample_catalog" or name.startswith("sample_catalog.")
            ]:
                del sys.modules[mod_name]

    def test_uy1_5_ruff_accepts_clean_app_and_rejects_bad_operator_spacing(self):
        self.assertFalse((TEMPLATE_DIR / "format_check.py").exists())
        app_root = self.generate_sample_app()
        self.assertFalse((app_root / "sample_catalog" / "format_check.py").exists())

        readme_text = (app_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("ruff format --check", readme_text)
        self.assertIn("ruff check", readme_text)
        self.assertNotIn("format_check.py", readme_text)

        manifest = tomllib.loads((app_root / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["tool"]["ruff"]["line-length"], 110)
        self.assertEqual(manifest["tool"]["ruff"]["format"]["indent-style"], "space")
        self.assertEqual(manifest["tool"]["ruff"]["format"]["quote-style"], "double")

        ruff_cmd = resolve_ruff_command()
        fmt_code, fmt_out, fmt_err = run_process(*ruff_cmd, "format", "--check", ".", cwd=app_root)
        self.assertEqual(fmt_code, 0, fmt_out + fmt_err)
        lint_code, lint_out, lint_err = run_process(*ruff_cmd, "check", ".", cwd=app_root)
        self.assertEqual(lint_code, 0, lint_out + lint_err)

        bad_file = app_root / "sample_catalog" / "bad_sample.py"
        bad_file.write_text(
            '# SPDX-License-Identifier: MIT\n"""Bad operator spacing sample."""\n\n\n'
            "def add_numbers(left: int, right: int) -> int:\n"
            "    total = left+right\n"
            "    return total\n",
            encoding="utf-8",
        )
        bad_code, bad_out, bad_err = run_process(*ruff_cmd, "format", "--check", ".", cwd=app_root)
        self.assertNotEqual(bad_code, 0, "ruff format --check must reject `total = left+right`")
        self.assertIn("bad_sample.py", bad_out + bad_err)

        bad_file.unlink()
        clean_code, clean_out, clean_err = run_process(*ruff_cmd, "format", "--check", ".", cwd=app_root)
        self.assertEqual(clean_code, 0, clean_out + clean_err)

    def test_hundred_char_description_passes_ruff_and_overlimit_description_is_rejected(self):
        description_100 = (
            "Neutral catalog application generated from the shared platform "
            "template for tenant workspace record."
        )
        self.assertEqual(len(description_100), 100)

        app_root = self.generate_sample_app(
            app_name="long_desc_catalog",
            app_title="Long Desc Catalog",
            app_prefix="LDC",
            app_description=description_100,
            app_title_tr="Uzun Açıklamalı Katalog",
        )
        ruff_cmd = resolve_ruff_command()
        fmt_code, fmt_out, fmt_err = run_process(*ruff_cmd, "format", "--check", ".", cwd=app_root)
        self.assertEqual(fmt_code, 0, fmt_out + fmt_err)
        lint_code, lint_out, lint_err = run_process(*ruff_cmd, "check", ".", cwd=app_root)
        self.assertEqual(lint_code, 0, lint_out + lint_err)

        scaffold = load_scaffold_module()
        with self.assertRaises(ValueError):
            scaffold.scaffold_app(
                target_dir=self.workspace,
                app_name="too_long_desc",
                app_title="Too Long Desc",
                app_prefix="TLD",
                app_description="A" * 120,
                app_title_tr="Çok Uzun Açıklama",
            )
        self.assertFalse((self.workspace / "too_long_desc").exists())

    def test_license_parameter_defaults_to_mit_supports_known_licenses_and_rejects_unknown(self):
        default_root = self.generate_sample_app()
        self.assertIn(LICENSE_MARKERS["MIT"], (default_root / "license.txt").read_text(encoding="utf-8"))

        for index, (spdx_id, marker) in enumerate(LICENSE_MARKERS.items()):
            app_name = f"licensed_app_{index}"
            with self.subTest(app_license=spdx_id):
                app_root = self.generate_sample_app(
                    app_name=app_name,
                    app_title=f"Licensed App {index}",
                    app_prefix=f"LA{index}",
                    app_license=spdx_id,
                )
                manifest = tomllib.loads((app_root / "pyproject.toml").read_text(encoding="utf-8"))
                self.assertEqual(manifest["project"]["license"], spdx_id)

                hooks_text = (app_root / app_name / "hooks.py").read_text(encoding="utf-8")
                self.assertTrue(hooks_text.startswith(f"# SPDX-License-Identifier: {spdx_id}\n"))
                hooks_tree = ast.parse(hooks_text)
                literals = {
                    node.targets[0].id: ast.literal_eval(node.value)
                    for node in hooks_tree.body
                    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                }
                self.assertEqual(literals["app_license"], spdx_id)

                license_body = (app_root / "license.txt").read_text(encoding="utf-8")
                self.assertIn(marker, license_body)
                if spdx_id == "GPL-3.0":
                    self.assertNotIn(LICENSE_MARKERS["AGPL-3.0"], license_body)

                readme_text = (app_root / "README.md").read_text(encoding="utf-8")
                self.assertIn(f"[{spdx_id} lisansı](license.txt)", readme_text)
                content_license = (app_root / "LICENSE-CONTENT").read_text(encoding="utf-8")
                self.assertIn(f"{spdx_id} lisansına", content_license)

                for py_file in sorted(app_root.rglob("*.py")):
                    first_line = py_file.read_text(encoding="utf-8").splitlines()[0]
                    self.assertEqual(first_line, f"# SPDX-License-Identifier: {spdx_id}")

        scaffold = load_scaffold_module()
        for index, unknown_license in enumerate(("UNKNOWN", "Proprietary", "BSD-99", "mit", "")):
            bad_app = f"bad_license_{index}"
            with self.subTest(bad_license=unknown_license), self.assertRaises(ValueError):
                scaffold.scaffold_app(
                    target_dir=self.workspace,
                    app_name=bad_app,
                    app_title="Bad License App",
                    app_prefix="BLA",
                    app_license=unknown_license,
                )
            self.assertFalse((self.workspace / bad_app).exists())

    def test_uy1_6_changelog_exists_and_names_current_version(self):
        app_root = self.generate_sample_app()
        init_mod = load_module_from_path("sample_catalog_init", app_root / "sample_catalog" / "__init__.py")
        changelog_path = app_root / "CHANGELOG.md"
        self.assertTrue(changelog_path.is_file())
        changelog_text = changelog_path.read_text(encoding="utf-8")
        self.assertRegex(changelog_text, rf"(?m)^## {re.escape(init_mod.__version__)}\b")

    def test_cli_generates_sample_app_supports_license_flag_and_reports_errors(self):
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
                    "--app-license",
                    "GPL-3.0",
                ]
            )
        self.assertEqual(exit_code, 0)
        created_dir = self.workspace / "neutral_records"
        self.assertTrue((created_dir / "pyproject.toml").is_file())
        self.assertTrue((created_dir / "CHANGELOG.md").is_file())
        self.assertIn(LICENSE_MARKERS["GPL-3.0"], (created_dir / "license.txt").read_text(encoding="utf-8"))

        ruff_cmd = resolve_ruff_command()
        lint_code, lint_out, lint_err = run_process(*ruff_cmd, "check", ".", cwd=created_dir)
        self.assertEqual(lint_code, 0, lint_out + lint_err)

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

        unknown_license_err = io.StringIO()
        with patch("sys.stderr", unknown_license_err):
            bad_license_code = scaffold.main(
                [
                    "--target-dir",
                    str(self.workspace),
                    "--app-name",
                    "bad_cli_license",
                    "--app-title",
                    "Bad CLI License",
                    "--app-prefix",
                    "BCL",
                    "--app-license",
                    "Unknown-1.0",
                ]
            )
        self.assertEqual(bad_license_code, 1)
        self.assertFalse((self.workspace / "bad_cli_license").exists())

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
            if path.is_file() and not {"__pycache__", ".ruff_cache"}.intersection(path.parts):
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
