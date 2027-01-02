# SPDX-License-Identifier: MIT
"""CC-P441: Raven message search and retention.

Each test opens its own synthetic "cc-p441" trial site with Raven v3.3.0 and old messages.

- CC-P441-A: a user searches a word of a channel the user is not a member of. No result comes back.
- CC-P441-B: an expired message is deleted. The message and its file are not found by search either.
- CC-P441-C: a message has a legal hold. It is not deleted and the answer gives the reason.

Raven is stood in. Its search follows `raven.api.search.RavenSearch.get_search_filters` of v3.3.0:
only channels of the user. Its delete follows `RavenMessage.after_delete` (search index) and Frappe's
`delete_doc` (attached files). The deletion runs through the product's bench command
`delete-expired-raven-messages`, as the site operator starts it.
"""

import importlib
import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
MESSAGE = "Raven Message"
NOW = datetime(2026, 12, 31, 12, 0, 0)
OLD = datetime(2025, 3, 1, 9, 0, 0)
RECENT = datetime(2026, 11, 2, 9, 0, 0)
PRODUCT_MODULES = (
	"platform_core.privacy.raven_retention",
	"platform_core.commands",
)


def _module(name, **attributes):
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


def _matches(row, filters):
	for field, wanted in filters.items():
		if isinstance(wanted, tuple):
			operator, operand = wanted
			if (operator == "<" and not row[field] < operand) or (operator == ">" and not row[field] > operand):
				return False
		elif row.get(field) != wanted:
			return False
	return True


class TrialSite:
	"""The synthetic "cc-p441" site: Raven channels, messages, files, the search index and holds."""

	def __init__(self):
		self.members = {"genel": {"deniz@cc-p441.test", "ece@cc-p441.test"}, "hukuk": {"ece@cc-p441.test"}}
		self.tables = {MESSAGE: {}, "File": {}, "PLT Legal Hold": {}}
		self.index = {}
		self.apps = ["frappe", "platform_core", "raven"]
		self.user = "Guest"
		self.echo = []
		self.deletes = []

	def add_message(self, name, channel, content, creation, owner="ece@cc-p441.test", file=None):
		self.tables[MESSAGE][name] = {"name": name, "channel_id": channel, "owner": owner, "creation": creation}
		self.index[name] = {"channel_id": channel, "text": f"{content} {file or ''}"}
		if file:
			self.tables["File"][file] = {"name": file, "attached_to_doctype": MESSAGE, "attached_to_name": name}

	def add_hold(self, scope, user=None, record=None):
		name = f"hold-{len(self.tables['PLT Legal Hold']) + 1}"
		self.tables["PLT Legal Hold"][name] = {"name": name, "scope": scope, "status": "Active", "user": user,
			"reference_doctype": MESSAGE if scope != "Person" else None, "reference_name": record}

	def search(self, user, word):
		"""Raven v3.3.0 search: the index rows of the user's channels that contain the word."""
		channels = {channel for channel, users in self.members.items() if user in users}
		return [name for name, row in self.index.items() if row["channel_id"] in channels and word in row["text"]]

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		rows = sorted((row for row in self.tables[doctype].values() if _matches(row, filters or {})),
			key=lambda row: row["name"])
		rows = rows[:limit_page_length] if limit_page_length else rows
		return [types.SimpleNamespace(**{field: row.get(field) for field in fields}) for row in rows]

	def delete_doc(self, doctype, name, delete_permanently=False):
		self.deletes.append((name, self.user, delete_permanently))
		del self.tables[doctype][name]
		self.index.pop(name, None)
		for file in [key for key, row in self.tables["File"].items() if row["attached_to_name"] == name]:
			del self.tables["File"][file]

	def modules(self):
		db = types.SimpleNamespace(commit=lambda: None, get_default=lambda key: "TR")
		frappe = _module("frappe", get_all=self.get_all, delete_doc=self.delete_doc,
			get_installed_apps=lambda: self.apps, db=db, init=lambda site=None: None,
			connect=lambda: None, destroy=lambda: None, set_user=lambda user: setattr(self, "user", user))
		site_clock = _module("frappe.utils", now_datetime=lambda: NOW)
		return {
			"frappe": frappe,
			"frappe.utils": site_clock,
			"frappe.utils.synchronization": _module("frappe.utils.synchronization", filelock=_decorator),
			"frappe.commands": _module("frappe.commands", get_site=lambda context: "cc-p441.test",
				pass_context=lambda function: function),
			"click": _module("click", command=_decorator, option=_decorator, echo=self.echo.append,
				ClickException=Exception),
		}


