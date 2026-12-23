# SPDX-License-Identifier: MIT
"""CC-56: the same module setup call can be repeated safely.

A module declares its setup steps in the `app_module_setup_steps` hook. Each step has a fixed id.
The core writes one success record per step. A step with a success record does not run again.

Each test builds its own site: its own config, its own lock folder, its own database and its own
module store. "Two setup calls at the same time" and "an interrupted setup" share nothing.
The fake database stands in for the site's MariaDB: a write stays private to its request until
the request commits, and a rollback drops it.
"""

import tempfile
import threading
import time
from contextlib import ExitStack
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import run_module_setup
from platform_core.shell import app_modules

MODULE = "notlar"
STEP = "default-tags"
LEDGER_PARENT = "__app_module_setup"


class _Database:
	"""Committed rows are shared. Each thread's uncommitted rows stay private to that thread."""

	def __init__(self):
		self.setup_locks = 0
		self.committed: dict[str, list[dict]] = {"DefaultValue": [], "Note Tag": []}
		self._pending = threading.local()
		self._guard = threading.Lock()

	def _staged(self) -> dict[str, list[dict]]:
		if not hasattr(self._pending, "rows"):
			self._pending.rows = {}
		return self._pending.rows

	def stage(self, doctype: str, row: dict) -> None:
		self._staged().setdefault(doctype, []).append(row)

	def get_value(self, doctype, filters, fieldname="name", for_update=False):
		if doctype == "DocType" and filters == "DefaultValue" and for_update:
			self.setup_locks += 1
			return "DefaultValue"
		with self._guard:
			rows = [*self.committed.get(doctype, []), *self._staged().get(doctype, [])]
		for row in rows:
			if all(row.get(field) == expected for field, expected in filters.items()):
				return row.get(fieldname, row.get("defkey"))
		return None

	def commit(self):
		with self._guard:
			for doctype, rows in self._staged().items():
				self.committed.setdefault(doctype, []).extend(rows)
		self._pending.rows = {}

	def rollback(self):
		self._pending.rows = {}


class _Doc:
	def __init__(self, database: _Database, values: dict):
		self._database = database
		self._values = values

	def db_insert(self):
		self._database.stage(self._values["doctype"], dict(self._values))
		return self


class _Site:
	"""One isolated site with the module "notlar" and one setup step."""

	def __init__(self, test: TestCase):
		self.db = _Database()
		self.config: dict = {}
		self.step_runs = 0
		self.fail_step = False
		self.step_delay = 0.0
		folder = tempfile.TemporaryDirectory()
		test.addCleanup(folder.cleanup)
		self.site_path = folder.name
		Path(self.site_path, "locks").mkdir()

		def create_default_tags():
			self.step_runs += 1
			# The step writes its record first. A slow step keeps the race window open.
			self.db.stage("Note Tag", {"name": "General"})
			time.sleep(self.step_delay)
			if self.fail_step:
				raise RuntimeError("The worker stopped in the middle of the setup.")

		create_default_tags.__module__ = f"{MODULE}.setup"
		self.functions = {f"{MODULE}.setup.create_default_tags": create_default_tags}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_setup_steps" and app_name == MODULE:
			return {STEP: [f"{MODULE}.setup.create_default_tags"]}
		return {}

	def patch_globals(self, stack: ExitStack) -> None:
		"""Module-level stand-ins. They are shared by every request thread of the site."""
		stack.enter_context(patch("platform_core.api.app_modules.require_session"))
		stack.enter_context(patch("platform_core.shell.app_modules.frappe.only_for"))
		stack.enter_context(patch.object(frappe, "db", self.db))
		stack.enter_context(patch.object(frappe, "get_site_config", return_value=self.config))
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_doc",
				side_effect=lambda values: _Doc(self.db, values),
			)
		)
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_installed_apps",
				return_value=["frappe", "platform_core", MODULE],
			)
		)
		stack.enter_context(patch("platform_core.shell.app_modules._", lambda message, **kwargs: message))
		stack.enter_context(
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda *args, **kwargs: self.hooks(*args, **kwargs),
			)
		)
		stack.enter_context(
			patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__)
		)

	def open_request(self) -> None:
		"""The request-local state Frappe sets up for each request of this site."""
		frappe.local.conf = frappe._dict(self.config)
		frappe.local.flags = frappe._dict(mute_messages=True)
		frappe.local.session = frappe._dict(user="admin@example.com")
		frappe.local.site_path = self.site_path

	def request(self, **kwargs):
		self.open_request()
		return unwrap(run_module_setup)(**kwargs)

	def ledger(self) -> list[dict]:
		return [row for row in self.db.committed["DefaultValue"] if row["parent"] == LEDGER_PARENT]


