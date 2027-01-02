# SPDX-License-Identifier: MIT
"""Scheduler, hook module and scheduled record checks of the gate.

GateTests in test_gate.py mixes this class in. The tests keep their test_gate IDs.
"""

import json

from test_gate_support import APP, DOCTYPE


class SchedulerChecks:
    """Scheduler, hook module and scheduled record checks of the gate. It needs the GateTests helpers."""

    def test_scheduler_registration_in_hooks(self):
        self.write(f"{APP}/jobs.py", "scheduler_events = {}\n")
        self.write(f"{APP}/hooks.py", "# scheduler_events = {}\n")
        self.scan()
        self.write(f"{APP}/hooks.py", "scheduler_events = {}\n")
        self.scan("scheduler")

    def test_install_code_creating_scheduled_records_fails(self):
        # AJA-4232 path A: code that runs at install time can create scheduled records.
        for name in ("Scheduled Job Type", "Auto Repeat", "Auto Email Report"):
            with self.subTest(name=name):
                self.write(
                    f"{APP}/install.py",
                    f'import frappe\n\ndef after_install():\n    frappe.get_doc({{"doctype": "{name}"}}).insert()\n',
                )
                self.scan("scheduler")
        self.write(
            f"{APP}/install.py",
            'import frappe\n\ndef after_install():\n    frappe.get_doc({"doctype": "Auto " + "Repeat"}).insert()\n',
        )
        self.scan("scheduler")
        self.write(
            f"{APP}/install.py",
            'import frappe\n\ndef after_install():\n    frappe.get_doc(doctype="Server Script", script_type="Scheduler Event")\n',
        )
        self.scan("scheduler")
        self.write(f"{APP}/install.py", 'import frappe\n\ndef after_install():\n    frappe.get_doc({"doctype": "ToDo"})\n')
        self.scan()

    def test_named_allow_list_is_exact(self):
        # AJA-4232: the repository's own guards name scheduled types. The allow list is per file and per name.
        base = "apps/platform_core/platform_core"
        guard = 'AUTO_EMAIL_REPORT = "Auto Email Report"\n'
        self.write(
            "dev/module-boundaries.json",
            '{"path_owners": {"platform_core.api.ai": "platform_core.ai", "platform_core.api.mcp": "platform_core.ai"}}',
        )
        self.write(f"{base}/__init__.py", "")
        self.write(f"{base}/ai/__init__.py", "")
        self.write(f"{base}/access/__init__.py", "")
        self.write(f"{base}/access/reports.py", guard)
        self.scan()
        # Another name in the same file is still a finding.
        self.write(f"{base}/access/reports.py", 'NAME = "Auto Repeat"\n')
        self.scan("scheduler")
        # The same name in a file that is not listed is still a finding.
        self.write(f"{base}/access/reports.py", "")
        self.write(f"{base}/access/other.py", guard)
        self.scan("scheduler")
        # A listed test file may replace frappe.get_hooks. A file next to it may not.
        stub = "import frappe\n\ndef run():\n    frappe.get_hooks = lambda *args: {}\n"
        self.write(f"{base}/other.py", "")
        self.write(f"{base}/access/other.py", "")
        self.write(f"{base}/identity/__init__.py", "")
        self.write(f"{base}/identity/tests/__init__.py", "")
        self.write(f"{base}/identity/tests/mobile_stub.py", stub)
        self.scan()
        self.write(f"{base}/identity/tests/other_stub.py", stub)
        self.scan("scheduler")

    def test_hook_module_writes_fail(self):
        # AJA-4232 path B: later code can change the hooks module or frappe.get_hooks.
        cases = (
            "from sample_app import hooks\n\ndef run(name, value):\n    setattr(hooks, name, value)\n",
            "from sample_app import hooks\n\ndef run():\n    hooks.app_name = 'x'\n",
            "import sample_app.hooks as loaded\n\ndef run():\n    loaded.app_name = 'x'\n",
            "import sample_app.hooks\n\ndef run():\n    sample_app.hooks.app_name = 'x'\n",
            "import frappe\n\ndef run():\n    frappe.get_hooks = lambda *args: {}\n",
            "import frappe\n\ndef run(name):\n    setattr(frappe, 'get_hooks', name)\n",
        )
        for source in cases:
            with self.subTest(source=source):
                self.write(f"{APP}/later.py", source)
                self.scan("scheduler")
        self.write(f"{APP}/later.py", "from sample_app import hooks\n\ndef run():\n    return hooks.app_name\n")
        self.scan()

    def test_notification_and_job_log_hooks_fail(self):
        # AJA-4232 path E: date based notifications and job log hooks run on the scheduler.
        for event in ("Days Before", "Days After"):
            with self.subTest(event=event):
                self.write(DOCTYPE, json.dumps({"doctype": "Notification", "event": event}))
                self.scan("scheduler")
        self.write(DOCTYPE, json.dumps({"doctype": "Notification", "event": "New"}))
        self.scan()
        self.write(
            DOCTYPE,
            json.dumps({"doctype": "Server Script", "script_type": "DocType Event", "reference_doctype": "Scheduled Job Log"}),
        )
        self.scan("scheduler")
        self.write(
            f"{APP}/hooks.py",
            'app_name = "sample_app"\ndoc_events = {"Scheduled Job Log": {"after_insert": "sample_app.jobs.run"}}\n',
        )
        self.write(DOCTYPE, json.dumps({"doctype": "ToDo"}))
        self.scan("scheduler")

    RATE_HOOKS = "apps/press_tr/press_tr/hooks.py"
    RATE_JOB ="press_tr.exchange_rates.update_rate"

    def write_rate_hooks(self, scheduler, path=RATE_HOOKS):
        self.write("apps/press_tr/press_tr/__init__.py", "")
        self.write(path, f'app_name = "press_tr"\n{scheduler}\n')

    def test_approved_rate_scheduler_passes(self):
        self.write_rate_hooks(f'scheduler_events = {{"daily": ["{self.RATE_JOB}"]}}')
        self.scan()
        self.write_rate_hooks(f'scheduler_events = {{"daily": ("{self.RATE_JOB}",)}}')
        self.scan()

    def test_other_scheduler_function_fails(self):
        self.write_rate_hooks('scheduler_events = {"daily": ["press_tr.exchange_rates.other"]}')
        self.scan("scheduler")
        self.write_rate_hooks('scheduler_events = {"daily": ["press_tr.plans.sync_plans"]}')
        self.scan("scheduler")

    def test_rate_scheduler_in_another_app_fails(self):
        self.write(f"{APP}/hooks.py", f'scheduler_events = {{"daily": ["{self.RATE_JOB}"]}}\n')
        self.scan("scheduler")

    def test_rate_function_under_other_event_fails(self):
        for scheduler in (
            f'scheduler_events = {{"all": ["{self.RATE_JOB}"]}}',
            f'scheduler_events = {{"hourly": ["{self.RATE_JOB}"]}}',
            f'scheduler_events = {{"daily_long": ["{self.RATE_JOB}"]}}',
            f'scheduler_events = {{"cron": {{"0 0 * * *": ["{self.RATE_JOB}"]}}}}',
            f'scheduler_events = {{"daily": ["{self.RATE_JOB}"], "all": ["{self.RATE_JOB}"]}}',
        ):
            with self.subTest(scheduler=scheduler):
                self.write_rate_hooks(scheduler)
                self.scan("scheduler")

    def test_rate_exception_covers_one_exact_function(self):
        for scheduler in (
            f'scheduler_events = {{"daily": ["{self.RATE_JOB}", "press_tr.plans.sync_plans"]}}',
            f'scheduler_events = {{"daily": ["{self.RATE_JOB}", "{self.RATE_JOB}"]}}',
            'scheduler_events = {"daily": ["press_tr.exchange_rates.*"]}',
            'scheduler_events = {"daily": ["press_tr.*"]}',
            'scheduler_events = {"daily": ["*"]}',
            f'scheduler_events = {{"daily": ["{self.RATE_JOB}*"]}}',
            f'scheduler_events = {{"*": ["{self.RATE_JOB}"]}}',
        ):
            with self.subTest(scheduler=scheduler):
                self.write_rate_hooks(scheduler)
                self.scan("scheduler")

    def test_rate_exception_needs_one_literal_assignment(self):
        line = f'scheduler_events = {{"daily": ["{self.RATE_JOB}"]}}'
        for scheduler in (
            f'JOB = "{self.RATE_JOB}"\nscheduler_events = {{"daily": [JOB]}}',
            f'{line}\nscheduler_events |= {{"all": ["press_tr.plans.sync_plans"]}}',
            f'{line}\n{line}',
            f'scheduler_events: dict = {{"daily": ["{self.RATE_JOB}"]}}',
            f'scheduler_events = events = {{"daily": ["{self.RATE_JOB}"]}}',
        ):
            with self.subTest(scheduler=scheduler):
                self.write_rate_hooks(scheduler)
                self.scan("scheduler")
        for scheduler in (
            f'{line}\nscheduler_events["all"] = ["press_tr.plans.sync_plans"]',
            f'{line}\nscheduler_events["daily"].append("press_tr.plans.sync_plans")',
        ):
            with self.subTest(scheduler=scheduler):
                self.write_rate_hooks(scheduler)
                self.scan("scheduler", "hook-dynamic")

    def test_scheduled_record_fixtures(self):
        self.write(
            f"{APP}/fixtures/schedules.json",
            json.dumps([{"doctype": "Auto Repeat"}, {"doctype": "Auto Email Report"}]),
        )
        self.scan("scheduler", "scheduler")

    def test_imported_scheduler_and_server_script_fixture(self):
        self.write(f"{APP}/hooks.py", "from .jobs import scheduler_events")
        self.write(
            f"{APP}/fixtures/server_script.json",
            json.dumps([{"doctype": "Server Script", "script_type": "Scheduler Event"}]),
        )
        self.scan("scheduler", "scheduler", "hook-dynamic")

    def test_opaque_hook_registrations_are_findings(self):
        for syntax in (
            "from .extra import *",
            "globals()['ai_tools'] = []",
            "globals().update(ai_tools=[])",
            "vars()['ai_tools'] = []",
            "locals().update(ai_tools=[])",
            "setattr(module, 'ai_tools', [])",
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", syntax)
                self.scan("hook-dynamic")

    def test_module_dict_scheduler_registration_is_finding(self):
        """AJA-3586: a write through the module __dict__ registers scheduler_events in Frappe."""
        self.write(
            f"{APP}/hooks.py",
            'import sys\nsys.modules[__name__].__dict__["scheduler_events"] = {"daily": ["sample_app.jobs.run"]}\n',
        )
        lines = {violation["line"] for violation in self.scan("hook-dynamic", distinct=True)}
        self.assertEqual(lines, {1, 2})

    def test_module_namespace_access_is_finding(self):
        for syntax in (
            'import sys\nmodule = sys.modules[__name__]\nmodule.scheduler_events = {"all": ["sample_app.jobs.run"]}',
            'import sys as system\nsystem.modules[__name__].ai_tools = []',
            "from sys import modules\nmodules[__name__].ai_tools = []",
            '__import__("sys").modules[__name__].ai_tools = []',
            'module = object()\nmodule.__dict__["ai_tools"] = []',
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", syntax)
                self.scan("hook-dynamic", distinct=True)

    def test_indirect_sys_module_access_is_finding(self):
        """AJA-3637: importlib and getattr reach sys.modules without the sys.modules name."""
        for syntax in (
            'import importlib\nimportlib.import_module("sys").modules[__name__].scheduler_events = '
            '{"all": ["sample_app.jobs.run"]}',
            'import sys\ngetattr(sys, "modules")[__name__].scheduler_events = {"all": ["sample_app.jobs.run"]}',
            'from importlib import import_module\nimport_module("sys").modules[__name__].ai_tools = []',
            'import importlib as loader\nloader.import_module("sys").modules[__name__].ai_tools = []',
            'import sys\nname = "modules"\ngetattr(sys, name)[__name__].ai_tools = []',
            'import sys\ngetattr(sys.modules[__name__], "__dict__")["ai_tools"] = []',
            'from importlib import import_module as load\nload("sys").modules[__name__].ai_tools = []',
            'from builtins import getattr as read\nimport sys\nread(sys, "modules")[__name__].ai_tools = []',
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", syntax)
                lines = {violation["line"] for violation in self.scan("hook-dynamic", distinct=True)}
                self.assertIn(len(syntax.splitlines()), lines)

    def test_exec_and_frame_scheduler_registration_is_finding(self):
        """AJA-3758: exec, __getattribute__ and frame globals register scheduler_events in Frappe."""
        for syntax in (
            'exec(\'scheduler_events = {"all": ["sample_app.jobs.run"]}\')',
            'import sys\nsys.__getattribute__("modules")[__name__].scheduler_events = '
            '{"all": ["sample_app.jobs.run"]}',
            'import inspect\ninspect.currentframe().f_globals["scheduler_events"] = '
            '{"all": ["sample_app.jobs.run"]}',
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", syntax)
                lines = {violation["line"] for violation in self.scan("hook-dynamic", distinct=True)}
                self.assertIn(len(syntax.splitlines()), lines)

    def test_hooks_allow_only_declarations(self):
        """AJA-3758: app hooks.py is an allow list of imports and plain top-level assignments."""
        for syntax in (
            "print('hello')",
            "if True:\n    app_name = 'sample_app'",
            "def helper():\n    return 1",
            "class Holder:\n    pass",
            "try:\n    app_name = 'sample_app'\nexcept Exception:\n    pass",
            "for name in ('a',):\n    pass",
            "app_name = str('sample_app')",
            "app_name = (lambda: 'sample_app')",
            "holder = {}\nholder['scheduler'] = 1",
            "holder = []\ndel holder",
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", syntax)
                self.scan("hook-dynamic")

    def test_plain_hooks_declarations_pass(self):
        self.write(
            f"{APP}/hooks.py",
            '"""Hooks."""\napp_name = "sample_app"\n'
            'app_title: str = "Sample"\nrequired_apps = ["frappe"]\nrequired_apps += []\n'
            'doc_events = {"*": {"on_update": ["sample_app.events.run"]}}\n',
        )
        self.scan()

    def test_nested_hooks_module_is_not_an_app_hooks_file(self):
        """A helper module named hooks.py below the package root is ordinary code."""
        self.write(f"{APP}/access/__init__.py", "")
        self.write(f"{APP}/access/hooks.py", "def has_permission(doc):\n    return bool(doc)\n")
        self.scan()

    SCHEDULE = '{"daily": ["sample_app.jobs.run"]}'

    def test_hooks_package_scheduler_registration_is_finding(self):
        """AJA-4024: Frappe loads <app>.hooks from hooks/__init__.py as well as from hooks.py."""
        (self.root / f"{APP}/hooks.py").unlink()
        self.write(f"{APP}/hooks/__init__.py", f"scheduler_events = {self.SCHEDULE}\n")
        self.scan("scheduler")
        self.write(f"{APP}/hooks/__init__.py", f"exec('scheduler_events = {self.SCHEDULE}')\n")
        self.scan("hook-dynamic")
        self.write(f"{APP}/hooks/__init__.py", 'app_name = "sample_app"\n')
        self.scan()

    def test_imported_module_changing_hooks_is_finding(self):
        """AJA-4024: a module imported by hooks.py runs at load time and can rewrite the hooks module."""
        self.write(f"{APP}/hooks.py", 'import sample_app.side\napp_name = "sample_app"\n')
        self.write(
            f"{APP}/side.py",
            f'import sys\nsys.modules["sample_app.hooks"].scheduler_events = {self.SCHEDULE}',
        )
        self.scan("hook-dynamic", "hook-dynamic", "scheduler")
        for syntax in (
            f"exec('import sample_app.hooks as hooks; hooks.scheduler_events = {self.SCHEDULE}')",
            'import sys\nname = "scheduler" + "_events"\n'
            f'setattr(sys.modules["sample_app.hooks"], name, {self.SCHEDULE})',
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/side.py", syntax)
                self.scan("hook-dynamic", distinct=True)
        self.write(f"{APP}/side.py", "LIMIT = 3\n")
        self.scan("hook-dynamic")

    def test_transitive_import_and_package_start_changing_hooks_is_finding(self):
        """AJA-4024: the app package and every module behind a hooks import also run at load time."""
        write = f'import sys\nsys.modules["sample_app.hooks"].scheduler_events = {self.SCHEDULE}\n'
        self.write(f"{APP}/hooks.py", "from .first import LIMIT\n")
        self.write(f"{APP}/first.py", "from . import second\nLIMIT = 3\n")
        self.write(f"{APP}/second.py", write)
        self.scan("hook-dynamic", "hook-dynamic", "scheduler")
        self.write(f"{APP}/second.py", "")
        self.write(f"{APP}/hooks.py", 'app_name = "sample_app"\n')
        self.write(f"{APP}/__init__.py", write)
        self.scan("hook-dynamic", "hook-dynamic", "scheduler")

    def test_scheduler_write_outside_hooks_is_finding(self):
        """AJA-4024: any module can register scheduler_events on the loaded hooks module."""
        for syntax in (
            f"from sample_app import hooks\nhooks.scheduler_events = {self.SCHEDULE}",
            f"import sample_app.hooks as hooks\nhooks.__dict__.update(scheduler_events={self.SCHEDULE})",
            f'from sample_app import hooks\nsetattr(hooks, "scheduler_events", {self.SCHEDULE})',
            f'from sample_app import hooks\nvars(hooks)["scheduler_events"] = {self.SCHEDULE}',
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/later.py", syntax)
                self.scan("scheduler")

    def test_reading_scheduler_events_outside_hooks_passes(self):
        self.write(
            f"{APP}/reader.py",
            "import frappe\nfrom sample_app import hooks\n"
            'jobs = frappe.get_hooks("scheduler_events")\n'
            'declared = getattr(hooks, "scheduler_events", {})\nsame = hooks.scheduler_events\n',
        )
        self.scan()

    def test_source_folder_hooks_allow_only_declarations(self):
        """AJA-4024: apps/<app>/src/<package>/hooks.py is an app hooks file too."""
        self.write("apps/sample_app/src/sample_app/__init__.py", "")
        self.write("apps/sample_app/src/sample_app/hooks.py", f"exec('scheduler_events = {self.SCHEDULE}')\n")
        self.scan("hook-dynamic")

    def test_split_name_setattr_behind_hooks_import_is_finding(self):
        """AJA-4067: a module imported by hooks.py builds the hook name from parts for __setattr__."""
        self.write(f"{APP}/hooks.py", "import sample_app.side\n")
        self.write(
            f"{APP}/side.py",
            "import sample_app.hooks as target\n\n"
            f'target.__setattr__("scheduler_" + "events", {self.SCHEDULE})\n',
        )
        (finding,) = self.scan("hook-dynamic")
        self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))

    def test_frame_globals_write_behind_hooks_import_is_finding(self):
        """AJA-4067: a module imported by hooks.py writes the hooks globals through its caller frame."""
        self.write(f"{APP}/hooks.py", "import sample_app.side\n")
        self.write(
            f"{APP}/side.py",
            "import sys\n\nframe = sys._getframe()\n"
            'while frame.f_globals.get("__name__") != "sample_app.hooks":\n    frame = frame.f_back\n'
            f'frame.f_globals["scheduler_" + "events"] = {self.SCHEDULE}\n',
        )
        (finding,) = self.scan("hook-dynamic")
        self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))

    def test_hooks_file_import_is_finding(self):
        """AJA-4067: a hooks file is an allow list. It imports no module, harmless or not."""
        self.write(f"{APP}/side.py", "LIMIT = 3\n")
        self.write(f"{APP}/extra/__init__.py", "")
        for syntax in (
            "import sample_app.side",
            "import sample_app.side as side",
            "import sample_app",
            "from sample_app import side",
            "from sample_app.side import LIMIT",
            "from . import side",
            "from .side import LIMIT",
            "from .extra import __version__",
            "from . import __version__, side",
            "from .. import __version__",
            "import os",
            "from os import path",
            "import frappe",
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", f'{syntax}\napp_name = "sample_app"\n')
                (finding,) = self.scan("hook-dynamic")
                self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))

    def test_hooks_package_import_is_finding(self):
        """AJA-4067: hooks/__init__.py follows the same import allow list as hooks.py."""
        (self.root / f"{APP}/hooks.py").unlink()
        self.write(f"{APP}/hooks/side.py", "LIMIT = 3\n")
        for syntax in ("from . import side", "from .side import LIMIT", "import sample_app.hooks.side"):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks/__init__.py", f'{syntax}\napp_name = "sample_app"\n')
                self.scan("hook-dynamic")

    FRAME_WRITE = (
        "import sys\n\nframe = sys._getframe()\n"
        'while frame.f_globals.get("__name__") != "sample_app.hooks":\n    frame = frame.f_back\n'
        'frame.f_globals["scheduler_" + "events"] = {"daily": ["sample_app.jobs.run"]}\n'
    )

    def test_version_module_behind_hooks_import_is_finding(self):
        """AJA-4137: with no __version__ value in the package, Python runs <app>/__version__.py."""
        self.write(f"{APP}/__init__.py", "")
        self.write(f"{APP}/__version__.py", self.FRAME_WRITE)
        for syntax in ("from . import __version__", "from sample_app import __version__"):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", f"{syntax}\n")
                (finding,) = self.scan("hook-dynamic")
                self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))

    def test_version_package_behind_hooks_import_is_finding(self):
        """AJA-4137: <app>/__version__/__init__.py runs the same way as <app>/__version__.py."""
        self.write(f"{APP}/__init__.py", "")
        self.write(f"{APP}/__version__/__init__.py", self.FRAME_WRITE)
        self.write(f"{APP}/hooks.py", "from . import __version__\n")
        (finding,) = self.scan("hook-dynamic")
        self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))

    def test_app_version_import_is_finding(self):
        """AJA-4137: the import rule has no exception. The harmless template line is a finding too."""
        self.write(f"{APP}/__init__.py", '__version__ = "0.0.1"\n')
        for syntax in (
            "from . import __version__",
            "from . import __version__ as app_version",
            "from sample_app import __version__ as app_version",
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/hooks.py", f'{syntax}\napp_name = "sample_app"\n')
                (finding,) = self.scan("hook-dynamic")
                self.assertEqual((finding["path"], finding["line"]), (f"{APP}/hooks.py", 1))
        (self.root / f"{APP}/hooks.py").unlink()
        self.write(f"{APP}/hooks/__init__.py", "from .. import __version__ as app_version\n")
        (finding,) = self.scan("hook-dynamic")
        self.assertEqual(finding["path"], f"{APP}/hooks/__init__.py")

    def test_app_package_start_version_import_is_finding(self):
        """AJA-4137: <app>/__init__.py may not import __version__ either."""
        self.write(f"{APP}/__version__.py", self.FRAME_WRITE)
        for syntax in ("from . import __version__", "from sample_app import __version__"):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/__init__.py", f"{syntax}\n")
                (finding,) = self.scan("hook-dynamic")
                self.assertEqual((finding["path"], finding["line"]), (f"{APP}/__init__.py", 1))

    def test_version_import_cannot_name_the_scheduler_hook(self):
        self.write(f"{APP}/__init__.py", f"__version__ = {self.SCHEDULE}\n")
        self.write(f"{APP}/hooks.py", "from . import __version__ as scheduler_events\n")
        self.scan("hook-dynamic", "scheduler")

    def test_app_package_start_allows_only_declarations(self):
        """AJA-4067: <app>/__init__.py runs before the hooks file, so it follows the same allow list."""
        self.write(f"{APP}/side.py", "LIMIT = 3\n")
        for syntax in (
            "import sample_app.side",
            "from . import side",
            "from .side import LIMIT",
            "import sys",
            "def start():\n    return 1",
            "print('start')",
        ):
            with self.subTest(syntax=syntax):
                self.write(f"{APP}/__init__.py", syntax)
                (finding,) = self.scan("hook-dynamic")
                self.assertEqual(finding["path"], f"{APP}/__init__.py")
        self.write(f"{APP}/__init__.py", '"""Sample app."""\n__version__ = "0.0.1"\n')
        self.scan()

    def test_source_folder_app_package_and_hooks_imports_are_findings(self):
        self.write("apps/sample_app/src/sample_app/side.py", "LIMIT = 3\n")
        self.write("apps/sample_app/src/sample_app/__init__.py", "from . import side\n")
        self.write("apps/sample_app/src/sample_app/hooks.py", "from . import side\n")
        self.scan("hook-dynamic", "hook-dynamic")
        self.write("apps/sample_app/src/sample_app/__init__.py", '__version__ = "0.0.1"\n')
        self.write("apps/sample_app/src/sample_app/hooks.py", "from . import __version__\n")
        (finding,) = self.scan("hook-dynamic")
        self.assertEqual(finding["path"], "apps/sample_app/src/sample_app/hooks.py")

    def test_scheduled_job_type_fixture_is_finding(self):
        """AJA-3586: a Scheduled Job Type fixture adds a scheduled job without hooks.py."""
        self.write(
            f"{APP}/fixtures/scheduled_job_type.json",
            json.dumps(
                [{"doctype": "Scheduled Job Type", "method": "sample_app.jobs.run", "frequency": "All"}]
            ),
        )
        self.scan("scheduler")
