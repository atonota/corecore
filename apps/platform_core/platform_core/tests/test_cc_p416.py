# SPDX-License-Identifier: MIT
"""CC-P416: the en-GB SDK guide installs a first module, and the heading check finds missing sections.

CC-P416-A runs every shell block of GETTING_STARTED.md in an empty bench folder. A stand-in `bench`
command represents the trial site: it records installed apps and site settings in files. Then
`Registry.current()`, the call every request makes, must list and open the new module.
CC-P416-B adds a section to the English README and expects the check to name it for Turkish.
"""

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from platform_core.sdk import Registry
from platform_core.sdk.doc_headings import compare, main

SDK = Path(__file__).resolve().parents[1] / "sdk"
APP_ROOT = SDK.parents[1]

# Stand-in for the bench command of a blank trial site. It writes what install-app and set-config change.
FAKE_BENCH = """#!/bin/sh
set -e
[ "$1" = pip ] && exit 0
[ "$1" = --site ] || { echo "unsupported: $*" >&2; exit 2; }
site="sites/$2"
[ -d "$site" ] || { echo "no site $2" >&2; exit 1; }
case "$3" in
install-app) [ -d "apps/$4/$4" ] && grep -Fxq "$4" sites/apps.txt || exit 1; echo "$4" >> "$site/apps.txt";;
set-config) printf '%s\\t%s\\n' "$4" "$5" >> "$site/config.tsv";;
list-apps) cat "$site/apps.txt";;
*) echo "unsupported: $*" >&2; exit 2;;
esac
"""


def _shell_blocks(text: str) -> list[str]:
	return re.findall(r"^```bash\n(.*?)^```", text, flags=re.MULTILINE | re.DOTALL)


class TrialSiteFrappe:
	"""Stand-in for the frappe module on the trial site: it reads what the bench stand-in wrote."""

	def __init__(self, site: Path) -> None:
		self._site = site
		self.logger = Mock()
		self.conf = {}
		for line in (site / "config.tsv").read_text(encoding="utf-8").splitlines():
			key, setting = line.split("\t")
			self.conf[key] = json.loads(setting)

	def get_installed_apps(self) -> list[str]:
		return (self._site / "apps.txt").read_text(encoding="utf-8").split()

	def get_hooks(self, name: str, app_name: str):
		return getattr(importlib.import_module(f"{app_name}.hooks"), name, None)

	def get_attr(self, path: str):
		module_path, _separator, attribute = path.rpartition(".")
		return getattr(importlib.import_module(module_path), attribute)

	def has_permission(self, doctype: str, ptype: str) -> bool:
		return doctype == "ToDo" and ptype == "read"

	def get_list(self, doctype: str, fields: list[str]) -> list[dict]:
		return [{"name": "TODO-1", "description": "First note"}]


