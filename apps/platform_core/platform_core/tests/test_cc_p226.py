# SPDX-License-Identifier: MIT
"""CC-P226: prevent deletion of Frappe audit history records through on_trash hooks.

Expected behaviour from task CC-P226 in an isolated "cc-p226" trial site using synthetic data:

- CC-P226-A: Administrator attempts to delete a "Version" record. Deletion is refused and the
  record stays stored.
- CC-P226-B: Administrator attempts to delete an "Activity Log" record. Deletion is refused and
  the record stays stored.
- CC-P226-C: Administrator deletes an ordinary record ("ToDo"). Deletion succeeds.

Out of scope constraints preserved:
- Frappe core source code is unchanged.
- Log retention cleanup continues to work ("PLT AI Action Log" retention_purge flag and Frappe
  SQL-based log table cleanup).
"""

from __future__ import annotations

import ast
import copy
import importlib
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _PermissionDeniedError(PermissionError):
	http_status_code = 403


class _ValidationFailedError(ValueError):
	http_status_code = 400


def _build_module(name: str, **attributes: object) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
	module.__dict__.update(attributes)
	return module


def _translate_message(message: str, context: str | None = None) -> str:
	del context
	return message


def _throw_error(message: str, exc: type[BaseException] = Exception) -> None:
	if isinstance(exc, type) and issubclass(exc, BaseException):
		raise exc(message)
	raise RuntimeError(message)


def _stand_in_modules(
	*,
	site_name: str = "cc-p226.localhost",
	exists_fn=None,
	installed_apps: list[str] | None = None,
	hooks_fn=None,
) -> dict[str, types.ModuleType]:
	frappe_utils = _build_module(
		"frappe.utils",
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: datetime(2026, 12, 26, 10, 0, 0),
	)
	session_ns = SimpleNamespace(user="Administrator", data={})
	frappe_module = _build_module(
		"frappe",
		local=SimpleNamespace(site=site_name, session=session_ns),
		session=session_ns,
		conf={},
		flags=SimpleNamespace(in_migrate=False, in_install=False, in_patch=False),
		db=SimpleNamespace(exists=(lambda *_args: None) if exists_fn is None else exists_fn),
		PermissionError=_PermissionDeniedError,
		ValidationError=_ValidationFailedError,
		_=_translate_message,
		throw=_throw_error,
		get_conf=lambda site=None: {},
		get_installed_apps=lambda: list(installed_apps or ["frappe", "platform_core"]),
		get_hooks=(lambda *_args, **_kwargs: []) if hooks_fn is None else hooks_fn,
		utils=frappe_utils,
	)
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_utils,
	}


def _load_module(dotted_name: str):
	if REAL_FRAPPE:
		return importlib.import_module(dotted_name)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	with patch.dict(sys.modules, _stand_in_modules()):
		return importlib.import_module(dotted_name)


audit_history = _load_module("platform_core.audit_history")
CORE_AUDIT_DOCTYPES = audit_history.CORE_AUDIT_DOCTYPES
AuditHistoryTamperError = audit_history.AuditHistoryTamperError


def _read_doc_events_from_hooks() -> dict[str, dict[str, list[str]]]:
	hooks_path = PACKAGE / "hooks.py"
	parsed = ast.parse(hooks_path.read_text(encoding="utf-8"))
	assignments = [
		node
		for node in parsed.body
		if isinstance(node, ast.Assign)
		and any(isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets)
	]
	if len(assignments) != 1:
		raise AssertionError(f"Expected a single doc_events assignment, found {len(assignments)}")
	raw_events = ast.literal_eval(assignments[0].value)
	normalized: dict[str, dict[str, list[str]]] = {}
	for doctype_key, event_map in raw_events.items():
		normalized[doctype_key] = {
			event_name: [handlers] if isinstance(handlers, str) else list(handlers)
			for event_name, handlers in event_map.items()
		}
	return normalized


def _resolve_hook_callable(dotted_path: str):
	module_path, function_name = dotted_path.rsplit(".", 1)
	return getattr(importlib.import_module(module_path), function_name)


class _TrialDocument:
	"""Synthetic stored document in an isolated cc-p226 trial site."""

	def __init__(self, doctype: str, name: str, fields: dict[str, object]) -> None:
		self.doctype = doctype
		self.name = name
		self.flags = SimpleNamespace(retention_purge=False, in_delete=False)
		for field_name, field_value in fields.items():
			setattr(self, field_name, field_value)


