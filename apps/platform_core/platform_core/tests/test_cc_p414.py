# SPDX-License-Identifier: MIT
"""CC-P414: one command checks a module's manifest, version, permissions, companies, closing and translations.

Each case writes its own fake app into its own temporary folder and runs the command entry point
`main`, the same call `python -m platform_core.sdk.module_check <app>` makes.
"""

import contextlib
import io
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest import TestCase

from platform_core.sdk.module_check import main

GOOD_MODULE = """
from platform_core.sdk import Module

def notes_api():
	return []

class NotesModule(Module):
	actions = ("list_notes", "count_notes")
	# CC-P415: the six enterprise requirements.
	audited_actions = ("count_notes",)
	api_methods = {"list_notes": "APP.notes.notes_api", "count_notes": "APP.notes.notes_api"}
	webhook_events = ("note.counted",)
	retention_days = 30

	def __init__(self, context):
		self._context = context

	@classmethod
	def for_check(cls, context):
		return cls(context)

	def permitted(self, action):
		return self._context.has_permission(action)

	def list_notes(self):
		return [row for row in self._context.records() if row["company"] == self._context.company]

	def count_notes(self):
		self._context.audit("count_notes")
		return {"count": len(self.list_notes())}

	def export_data(self):
		return self.list_notes()

	def delete_expired(self, cutoff):
		[self._context.delete(row["name"]) for row in self.list_notes() if row["created"] < cutoff]
"""

# CC-P414-B: `count_notes` skips the permission check.
OPEN_ACTION = GOOD_MODULE.replace(
	"return self._context.has_permission(action)",
	"return action == 'count_notes' or self._context.has_permission(action)",
)
# CC-P414-C: `list_notes` returns the records of every company.
OTHER_COMPANY = GOOD_MODULE.replace(
	'[row for row in self._context.records() if row["company"] == self._context.company]',
	"self._context.records()",
)


class ModuleCheckCommandTest(TestCase):
	def _app(self, app: str, module_source: str) -> None:
		folder = tempfile.TemporaryDirectory(prefix="cc-p414-")
		self.addCleanup(folder.cleanup)
		root = Path(folder.name)
		package = root / app
		(package / "translations").mkdir(parents=True)
		(package / "__init__.py").write_text("", encoding="utf-8")
		(package / "notes.py").write_text(textwrap.dedent(module_source).replace("APP", app), encoding="utf-8")
		(package / "hooks.py").write_text(
			f'sdk_modules = [{{"name": "notes", "version": "1.0.0", '
			f'"actions": ["list_notes", "count_notes"], "module_class": "{app}.notes.NotesModule"}}]\n',
			encoding="utf-8",
		)
		(package / "translations" / "tr.csv").write_text("Notes,Notlar,\n", encoding="utf-8")
		(root / "pyproject.toml").write_text('[tool.platform_core]\nsdk = ">=1.0.0,<2.0.0"\n', encoding="utf-8")
		sys.path.insert(0, str(root))
		self.addCleanup(sys.path.remove, str(root))
		self.addCleanup(lambda: [sys.modules.pop(name) for name in list(sys.modules) if name.split(".")[0] == app])

	def _run(self, app: str) -> tuple[int, str]:
		output = io.StringIO()
		with contextlib.redirect_stdout(output):
			code = main([app])
		return code, output.getvalue()

	def test_good_module_passes(self):
		self._app("cc_p414_good", GOOD_MODULE)
		code, report = self._run("cc_p414_good")
		self.assertEqual(code, 0, report)
		for check in ("manifest", "version", "permission", "company", "closing", "translation"):
			self.assertIn(f"{check}: pass", report)
		self.assertIn("scope: notes 1.0.0 (list_notes, count_notes)", report)
		self.assertIn("fake adapters: pass", report)
		self.assertIn("real adapters: not_run", report)

	def test_action_without_permission_check_fails_with_its_name(self):
		self._app("cc_p414_open", OPEN_ACTION)
		code, report = self._run("cc_p414_open")
		self.assertEqual(code, 1)
		self.assertIn("permission: fail", report)
		self.assertIn("Action 'count_notes' runs without permission.", report)
		self.assertNotIn("'list_notes' runs without permission", report)

	def test_record_of_other_company_fails(self):
		self._app("cc_p414_leak", OTHER_COMPANY)
		code, report = self._run("cc_p414_leak")
		self.assertEqual(code, 1)
		self.assertIn("company: fail", report)
		self.assertIn("Action 'list_notes' returns a record of another company.", report)

	def test_missing_translation_and_network_call_tell_what_to_do(self):
		self._app("cc_p414_net", GOOD_MODULE.replace(
			"return {\"count\"", "__import__('socket').create_connection(('example.test', 443))\n\t\treturn {\"count\""))
		Path(sys.path[0], "cc_p414_net", "translations", "tr.csv").write_text(
			"Notes,,\n", encoding="utf-8")
		code, report = self._run("cc_p414_net")
		self.assertEqual(code, 1)
		self.assertIn("Action 'count_notes' reaches the network.", report)
		self.assertIn("Translate 'Notes' in cc_p414_net/translations/tr.csv.", report)
