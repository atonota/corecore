# SPDX-License-Identifier: MIT
"""G-141: the release gate for help, tour and discovery content.

Each test builds a small sample application in a temporary folder. One sample is complete and
one misses help or a start tour. The gate runs as a function and as a command line.
"""

import contextlib
import importlib.util
import io
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev" / "content_gate.py"
RELEASE_LIST = ROOT / "dev" / "content_gate.json"


def load_module():
    spec = importlib.util.spec_from_file_location("content_gate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def doctype(name, fields, *, istable=0):
    return {
        "doctype": "DocType",
        "name": name,
        "module": "Sample",
        "istable": istable,
        "fields": [{"fieldname": field, "fieldtype": "Data"} for field in fields],
    }


def topic(document_type, fieldname, *, app="sample_app", status="Published", layer="App"):
    return {
        "doctype": "PLT Help Topic",
        "title": f"{document_type} {fieldname}",
        "status": status,
        "layer": layer,
        "app": app,
        "target_type": "Field",
        "document_type": document_type,
        "fieldname": fieldname,
        "content": "Example help text.",
    }


RULE = {
    "id": "sample_app.define-types",
    "app": "sample_app",
    "title": "Define sample types",
    "description": "Add the first sample type.",
    "route": "/panel/sample-type",
    "doctype": "Sample Type",
    "ptype": "create",
    "condition": {"type": "no_records", "doctype": "Sample Type"},
}


class SampleApp:
    """Write a Frappe application layout: apps/<app>/<app>/hooks.py, doctypes and fixtures."""

    def __init__(self, root: Path, name: str = "sample_app"):
        self.name = name
        self.app_dir = root / name
        self.package = self.app_dir / name
        self.package.mkdir(parents=True)

    def hooks(self, text):
        (self.package / "hooks.py").write_text(text, encoding="utf-8")

    def add_doctype(self, definition):
        folder = self.package / "sample" / "doctype" / definition["name"].lower().replace(" ", "_")
        folder.mkdir(parents=True)
        (folder / f"{folder.name}.json").write_text(json.dumps(definition), encoding="utf-8")

    def fixtures(self, filename, records):
        folder = self.package / "fixtures"
        folder.mkdir(exist_ok=True)
        (folder / filename).write_text(json.dumps(records), encoding="utf-8")


TOURS = 'start_tours = ["sample_app.getting-started"]\n'
COMPLETE_HOOKS = f'app_name = "sample_app"\n{TOURS}discovery_rules = [{RULE!r}]\n'


class ContentGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = load_module()

    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name)

    def tearDown(self):
        self._folder.cleanup()

    def complete_app(self, name="sample_app", root=None):
        app = SampleApp(root or self.root, name)
        app.hooks(COMPLETE_HOOKS.replace("sample_app", name))
        app.add_doctype(doctype("Sample Type", ["type_name"]))
        app.add_doctype(doctype("Sample Order", ["customer", "amount"]))
        app.add_doctype(doctype("Sample Order Item", ["item"], istable=1))
        app.fixtures(
            "20_plt_help_topic.json",
            [topic("Sample Type", "type_name", app=name), topic("Sample Order", "amount", app=name)],
        )
        return app

    # Acceptance 1, 2, 3 and 4: the report per application.
    def test_complete_app_passes_with_full_coverage(self):
        report = self.gate.check_app(self.complete_app().app_dir)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["app"], "sample_app")
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["help"]["doctypes"], 2)
        self.assertEqual(report["help"]["with_topic"], 2)
        self.assertEqual(report["help"]["ratio"], 1.0)
        self.assertEqual(report["help"]["missing"], [])
        self.assertEqual(report["start_tours"], ["sample_app.getting-started"])
        self.assertEqual(report["discovery"], {"rules": 1, "invalid": []})
        self.assertEqual(report["warnings"], [])

    def test_child_tables_need_no_topic_of_their_own(self):
        report = self.gate.check_app(self.complete_app().app_dir)
        self.assertNotIn("Sample Order Item", report["help"]["missing"])

    # Acceptance 1 and 5: a document type without help blocks the release.
    def test_doctype_without_help_fails(self):
        app = self.complete_app()
        app.add_doctype(doctype("Sample Note", ["note"]))
        report = self.gate.check_app(app.app_dir)
        self.assertFalse(report["ok"])
        self.assertIn("help_missing", report["problems"])
        self.assertEqual(report["help"]["missing"], ["Sample Note"])
        self.assertEqual(report["help"]["ratio"], round(2 / 3, 4))

    def test_only_published_app_topics_of_this_app_count(self):
        app = SampleApp(self.root)
        app.hooks(COMPLETE_HOOKS)
        app.add_doctype(doctype("Sample Type", ["type_name"]))
        app.fixtures(
            "plt_help_topic.json",
            [
                topic("Sample Type", "type_name", status="In Review"),
                topic("Sample Type", "type_name", layer="Tenant"),
                topic("Sample Type", "type_name", app="other_app"),
                topic("Sample Type", "removed_field"),
                {**topic("Sample Type", "type_name"), "content": "  "},
            ],
        )
        report = self.gate.check_app(app.app_dir)
        self.assertEqual(report["help"]["with_topic"], 0)
        self.assertEqual(report["help"]["missing"], ["Sample Type"])
        self.assertFalse(report["ok"])

    # Acceptance 2 and 5: a missing start tour blocks the release.
    def test_app_without_start_tour_fails(self):
        app = self.complete_app()
        app.hooks(f"discovery_rules = [{RULE!r}]\n")
        report = self.gate.check_app(app.app_dir)
        self.assertFalse(report["ok"])
        self.assertIn("start_tour_missing", report["problems"])
        self.assertEqual(report["start_tours"], [])

    def test_empty_tour_list_fails(self):
        app = self.complete_app()
        app.hooks(f"start_tours = []\ndiscovery_rules = [{RULE!r}]\n")
        self.assertIn("start_tour_missing", self.gate.check_app(app.app_dir)["problems"])

    def test_tour_of_another_app_or_bad_id_fails(self):
        cases = (["other_app.getting-started"], ["sample_app.Bad Id"], ["sample_app"], [7], "sample_app.x")
        for index, tours in enumerate(cases):
            with self.subTest(tours=tours):
                app = self.complete_app(root=self.root / str(index))
                app.hooks(f"start_tours = {tours!r}\ndiscovery_rules = [{RULE!r}]\n")
                report = self.gate.check_app(app.app_dir)
                self.assertIn("start_tour_invalid", report["problems"])
                self.assertFalse(report["ok"])

    def test_hook_built_by_code_fails(self):
        # The gate reads hooks.py without running it. A computed value cannot be checked.
        app = self.complete_app()
        app.hooks('start_tours = ["sample_app." + "getting-started"]\n')
        report = self.gate.check_app(app.app_dir)
        self.assertIn("start_tours_not_literal", report["problems"])
        self.assertFalse(report["ok"])

    def test_gate_does_not_run_hooks_py(self):
        app = self.complete_app()
        marker = self.root / "ran"
        app.hooks(COMPLETE_HOOKS + f"open({str(marker)!r}, 'w').close()\n")
        self.gate.check_app(app.app_dir)
        self.assertFalse(marker.exists())

    # Acceptance 3: discovery rules are counted and checked with the G-140 rules.
    def test_missing_discovery_rules_only_warn(self):
        app = self.complete_app()
        app.hooks('start_tours = ["sample_app.getting-started"]\n')
        report = self.gate.check_app(app.app_dir)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["discovery"], {"rules": 0, "invalid": []})
        self.assertEqual(report["warnings"], ["discovery_rules_missing"])

    def test_broken_discovery_rule_fails(self):
        app = self.complete_app()
        broken = {**RULE, "route": "https://example.invalid/"}
        foreign = {**RULE, "id": "other.rule", "app": "other_app"}
        app.hooks(f"{TOURS}discovery_rules = [{broken!r}, {foreign!r}]\n")
        report = self.gate.check_app(app.app_dir)
        self.assertFalse(report["ok"])
        self.assertIn("discovery_rule_invalid", report["problems"])
        self.assertEqual(
            report["discovery"]["invalid"], [{"index": 0, "code": "route"}, {"index": 1, "code": "app"}]
        )

    # Acceptance 5: the exit code of the command line.
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = self.gate.main(list(args))
        return code, out.getvalue()

    def test_command_exits_zero_for_a_complete_app(self):
        code, out = self.run_main(str(self.complete_app().app_dir), "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_command_exits_one_when_one_app_misses_content(self):
        complete = self.complete_app("sample_app")
        missing = SampleApp(self.root, "missing_app")
        missing.hooks("app_name = 'missing_app'\n")
        missing.add_doctype(doctype("Missing Type", ["name1"]))
        code, out = self.run_main(str(complete.app_dir), str(missing.app_dir), "--json")
        self.assertEqual(code, 1)
        summary = json.loads(out)
        self.assertFalse(summary["ok"])
        by_app = {report["app"]: report for report in summary["apps"]}
        self.assertTrue(by_app["sample_app"]["ok"])
        self.assertEqual(by_app["missing_app"]["problems"], ["help_missing", "start_tour_missing"])

    def test_command_exits_two_for_a_folder_that_is_not_an_app(self):
        code, _out = self.run_main(str(self.root / "nothing"))
        self.assertEqual(code, 2)

    def test_text_report_names_the_coverage_per_app(self):
        code, out = self.run_main(str(self.complete_app().app_dir))
        self.assertEqual(code, 0)
        self.assertIn("sample_app", out)
        self.assertIn("2/2", out)
        self.assertIn("100.0%", out)

    # Acceptance 6 and 7: the script file runs through its own entry point. dev-tests runs this in CI.
    def test_script_entry_point_sets_the_exit_code(self):
        complete = self.complete_app("sample_app")
        missing = SampleApp(self.root, "missing_app")
        missing.hooks("")
        for path, expected in ((complete.app_dir, 0), (missing.app_dir, 1)):
            with self.subTest(app=path.name):
                argv = sys.argv
                sys.argv = [str(SCRIPT), str(path)]
                try:
                    with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                        runpy.run_path(str(SCRIPT), run_name="__main__")
                finally:
                    sys.argv = argv
                self.assertEqual(raised.exception.code, expected)

    def test_release_list_apps_pass_the_gate(self):
        # Every application on the release list must carry its help and start tour.
        release = json.loads(RELEASE_LIST.read_text(encoding="utf-8"))
        self.assertEqual(set(release), {"requirement", "release_apps"})
        self.assertEqual(release["requirement"], "G-141")
        for name in release["release_apps"]:
            with self.subTest(app=name):
                report = self.gate.check_app(ROOT / "apps" / name)
                self.assertTrue(report["ok"], report)


if __name__ == "__main__":
    unittest.main()