class CCP441Test(unittest.TestCase):
	def setUp(self):
		self.site = TrialSite()
		self.enterContext(patch.dict(sys.modules, self.site.modules()))
		for name in PRODUCT_MODULES:
			sys.modules.pop(name, None)
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.commands = importlib.import_module("platform_core.commands")

	def run_command(self):
		self.commands.delete_expired_raven_messages(types.SimpleNamespace(sites=["cc-p441.test"]))
		return json.loads(self.site.echo[-1])

	def test_a_search_in_channel_without_membership_returns_nothing(self):
		"""CC-P441-A."""
		self.site.add_message("msg-hukuk", "hukuk", "sozlesme taslagi", OLD)
		self.site.add_message("msg-genel", "genel", "sozlesme toplantisi", OLD)
		self.assertEqual(self.site.search("deniz@cc-p441.test", "taslagi"), [])
		self.assertEqual(self.site.search("deniz@cc-p441.test", "sozlesme"), ["msg-genel"])
		self.assertEqual(self.site.search("ece@cc-p441.test", "taslagi"), ["msg-hukuk"])

	def test_b_expired_message_and_its_file_leave_search(self):
		"""CC-P441-B."""
		self.site.add_message("msg-old", "genel", "butce kapanisi", OLD, file="/private/files/butce-2025.pdf")
		self.site.add_message("msg-new", "genel", "butce taslagi", RECENT)
		summary = self.run_command()
		self.assertEqual(list(self.site.tables[MESSAGE]), ["msg-new"])
		self.assertEqual(self.site.tables["File"], {})
		self.assertEqual(self.site.deletes, [("msg-old", "Administrator", True)])
		self.assertEqual(self.site.search("deniz@cc-p441.test", "kapanisi"), [])
		self.assertEqual(self.site.search("deniz@cc-p441.test", "butce-2025"), [])
		self.assertEqual((summary["deleted"], summary["retention_days"]), (1, 365))
		self.assertNotIn("butce", self.site.echo[-1])

	def test_c_held_message_stays_and_reason_is_given(self):
		"""CC-P441-C."""
		self.site.add_message("msg-held", "hukuk", "dava yazismasi", OLD)
		self.site.add_hold("Record", record="msg-held")
		summary = self.run_command()
		self.assertIn("msg-held", self.site.tables[MESSAGE])
		self.assertEqual(summary["deleted"], 0)
		kept = {"message": "msg-held", "reason": "legal_hold", "legal_hold": "hold-1"}
		self.assertEqual(summary["kept"], [kept])
		self.assertNotIn("dava", self.site.echo[-1])

	def test_hold_on_writer_or_every_message_and_second_run(self):
		self.site.add_message("msg-1", "genel", "bir", OLD, owner="deniz@cc-p441.test")
		self.site.add_message("msg-2", "genel", "iki", OLD)
		self.site.add_hold("Person", user="deniz@cc-p441.test")
		self.assertEqual(self.run_command()["deleted"], 1)
		self.assertEqual(list(self.site.tables[MESSAGE]), ["msg-1"])
		self.site.add_message("msg-3", "genel", "uc", OLD)
		self.site.add_hold("Document Type")
		self.assertEqual(self.run_command()["deleted"], 0)
		self.assertEqual(len(self.site.tables[MESSAGE]), 2)

	def test_site_without_raven_deletes_nothing(self):
		self.site.apps = ["frappe", "platform_core"]
		self.site.add_message("msg-old", "genel", "eski", OLD)
		self.assertEqual(self.run_command()["deleted"], 0)
		self.assertIn("msg-old", self.site.tables[MESSAGE])


if __name__ == "__main__":
	unittest.main()