class TestRepeatModuleSetup(TestCase):
	def setUp(self):
		self.site = _Site(self)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		saved = {
			name: getattr(frappe.local, name, None) for name in ("conf", "flags", "session", "site_path")
		}
		self.addCleanup(lambda: [setattr(frappe.local, name, previous) for name, previous in saved.items()])
		self.site.patch_globals(self.stack)

	def test_setup_rechecks_the_site_after_waiting_for_the_state_lock(self):
		with (
			patch("platform_core.shell.app_modules.filelock") as lock,
			patch.object(frappe, "get_site_config", return_value={"closed_app_modules": [MODULE]}),
			self.assertRaises(frappe.PermissionError),
		):
			self.site.request(module=MODULE)
		lock.assert_called_once_with("closed_app_modules")
		self.assertEqual(self.site.step_runs, 0)
		self.assertEqual(self.site.ledger(), [])

	def test_setup_locks_the_shared_database_row_before_each_check(self):
		self.site.request(module=MODULE)
		self.site.request(module=MODULE)
		self.assertEqual(self.site.db.setup_locks, 2)
		self.assertEqual(self.site.step_runs, 1)

	def test_cc_56_a_two_setup_calls_at_the_same_time_write_one_setup_record(self):
		"""CC-56-A: two setup calls arrive together. The step runs once. One setup record exists."""
		self.site.step_delay = 0.3
		start = threading.Barrier(2)
		responses: list = []
		errors: list = []

		def caller():
			try:
				start.wait()
				responses.append(self.site.request(module=MODULE))
			except BaseException as error:
				errors.append(error)

		threads = [threading.Thread(target=caller) for caller_number in range(2)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(timeout=10)

		self.assertEqual(errors, [])
		self.assertEqual(self.site.step_runs, 1)
		self.assertEqual(len(self.site.ledger()), 1)
		self.assertEqual(self.site.ledger()[0]["defkey"], f"{MODULE}:{STEP}")
		self.assertEqual(self.site.db.committed["Note Tag"], [{"name": "General"}])
		statuses = sorted(response["steps"][0]["status"] for response in responses)
		self.assertEqual(statuses, ["ran", "skipped"])
		for response in responses:
			self.assertEqual(response["module"], MODULE)
			self.assertEqual(response["steps"][0]["id"], STEP)

	def test_cc_56_b_interrupted_setup_writes_no_success_record(self):
		"""CC-56-B: the step stops in the middle. No success record and no half record stay."""
		self.site.fail_step = True
		with self.assertRaises(RuntimeError):
			self.site.request(module=MODULE)

		self.assertEqual(self.site.ledger(), [])
		self.assertEqual(self.site.db.committed["Note Tag"], [])

		# The next call runs the step again, because it never succeeded. Then it is not run again.
		self.site.fail_step = False
		self.assertEqual(
			self.site.request(module=MODULE),
			{"module": MODULE, "steps": [{"id": STEP, "status": "ran"}]},
		)
		self.assertEqual(
			self.site.request(module=MODULE),
			{"module": MODULE, "steps": [{"id": STEP, "status": "skipped"}]},
		)
		self.assertEqual(self.site.step_runs, 2)
		self.assertEqual(len(self.site.ledger()), 1)
		self.assertEqual(self.site.db.committed["Note Tag"], [{"name": "General"}])


class TestModuleSetupRefusals(TestCase):
	def setUp(self):
		self.site = _Site(self)
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		saved = {
			name: getattr(frappe.local, name, None) for name in ("conf", "flags", "session", "site_path")
		}
		self.addCleanup(lambda: [setattr(frappe.local, name, previous) for name, previous in saved.items()])
		self.site.patch_globals(self.stack)

	def test_user_without_system_manager_role_is_refused(self):
		with patch("platform_core.shell.app_modules.frappe.only_for", side_effect=frappe.PermissionError):
			with self.assertRaises(frappe.PermissionError):
				self.site.request(module=MODULE)
		self.assertEqual(self.site.step_runs, 0)
		self.assertEqual(self.site.ledger(), [])

	def test_closed_core_and_unknown_modules_are_refused(self):
		self.site.config["closed_app_modules"] = [MODULE]
		for module in (MODULE, "platform_core", "frappe", "yok"):
			with self.subTest(module=module), self.assertRaises(frappe.PermissionError):
				self.site.request(module=module)
		self.assertEqual(self.site.step_runs, 0)

	def test_step_outside_the_module_is_refused(self):
		self.site.hooks = lambda hook, app_name=None: {STEP: ["etiket.setup.create_default_tags"]}
		with self.assertRaises(frappe.PermissionError):
			self.site.request(module=MODULE)
		self.assertEqual(self.site.step_runs, 0)

	def test_step_id_is_normalized_to_one_fixed_form(self):
		self.site.hooks = lambda hook, app_name=None: {
			" Default-Tags ": [f"{MODULE}.setup.create_default_tags"]
		}
		self.assertEqual(self.site.request(module=MODULE)["steps"], [{"id": STEP, "status": "ran"}])
		self.site.hooks = lambda hook, app_name=None: {STEP: [f"{MODULE}.setup.create_default_tags"]}
		self.assertEqual(self.site.request(module=MODULE)["steps"], [{"id": STEP, "status": "skipped"}])
		self.assertEqual(self.site.step_runs, 1)

	def test_endpoint_registration(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[run_module_setup], ["POST"])
		self.assertIsInstance(app_modules.ModuleSetup(app_modules.SetupLedger()), app_modules.ModuleSetup)
		with self.assertRaises(TypeError):
			app_modules.ModuleSetup(None)
