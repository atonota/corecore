# SPDX-License-Identifier: MIT
"""Exercise the closed-language endpoint on an isolated company site."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.tests.test_cc_p183 import _command_module


class ClosedLanguageTests(unittest.TestCase):
	def setUp(self):
		self.users = dict(a="de", b="de-DE", c="de_AT", d="tr", e=None)
		self.site = Mock(local=SimpleNamespace(site="cc-p332"), PermissionError=PermissionError)
		self.site.whitelist.side_effect = lambda **kwargs: lambda fn: fn
		self.site.db.get_single_value.return_value = "tr"
		self.site.get_all.side_effect = lambda *a, **kw: [
			{"name": key, "language": locale} for key, locale in self.users.items()
		]
		self.site.db.get_value.side_effect = lambda dt, key, field, **kw: self.users[key]
		self.site.db.set_value.side_effect = lambda dt, key, field, locale: self.users.update({key: locale})
		self.enterContext(patch.dict(sys.modules, {"frappe": self.site}))
		spec = importlib.util.spec_from_file_location(
			"platform_core.closed_language", Path(__file__).parent / "closed_language.py"
		)
		self.module = importlib.util.module_from_spec(spec)
		sys.modules[spec.name] = self.module
		spec.loader.exec_module(self.module)
		self.audit = self.enterContext(patch.object(self.module, "append_audit_event"))
		self.run_operation = self.module.retire_language

	def test_report_after_closure_does_not_write(self):
		with patch.object(self.module.notification_email, "OPEN_LANGUAGES", ("de", "en", "tr")):
			self.assertEqual(self.run_operation("de", confirm=True)["count"], 0)
		self.assertEqual(self.run_operation("de")["count"], 3)
		self.assertEqual(self.run_operation("de", confirm="false")["moved"], 0)
		self.site.db.set_value.assert_not_called()
		self.audit.assert_not_called()

	def test_confirmation_moves_three_and_audits_each_once(self):
		self.assertEqual(self.run_operation("de", confirm=True)["moved"], 3)
		self.assertEqual(self.users, dict(a="tr", b="tr", c="tr", d="tr", e=None))
		self.assertEqual(self.run_operation("de", confirm=True)["moved"], 0)
		self.assertEqual([call.args[0].reference_name for call in self.audit.call_args_list], list("abc"))

	def test_retire_language_guest_denied(self):
		self.site.session.user = "Guest"
		self.site.only_for.side_effect = PermissionError
		for confirm in (False, True):
			with self.assertRaises(PermissionError):
				self.run_operation("de", confirm=confirm)
		self.site.only_for.assert_called_with("System Manager")
		self.site.get_all.assert_not_called()

	def test_retire_language_foreign_data_denied(self):
		self.site.has_permission.side_effect = [True, False]
		with self.assertRaises(PermissionError):
			self.run_operation("de", confirm=True)
		self.site.db.set_value.assert_not_called()
		self.audit.assert_not_called()

	def test_report_requires_user_read_permission(self):
		self.site.has_permission.return_value = False
		self.site.throw.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.run_operation("de")
		self.site.get_all.assert_not_called()

	def test_concurrent_change_is_preserved(self):
		self.site.db.get_value.side_effect = lambda dt, key, field, **kw: "tr"
		self.assertEqual(self.run_operation("de", confirm=True)["moved"], 0)
		self.site.db.set_value.assert_not_called()
		self.audit.assert_not_called()

	def test_command_defaults_to_report_then_uses_fallback(self):
		commands = _command_module()
		commands.frappe = self.site
		self.site.db.get_single_value.return_value = "de"
		command = next(entry for entry in commands.commands if entry.name == "retire-language")
		with patch.object(commands.COMMAND_OUTPUT, "write_json"):
			command.callback(SimpleNamespace(sites=["cc-p332"]), "de", False)
			self.site.db.commit.assert_not_called()
			command.callback(SimpleNamespace(sites=["cc-p332"]), "de", True)
		self.site.db.commit.assert_called_once()
		self.assertEqual(self.users["a"], "en-GB")
