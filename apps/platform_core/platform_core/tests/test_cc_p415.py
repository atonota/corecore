# SPDX-License-Identifier: MIT
"""CC-P415: the module check reports six enterprise requirements with evidence.

1 company isolation, 2 server permission and audit, 3 API and webhook, 4 translation,
5 export and retention, 6 data kept after closing. Each case writes its own fake module and runs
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

COMPLETE_MODULE = """
from datetime import timedelta

from platform_core.sdk import Module

def list_notes():
	return []

def count_notes():
	return {}

class NotesModule(Module):
	actions = ("list_notes", "count_notes")
	audited_actions = ("count_notes",)
	api_methods = {"list_notes": "APP.notes.list_notes", "count_notes": "APP.notes.count_notes"}
	webhook_events = ("note.counted",)
	retention_days = 365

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
		for row in self.list_notes():
			if row["created"] < cutoff:
				self._context.delete(row["name"])
"""

# CC-P415-A: the module cannot export its data.
NO_EXPORT = COMPLETE_MODULE.replace("\tdef export_data(self):\n\t\treturn self.list_notes()\n", "")


class EnterpriseRequirementTest(TestCase):
	def _app(self, app: str, module_source: str) -> None:
		folder = tempfile.TemporaryDirectory(prefix="cc-p415-")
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

	def test_module_without_export_misses_fifth_requirement(self):
		self._app("cc_p415_no_export", NO_EXPORT)
		code, report = self._run("cc_p415_no_export")
		self.assertEqual(code, 1, report)
		self.assertIn("requirement 5 export and retention: missing", report)
		self.assertIn("Add export_data() to NotesModule.", report)
		lines = {line.split(" ")[1]: line for line in report.splitlines() if line.startswith("requirement ")}
		for number in ("1", "2", "3", "4"):
			self.assertIn(": pass - ", lines[number])
		self.assertEqual(report.count(": missing"), 2, report)
		self.assertIn("requirement 6 data kept after closing: missing", report)

	def test_complete_module_prints_evidence_for_each_requirement(self):
		self._app("cc_p415_complete", COMPLETE_MODULE)
		code, report = self._run("cc_p415_complete")
		self.assertEqual(code, 0, report)
		expected = {
			1: "company isolation: pass - notes: list_notes, count_notes return only Check Company A records",
			2: "server permission and audit: pass - notes: list_notes, count_notes refuse without permission; "
				"count_notes writes an audit event",
			3: "API and webhook: pass - notes: API cc_p415_complete.notes.list_notes, "
				"cc_p415_complete.notes.count_notes; webhook note.counted",
			4: "translation: pass - 1 Turkish rows in cc_p415_complete/translations/tr.csv",
			5: "export and retention: pass - notes: export_data returns 2 Check Company A records; "
				"delete_expired removes REC-A-OLD after 365 days",
			6: "data kept after closing: pass - notes: closing refuses every action; "
				"export_data returns the same 2 records afterwards",
		}
		for number, line in expected.items():
			self.assertIn(f"requirement {number} {line}", report)
