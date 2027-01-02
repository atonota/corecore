# SPDX-License-Identifier: MIT
"""CC-P408: the team notebook runs end to end through the SDK entry that `call_action` uses.

`Registry.check_permission` is the step of `platform_core.api.app_modules.call_action` that finds the
module and checks the user. The site record store and the right check are fakes, so no site is needed.
"""

import hashlib
import unittest
from pathlib import Path

from platform_core.sdk import Extension, Registry

from sdk_example import hooks
from sdk_example.ai_tools import add_note as approved_ai_note
from sdk_example.module import TeamNotes
from sdk_example.notebook import NOTE_CREATED, NOTE_DOCTYPE, TeamNotebook

APP = "sdk_example"
KEY = "sdk_example.team_notes"
APP_ROOT = Path(__file__).resolve().parents[1]


class MemorySite:
	"""Store, events, rights and request body of one fake site."""

	def __init__(self, rights=("read", "create")):
		self.rows, self.events, self.rights, self.body = [], [], set(rights), {}

	def insert(self, title, content):
		self.rows.append({"name": f"note-{len(self.rows) + 1}", "title": title, "content": content})
		return self.rows[-1]["name"]

	def recent(self, limit):
		return list(reversed(self.rows))[:limit]

	def publish(self, event, note):
		self.events.append((event, note))

	def allowed(self, doctype, right):
		return doctype == NOTE_DOCTYPE and right in self.rights

	def get(self, key):
		return self.body.get(key)

	def module_class(self):
		site = self

		class SiteTeamNotes(TeamNotes):
			def __init__(self):
				super().__init__(TeamNotebook(site, site), site, site)

		return SiteTeamNotes

	def registry(self, enabled=(APP,)):
		registry = Registry({APP}, set(enabled), lambda path: self.module_class())
		for entry in hooks.sdk_modules:
			registry.register(
				Extension(APP, entry["name"], tuple(entry["actions"]), entry["version"], entry["module_class"])
			)
		return registry

	def call(self, action, enabled=(APP,), **body):
		self.body = body
		return self.registry(enabled).check_permission(KEY, action)()


class TestTeamNotebook(unittest.TestCase):
	def test_cc_p408_a_empty_site_opens_the_screen_and_saves_a_note(self):
		site = MemorySite()
		self.assertEqual([entry.name for entry in site.registry().catalog()], ["team_notes"])
		screen = hooks.app_module_screens[0]
		script = APP_ROOT / "public" / screen["file"].removeprefix(f"/assets/{APP}/")
		self.assertEqual(hashlib.sha256(script.read_bytes()).hexdigest(), screen["sha256"])
		self.assertIn(KEY, script.read_text(encoding="utf-8"))

		saved = site.call("add_note", title="  Sprint plan ", content="Friday demo")
		self.assertEqual(saved, {"name": "note-1", "title": "Sprint plan"})
		self.assertEqual(site.call("list_notes")[0]["title"], "Sprint plan")
		self.assertEqual(site.events, [(NOTE_CREATED, "note-1")])
		with self.assertRaises(ValueError):
			site.call("add_note", title="   ")

	def test_cc_p408_b_closed_and_reopened_module_keeps_its_notes(self):
		site = MemorySite()
		site.call("add_note", title="Keep me")
		with self.assertRaises(PermissionError):
			site.call("list_notes", enabled=())
		self.assertEqual([row["title"] for row in site.call("list_notes")], ["Keep me"])

	def test_cc_p408_c_user_without_the_right_is_refused(self):
		site = MemorySite(rights=("read",))
		with self.assertRaises(PermissionError):
			site.call("add_note", title="Not allowed")
		with self.assertRaises(PermissionError):
			approved_ai_note("Not allowed", module=site.module_class()())
		self.assertEqual(site.rows, [])
		self.assertEqual(site.events, [])
		self.assertEqual(site.call("list_notes"), [])