class GettingStartedTest(TestCase):
	def _bench(self) -> Path:
		folder = tempfile.TemporaryDirectory(prefix="cc-p416-")
		self.addCleanup(folder.cleanup)
		bench = Path(folder.name)
		(bench / "bin").mkdir()
		(bench / "sites" / "trial.localhost").mkdir(parents=True)
		(bench / "sites" / "apps.txt").write_text("frappe\nplatform_core\n", encoding="utf-8")
		(bench / "sites" / "trial.localhost" / "apps.txt").write_text("frappe\nplatform_core\n", encoding="utf-8")
		(bench / "bin" / "bench").write_text(FAKE_BENCH, encoding="utf-8")
		(bench / "bin" / "bench").chmod(0o755)
		(bench / "env" / "bin").mkdir(parents=True)
		# Stand-in for the bench virtual environment: the interpreter that runs this test.
		(bench / "env" / "bin" / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
		(bench / "env" / "bin" / "python").chmod(0o755)
		return bench

	def test_guide_commands_run_and_module_is_installed(self):
		bench = self._bench()
		blocks = _shell_blocks((SDK / "GETTING_STARTED.md").read_text(encoding="utf-8"))
		self.assertGreaterEqual(len(blocks), 4)
		env = {**os.environ, "PATH": f"{bench / 'bin'}{os.pathsep}{os.environ['PATH']}",
			"PYTHONPATH": os.pathsep.join(filter(None, [str(APP_ROOT), os.environ.get("PYTHONPATH")])), "PYTHONDONTWRITEBYTECODE": "1"}
		reports = []
		for block in blocks:
			done = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c", block], cwd=bench, env=env,
				capture_output=True, text=True, timeout=120)
			self.assertEqual(done.returncode, 0, f"{block}\n{done.stdout}\n{done.stderr}")
			reports.append(done.stdout)
		report = "".join(reports)
		for check in ("manifest", "version", "permission", "company", "closing", "translation"):
			self.assertIn(f"{check}: pass", report)
		self.assertEqual(re.findall(r"^requirement (\d+) .*?: pass - ", report, re.MULTILINE), list("123456"))
		project = tomllib.loads((bench / "apps/hello_notes/pyproject.toml").read_text(encoding="utf-8"))["project"]
		self.assertTrue(project.get("description", "").strip(), "Flit needs the package description")
		self.assertEqual((bench / "sites/apps.txt").read_text().splitlines(), ["frappe", "platform_core", "hello_notes"])
		self.assertIn("scope: notes 1.0.0 (list_notes)", report)
		self.assertTrue(report.rstrip().endswith("hello_notes"), report)

		sys.path.insert(0, str(bench / "apps" / "hello_notes"))
		self.addCleanup(sys.path.remove, str(bench / "apps" / "hello_notes"))
		self.addCleanup(lambda: [sys.modules.pop(name) for name in list(sys.modules) if name.startswith("hello_notes")])
		frappe = TrialSiteFrappe(bench / "sites" / "trial.localhost")
		frappe.conf["hello_notes_company"] = "Example Company"
		webhooks = SimpleNamespace(publish_event=Mock())
		with patch.dict(sys.modules, {"frappe": frappe, "platform_core.sdk.webhooks": webhooks}):
			registry = Registry.current()
			self.assertEqual([f"{entry.app}.{entry.name}" for entry in registry.catalog()], ["hello_notes.notes"])
			list_notes = registry.check_permission("hello_notes.notes", "list_notes")
			self.assertEqual(list_notes(), [{"name": "TODO-1", "description": "First note"}])
			frappe.logger.return_value.info.assert_called_once_with("list_notes")
			webhooks.publish_event.assert_called_once_with("notes.listed", "Example Company", b"{}")
			notes = importlib.import_module("hello_notes.notes")
			endpoint = SimpleNamespace(call_action=Mock(return_value=[]))
			with patch.dict(sys.modules, {"platform_core.api.app_modules": endpoint}):
				self.assertEqual(notes.list_notes(), [])
			endpoint.call_action.assert_called_once_with("hello_notes.notes", "list_notes")
			with self.assertRaises(PermissionError):
				notes.Notes().delete_expired(None)
			with self.assertRaises(PermissionError):
				registry.check_permission("hello_notes.notes", "delete_expired")
			with patch.object(frappe, "has_permission", return_value=False), self.assertRaises(PermissionError):
				registry.check_permission("hello_notes.notes", "list_notes")


class HeadingCheckTest(TestCase):
	def test_english_and_turkish_documents_have_the_same_headings(self):
		problems = compare((SDK / "README.md").read_text(encoding="utf-8"), (SDK / "README.tr.md").read_text(encoding="utf-8"))
		self.assertEqual(problems, [])
		self.assertEqual(main([str(SDK)]), 0)

	def test_new_english_section_is_reported_missing_in_turkish(self):
		english = (SDK / "README.md").read_text(encoding="utf-8")
		turkish = (SDK / "README.tr.md").read_text(encoding="utf-8")
		english += "\n<!-- section: audit-trail -->\n## Audit trail\n\nEvery action writes an audit entry.\n"
		self.assertEqual(compare(english, turkish), ["Missing in Turkish: '## Audit trail' (section audit-trail)."])

		folder = tempfile.TemporaryDirectory(prefix="cc-p416-")
		self.addCleanup(folder.cleanup)
		Path(folder.name, "README.md").write_text(english, encoding="utf-8")
		Path(folder.name, "README.tr.md").write_text(turkish, encoding="utf-8")
		with patch("sys.stdout") as output:
			self.assertEqual(main([folder.name]), 1)
		printed = "".join(call.args[0] for call in output.write.call_args_list)
		self.assertIn("README.md: Missing in Turkish: '## Audit trail' (section audit-trail).", printed)