class _CcP226TrialSite:
	"""Isolated cc-p226 trial site that dispatches Frappe doc_events on_trash handlers."""

	def __init__(
		self,
		test_case: unittest.TestCase,
		site_name: str = "cc-p226.localhost",
		declared_audit_doctypes: tuple[str, ...] = (),
	) -> None:
		workspace_dir = tempfile.TemporaryDirectory(prefix="cc-p226-")
		test_case.addCleanup(workspace_dir.cleanup)
		self.workspace_root = Path(workspace_dir.name)
		self.site_name = site_name
		self.declared_audit_doctypes = declared_audit_doctypes
		self.tables: dict[str, dict[str, dict[str, object]]] = {}

	def seed_record(self, doctype: str, name: str, **fields: object) -> dict[str, object]:
		stored = {"doctype": doctype, "name": name, **fields}
		self.tables.setdefault(doctype, {})[name] = copy.deepcopy(stored)
		return copy.deepcopy(stored)

	def exists(self, doctype: str, name: str) -> bool:
		return name in self.tables.get(doctype, {})

	def delete_as_administrator(
		self,
		doctype: str,
		name: str,
		*,
		retention_purge: bool = False,
	) -> None:
		if not self.exists(doctype, name):
			raise LookupError(f"{doctype} {name} does not exist")
		stored = self.tables[doctype][name]
		document = _TrialDocument(doctype, name, stored)
		document.flags.retention_purge = retention_purge

		doc_events = _read_doc_events_from_hooks()
		handlers = [
			*doc_events.get(doctype, {}).get("on_trash", []),
			*doc_events.get("*", {}).get("on_trash", []),
		]

		def fake_get_hooks(hook_name: str, app_name: str | None = None):
			if hook_name == "audit_history_doctypes" and app_name == "sample_extension":
				return list(self.declared_audit_doctypes)
			return []

		installed_apps = ["frappe", "platform_core"]
		if self.declared_audit_doctypes:
			installed_apps.append("sample_extension")

		stand_ins = _stand_in_modules(
			site_name=self.site_name,
			exists_fn=lambda check_doctype, check_name: (
				check_name if self.exists(check_doctype, check_name) else None
			),
			installed_apps=installed_apps,
			hooks_fn=fake_get_hooks,
		)
		fake_frappe = stand_ins["frappe"]

		with ExitStack() as stack:
			if not REAL_FRAPPE:
				stack.enter_context(patch.dict(sys.modules, stand_ins))
			maintenance_module = importlib.import_module("platform_core.maintenance_window")
			audit_module = importlib.import_module("platform_core.audit_history")
			stack.enter_context(patch.object(maintenance_module, "frappe", fake_frappe))
			stack.enter_context(patch.object(audit_module, "_active_runtime", return_value=fake_frappe))

			for handler_path in handlers:
				hook_callable = _resolve_hook_callable(handler_path)
				hook_callable(document, "on_trash")

		del self.tables[doctype][name]


def _expected_permission_errors() -> tuple[type[BaseException], ...]:
	if REAL_FRAPPE:
		real_frappe = importlib.import_module("frappe")
		return (real_frappe.PermissionError, AuditHistoryTamperError)
	return (_PermissionDeniedError, AuditHistoryTamperError)


