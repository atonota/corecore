# SPDX-License-Identifier: MIT
"""CC-P407: `press-ai scaffold-app --sdk-module` adds an SDK module to the app skeleton.

CC-P407-A: the command runs with a new name; the module installs and the SDK registry lists it.
CC-P407-B: the generated tests pass without any change.
CC-P407-C: without the option the output is the same as before (frozen digest from the main branch).

No Frappe bench runs here. A small fake `frappe` stands in for the site; the registry is the real Corecore SDK.
"""
import contextlib
import hashlib
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(PACKAGE))
SDK_PATH = os.path.join(ROOT, "apps", "platform_core")
for path in (PACKAGE, SDK_PATH):
    if path not in sys.path:
        sys.path.insert(0, path)

from press_ai.app_scaffold import check_params, scaffold_files  # noqa: E402
from press_ai.cli import main as press_ai_main  # noqa: E402

PLAIN = {"app_name": "cc_p407_plain", "app_title": "CC P407 Plain", "publisher": "Example Ltd",
         "email": "dev@example.com", "description": "Plain app", "license": "MIT", "target_frappe": "v16"}
# sha256 of json.dumps(scaffold_files(PLAIN), sort_keys=True) on main 6437de553b, before CC-P407.
PLAIN_DIGEST = "3f7d2f95d0906e89a0bb3334be18494a6b2e560829c61c7c4b197b5fb6d822a2"


def scaffold(dest, app, *extra, title="CC P407 Demo"):
    argv = ["scaffold-app", "--dest", dest, "--app-name", app, "--title", title, "--publisher", "Example",
            "--email", "dev@example.com", "--description", "Demo module", "--license", "MIT", *extra]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = press_ai_main(argv)
    return code, json.loads(out.getvalue())


def fake_frappe(app, hooks_module, conf):
    """Fake site: installed apps, site config, hooks of one app and a Role table."""
    frappe = types.ModuleType("frappe")
    frappe.conf = conf
    frappe.roles = []
    frappe.get_installed_apps = lambda _ensure_on_bench=False: ["frappe", "platform_core", app]
    frappe.get_hooks = lambda hook, app_name=None: list(getattr(hooks_module, hook, [])) if app_name == app else []
    frappe.get_attr = lambda path: getattr(importlib.import_module(path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1])
    frappe.db = types.SimpleNamespace(exists=lambda doctype, name: name if name in frappe.roles else None)

    class Doc:
        def __init__(self, values):
            self.values = values

        def insert(self):
            frappe.roles.append(self.values["role_name"])

    frappe.get_doc = Doc
    return frappe


class SdkModuleScaffoldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cc-p407-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_new_name_installs_and_the_registry_lists_the_module(self):
        app = "cc_p407_demo"
        code, written = scaffold(self.tmp, app, "--sdk-module")
        self.assertEqual(code, 0)
        for rel in (app + "/module.py", app + "/tests/test_module.py",
                    app + "/cc_p407_demo/doctype/cc_p407_demo_item/cc_p407_demo_item.json"):
            self.assertIn(rel, written["files"])
        with open(os.path.join(written["path"], app, "cc_p407_demo/doctype/cc_p407_demo_item/cc_p407_demo_item.json"),
                  encoding="utf-8") as handle:
            meta = json.load(handle)
        self.assertEqual((meta["name"], meta["module"]), ("Cc P407 Demo Item", "CC P407 Demo"))
        self.assertTrue(all(field.get("description") for field in meta["fields"]))

        sys.path.insert(0, written["path"])
        self.addCleanup(sys.path.remove, written["path"])
        self.addCleanup(lambda: [sys.modules.pop(n) for n in list(sys.modules) if n.split(".")[0] in (app, "frappe")])
        hooks = importlib.import_module(app + ".hooks")
        frappe = fake_frappe(app, hooks, {"sdk_enabled_apps": [app]})
        sys.modules["frappe"] = frappe
        importlib.import_module(app + ".install").after_install()
        importlib.import_module(app + ".install").after_install()
        self.assertEqual(frappe.roles, ["CC P407 Demo Manager"])

        from platform_core.sdk import Module, Registry
        catalog = Registry.current().catalog()
        self.assertEqual([(e.app, e.name, e.actions) for e in catalog], [(app, app, ("list_items",))])
        module_class = frappe.get_attr(catalog[0].module_class)
        self.assertTrue(issubclass(module_class, Module))
        self.assertEqual(hooks.app_module_screens, [{"id": "cc_p407_demo_item", "title": "Cc P407 Demo Item"}])

        frappe.conf = {"sdk_enabled_apps": []}
        self.assertEqual(Registry.current().catalog(), ())

    def test_b_generated_tests_pass_without_changes(self):
        app = "cc_p407_tests"
        _, written = scaffold(self.tmp, app, "--sdk-module")
        sys.path.insert(0, written["path"])
        self.addCleanup(sys.path.remove, written["path"])
        self.addCleanup(lambda: [sys.modules.pop(n) for n in list(sys.modules) if n.split(".")[0] == app])
        suite = unittest.defaultTestLoader.discover(os.path.join(written["path"], app, "tests"),
                                                    top_level_dir=written["path"])
        report = io.StringIO()
        outcome = unittest.TextTestRunner(stream=report, verbosity=2).run(suite)
        self.assertTrue(outcome.wasSuccessful(), report.getvalue())
        self.assertEqual((outcome.testsRun, len(outcome.skipped)), (6, 0), report.getvalue())

    def test_c_without_the_option_the_output_is_unchanged(self):
        files = scaffold_files(check_params(PLAIN))
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        self.assertEqual(digest, PLAIN_DIGEST)
        _, written = scaffold(self.tmp, "cc_p407_plain", title=PLAIN["app_title"])
        self.assertNotIn("cc_p407_plain/module.py", written["files"])
        self.assertEqual(sorted(files), written["files"])


if __name__ == "__main__":
    unittest.main()