class TestCcP226AuditDeletionGuard(unittest.TestCase):
	"""Verify CC-P226-A, CC-P226-B and CC-P226-C through hooks.py doc_events['*']['on_trash']."""

	def test_hooks_file_keeps_single_on_trash_list_with_maintenance_and_audit_guards(self) -> None:
		hooks_path = PACKAGE / "hooks.py"
		parsed = ast.parse(hooks_path.read_text(encoding="utf-8"))
		doc_events_nodes = [
			node
			for node in parsed.body
			if isinstance(node, ast.Assign)
			and any(isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets)
		]
		self.assertEqual(len(doc_events_nodes), 1)
		top_dict = doc_events_nodes[0].value
		self.assertIsInstance(top_dict, ast.Dict)

		wildcard_index = [ast.literal_eval(key_node) for key_node in top_dict.keys].index("*")
		wildcard_dict = top_dict.values[wildcard_index]
		self.assertIsInstance(wildcard_dict, ast.Dict)
		wildcard_keys = [ast.literal_eval(key_node) for key_node in wildcard_dict.keys]
		self.assertEqual(wildcard_keys.count("on_trash"), 1)

		on_trash_handlers = _read_doc_events_from_hooks()["*"]["on_trash"]
		self.assertEqual(
			on_trash_handlers,
			[
				"platform_core.maintenance_window.guard_document",
				"platform_core.audit_history.enforce_append_only_audit",
			],
		)

	def test_cc_p226_a_administrator_cannot_delete_version_record(self) -> None:
		trial_site = _CcP226TrialSite(self, site_name="cc-p226-a.localhost")
		trial_site.seed_record(
			"Version",
			"cc-p226-ver-0001",
			ref_doctype="ToDo",
			docname="cc-p226-todo-0001",
			owner="Administrator",
		)

		with self.assertRaises(_expected_permission_errors()) as raised:
			trial_site.delete_as_administrator("Version", "cc-p226-ver-0001")

		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertTrue(trial_site.exists("Version", "cc-p226-ver-0001"))

	def test_cc_p226_b_administrator_cannot_delete_activity_log_record(self) -> None:
		trial_site = _CcP226TrialSite(self, site_name="cc-p226-b.localhost")
		trial_site.seed_record(
			"Activity Log",
			"cc-p226-act-0001",
			subject="CC-P226 synthetic sign-in audit event",
			status="Success",
			user="Administrator",
		)

		with self.assertRaises(_expected_permission_errors()) as raised:
			trial_site.delete_as_administrator("Activity Log", "cc-p226-act-0001")

		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertTrue(trial_site.exists("Activity Log", "cc-p226-act-0001"))

	def test_cc_p226_c_administrator_deletes_ordinary_record(self) -> None:
		trial_site = _CcP226TrialSite(self, site_name="cc-p226-c.localhost")
		trial_site.seed_record(
			"ToDo",
			"cc-p226-todo-0099",
			description="CC-P226 synthetic ordinary task",
			status="Open",
		)

		trial_site.delete_as_administrator("ToDo", "cc-p226-todo-0099")
		self.assertFalse(trial_site.exists("ToDo", "cc-p226-todo-0099"))

	def test_all_seven_core_and_declared_audit_doctypes_block_deletion_while_preserving_retention_purge(
		self,
	) -> None:
		self.assertEqual(len(CORE_AUDIT_DOCTYPES), 7)
		for expected_doctype in ("Activity Log", "Access Log", "Permission Log", "Version"):
			self.assertIn(expected_doctype, CORE_AUDIT_DOCTYPES)

		trial_site = _CcP226TrialSite(
			self,
			site_name="cc-p226-all.localhost",
			declared_audit_doctypes=("Custom Extension Audit",),
		)
		for index, audit_doctype in enumerate(
			(*sorted(CORE_AUDIT_DOCTYPES), "Custom Extension Audit"), start=1
		):
			record_name = f"cc-p226-rec-{index:04d}"
			trial_site.seed_record(audit_doctype, record_name)
			with self.subTest(doctype=audit_doctype):
				with self.assertRaises(_expected_permission_errors()):
					trial_site.delete_as_administrator(audit_doctype, record_name)
				self.assertTrue(trial_site.exists(audit_doctype, record_name))

		# Retention cleanup for PLT AI Action Log sets flags.retention_purge = True and must still pass.
		trial_site.seed_record("PLT AI Action Log", "cc-p226-purge-allowed")
		trial_site.delete_as_administrator(
			"PLT AI Action Log",
			"cc-p226-purge-allowed",
			retention_purge=True,
		)
		self.assertFalse(trial_site.exists("PLT AI Action Log", "cc-p226-purge-allowed"))

		# Setting retention_purge on other audit types such as Version or Activity Log still blocks deletion.
		for non_purgeable_doctype in ("Version", "Activity Log", "Access Log", "Permission Log"):
			record_name = f"cc-p226-no-purge-{non_purgeable_doctype.lower().replace(' ', '-')}"
			trial_site.seed_record(non_purgeable_doctype, record_name)
			with self.subTest(non_purgeable=non_purgeable_doctype):
				with self.assertRaises(_expected_permission_errors()):
					trial_site.delete_as_administrator(
						non_purgeable_doctype,
						record_name,
						retention_purge=True,
					)
				self.assertTrue(trial_site.exists(non_purgeable_doctype, record_name))


@unittest.skipUnless(REAL_FRAPPE, "Live Frappe delete_doc checks require an active Frappe site.")
class TestCcP226RealFrappeSite(unittest.TestCase):
	"""Verify CC-P226-A, CC-P226-B, CC-P226-C and retention cleanup on a real Frappe site."""

	def setUp(self) -> None:
		real_frappe = importlib.import_module("frappe")
		real_frappe.set_user("Administrator")
		self.frappe = real_frappe
		self.created_audit_rows: list[tuple[str, str]] = []
		self.addCleanup(self._cleanup_rows)

	def _cleanup_rows(self) -> None:
		self.frappe.set_user("Administrator")
		for doctype, record_name in reversed(self.created_audit_rows):
			self.frappe.db.delete(doctype, {"name": record_name})
		self.frappe.db.commit()

	def _insert_version_row(self, docname: str) -> str:
		version_doc = self.frappe.get_doc(
			{
				"doctype": "Version",
				"ref_doctype": "ToDo",
				"docname": docname,
				"data": json.dumps({"changed": [["status", "Open", "Closed"]]}),
			}
		)
		version_doc.db_insert()
		self.created_audit_rows.append(("Version", version_doc.name))
		return str(version_doc.name)

	def _insert_activity_log_row(self) -> str:
		entry_name = f"cc-p226-act-{uuid4().hex[:12]}"
		activity_doc = self.frappe.get_doc(
			{
				"doctype": "Activity Log",
				"name": entry_name,
				"subject": "CC-P226 synthetic audit activity",
				"status": "Success",
				"user": "Administrator",
				"communication_date": datetime.now(UTC).replace(tzinfo=None),
			}
		)
		activity_doc.db_insert()
		self.created_audit_rows.append(("Activity Log", entry_name))
		return entry_name

	def test_cc_p226_a_real_site_administrator_cannot_delete_version(self) -> None:
		frappe_client = importlib.import_module("frappe.client")

		version_name = self._insert_version_row("cc-p226-sample-todo")
		with self.assertRaises(self.frappe.PermissionError):
			self.frappe.delete_doc("Version", version_name, ignore_missing=False)
		self.assertTrue(self.frappe.db.exists("Version", version_name))

		with self.assertRaises(self.frappe.PermissionError):
			frappe_client.delete("Version", version_name)
		self.assertTrue(self.frappe.db.exists("Version", version_name))

	def test_cc_p226_b_real_site_administrator_cannot_delete_activity_log(self) -> None:
		frappe_client = importlib.import_module("frappe.client")

		activity_name = self._insert_activity_log_row()
		with self.assertRaises(self.frappe.PermissionError):
			self.frappe.delete_doc("Activity Log", activity_name, ignore_missing=False)
		self.assertTrue(self.frappe.db.exists("Activity Log", activity_name))

		with self.assertRaises(self.frappe.PermissionError):
			frappe_client.delete("Activity Log", activity_name)
		self.assertTrue(self.frappe.db.exists("Activity Log", activity_name))

	def test_cc_p226_c_real_site_administrator_deletes_ordinary_record_and_other_audit_types_stay_guarded(
		self,
	) -> None:
		todo_doc = self.frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": f"CC-P226 synthetic task {uuid4().hex[:8]}",
				"status": "Open",
			}
		).insert()
		self._insert_version_row(todo_doc.name)

		self.frappe.delete_doc("ToDo", todo_doc.name, ignore_missing=False)
		self.assertFalse(self.frappe.db.exists("ToDo", todo_doc.name))

		access_doc = self.frappe.get_doc(
			{
				"doctype": "Access Log",
				"export_from": "ToDo",
				"user": "Administrator",
			}
		)
		access_doc.db_insert()
		self.created_audit_rows.append(("Access Log", access_doc.name))
		with self.assertRaises(self.frappe.PermissionError):
			self.frappe.delete_doc("Access Log", access_doc.name, ignore_missing=False)
		self.assertTrue(self.frappe.db.exists("Access Log", access_doc.name))

		permission_doc = self.frappe.get_doc(
			{
				"doctype": "Permission Log",
				"changed_by": "Administrator",
				"for_doctype": "User",
				"for_document": "Administrator",
				"status": "Updated",
				"changes": "CC-P226 synthetic permission audit",
			}
		)
		permission_doc.db_insert()
		self.created_audit_rows.append(("Permission Log", permission_doc.name))
		with self.assertRaises(self.frappe.PermissionError):
			self.frappe.delete_doc("Permission Log", permission_doc.name, ignore_missing=False)
		self.assertTrue(self.frappe.db.exists("Permission Log", permission_doc.name))

	def test_real_site_retention_cleanup_continues_to_work(self) -> None:
		action_log = self.frappe.get_doc(
			{
				"doctype": "PLT AI Action Log",
				"name": f"cc-p226-ai-log-{uuid4().hex[:12]}",
				"user": "Administrator",
				"principal": "human_session",
				"stage": "call",
				"tool": "cc_p226_synthetic_probe",
			}
		)
		action_log.db_insert()
		self.created_audit_rows.append(("PLT AI Action Log", action_log.name))

		with self.assertRaises(self.frappe.PermissionError):
			self.frappe.delete_doc("PLT AI Action Log", action_log.name, ignore_missing=False)
		self.assertTrue(self.frappe.db.exists("PLT AI Action Log", action_log.name))

		purge_target = self.frappe.get_doc("PLT AI Action Log", action_log.name)
		purge_target.flags.retention_purge = True
		purge_target.delete(force=True, delete_permanently=True)
		self.assertFalse(self.frappe.db.exists("PLT AI Action Log", action_log.name))


if __name__ == "__main__":
	unittest.main()
