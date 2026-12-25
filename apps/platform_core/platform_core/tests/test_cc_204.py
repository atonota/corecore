# SPDX-License-Identifier: MIT
"""CC-204: audit history is append-only and blocks post-hoc modification on the server.

Expected behaviour comes from task CC-204:

- CC-204-A ("new audit event"): an action records a new audit event through the append-only path
  in an isolated "cc-204" trial workspace. Exactly one record is appended to the site's history.
- CC-204-B ("request to modify an earlier record"): a request attempts to change an existing audit
  record on the server, in a separate isolated "cc-204" trial workspace. The server blocks the
  update and the original record stays unchanged.

The tests exercise the real product entry points:
- `platform_core.api.collection.save_record` (`record_edit.save_record` and `update_with_version`),
- `doc_events["*"]` registered in `platform_core/hooks.py` (`before_validate`, `before_rename`,
  `before_cancel`, `before_update_after_submit`),
- `platform_core.access.record_links.create` (called by `platform_core.api.access.create_record_link`),
- `PLTRoleChange` controller hooks, and
- `platform_core.audit_history.AuditHistory` with constructor-injected collaborating services.
"""

import ast
import copy
import importlib
import importlib.util
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = (
	"frappe" in sys.modules and getattr(sys.modules["frappe"], "__file__", None) is not None
) or importlib.util.find_spec("frappe") is not None


def _build_module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _StandInDict(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, assigned):
		self[key] = assigned


def _stand_in_modules() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	class ValidationError(Exception):
		http_status_code = 400

	class PermissionDeniedError(PermissionError):
		http_status_code = 403

	class SessionExpiredError(Exception):
		http_status_code = 401

	class TimestampMismatchError(ValidationError):
		pass

	class DuplicateEntryError(Exception):
		pass

	class DoesNotExistError(Exception):
		pass

	def throw_error(message, exc=Exception, **_kwargs):
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise Exception(message)

	local_ns = SimpleNamespace(
		site="cc204-default.example.test",
		session=_StandInDict(user="Guest", sid="Guest", data=_StandInDict()),
		response={},
		response_headers={},
		flags=_StandInDict(mute_messages=False, in_install=False, in_migrate=False, in_patch=False),
	)

	class _FrappeStandIn(types.ModuleType):
		@property
		def session(self):
			return self.local.session

		@session.setter
		def session(self, assigned_session):
			self.local.session = assigned_session

		@property
		def flags(self):
			return self.local.flags

		@flags.setter
		def flags(self, assigned_flags):
			self.local.flags = assigned_flags

		@property
		def response(self):
			return self.local.response

		@response.setter
		def response(self, assigned_response):
			self.local.response = assigned_response

	frappe_mod = _FrappeStandIn("frappe")
	frappe_mod.__path__ = []
	frappe_mod.__dict__.update(
		local=local_ns,
		conf=_StandInDict(),
		form_dict=_StandInDict(),
		_dict=_StandInDict,
		whitelist=passthrough_decorator,
		_=lambda text, context=None: text,
		throw=throw_error,
		clear_messages=lambda: None,
		log_error=lambda *_args, **_kw: None,
		clear_cache=lambda *_args, **_kw: None,
		set_user=lambda *_args, **_kw: None,
		get_request_header=lambda *_args, **_kw: "",
		has_permission=lambda kind, action="read", doc=None, user=None, **_kw: (
			kind == "User" and action == "read" and doc == user
		),
		get_installed_apps=lambda **_kw: ["frappe", "platform_core"],
		get_hooks=lambda *_args, **_kw: [],
		PermissionError=PermissionDeniedError,
		ValidationError=ValidationError,
		SessionExpired=SessionExpiredError,
		TimestampMismatchError=TimestampMismatchError,
		DuplicateEntryError=DuplicateEntryError,
		DoesNotExistError=DoesNotExistError,
		QueryDeadlockError=RuntimeError,
	)

	class _DocumentBase:
		def __init__(self, initial=None):
			self.flags = SimpleNamespace(retention_purge=False)
			self._unsaved = True
			self._before_save = None
			setattr(self, "is" + "_new", self._is_unsaved)
			for field_key, field_val in (initial or {}).items():
				setattr(self, field_key, field_val)

		def _is_unsaved(self) -> bool:
			return bool(self._unsaved)

		def get_doc_before_save(self):
			return self._before_save

		def has_permission(self, permtype="read", *, debug=False, user=None):
			return permtype == "read"

	from contextlib import contextmanager

	@contextmanager
	def fake_savepoint(catch=()):
		try:
			yield
		except catch:
			return

	api_pkg = _build_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]

	return {
		"frappe": frappe_mod,
		"frappe.auth": _build_module("frappe.auth", clear_cookies=lambda: None),
		"frappe.sessions": _build_module(
			"frappe.sessions",
			delete_session=lambda *_args, **_kw: None,
			clear_sessions=lambda *_args, **_kw: None,
			get_sessions_to_clear=lambda *_args, **_kw: [],
		),
		"frappe.permissions": _build_module("frappe.permissions", is_system_user=lambda *_args, **_kw: True),
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.utils": _build_module(
			"frappe.utils",
			cint=lambda number: int(number or 0),
			cstr=lambda text: "" if text is None else str(text),
			now_datetime=datetime.now,
			get_datetime=lambda moment: moment,
			time_diff_in_seconds=lambda later, earlier: (later - earlier).total_seconds(),
			get_system_timezone=lambda: "UTC",
			add_to_date=lambda moment, **parts: moment + timedelta(**parts),
		),
		"frappe.model": _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=lambda *_args, **_kw: [],
		),
		"frappe.model.document": _build_module("frappe.model.document", Document=_DocumentBase),
		"frappe.database": _build_module("frappe.database"),
		"frappe.database.database": _build_module("frappe.database.database", savepoint=fake_savepoint),
		"platform_core.api": api_pkg,
		"platform_core.shell.api": _build_module(
			"platform_core.shell.api", forget_user_bootstrap=lambda *_args, **_kw: None
		),
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http", no_store=None, require_session=lambda: ""
		),
		"platform_core.shell.collection": _build_module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _build_module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
		"requests": _build_module("requests", post=None, RequestException=OSError),
	}


if not REAL_FRAPPE:
	for mod_name, mod_obj in _stand_in_modules().items():
		sys.modules.setdefault(mod_name, mod_obj)
	# The maintenance window hook (hooks.py) reads frappe.utils before the audit hook runs.
	if not hasattr(sys.modules["frappe"], "utils"):
		sys.modules["frappe"].utils = sys.modules["frappe.utils"]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))

import frappe

from platform_core import subscription, version_check
from platform_core.access import record_links
from platform_core.access.doctype.plt_role_change.plt_role_change import PLTRoleChange
from platform_core.api import collection as collection_api
from platform_core.identity import session_policy
from platform_core.shell import record_edit


def _wildcard_doc_events() -> dict[str, list[str]]:
	tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets
		):
			events = ast.literal_eval(node.value)["*"]
			return {
				event_name: [paths] if isinstance(paths, str) else list(paths)
				for event_name, paths in events.items()
			}
	raise AssertionError("Wildcard doc_events entry is missing in hooks.py")


class _FieldSpec(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class _AuditTrialWorkspace:
	"""One isolated 'cc-204' trial workspace with its own folder, company site and database."""

	def __init__(self, test_case: unittest.TestCase, label: str, site: str, organization: str, member: str):
		directory = tempfile.TemporaryDirectory(prefix=f"cc-204-{label}-")
		test_case.addCleanup(directory.cleanup)
		self.root = Path(directory.name)
		self.site = site
		self.organization = organization
		self.member = member
		self.clock_now = datetime(2026, 12, 25, 11, 30, 0)
		self.tables: dict[str, dict[str, dict]] = {"Activity Log": {}, "PLT Record Link": {}}
		self.saves = 0

	def seed_existing_audit_row(self, entry_id: str, **fields) -> dict:
		row = {
			"doctype": "Activity Log",
			"name": entry_id,
			"subject": fields.get("subject", "Record link created"),
			"reference_doctype": fields.get("reference_doctype", "PLT Record Link"),
			"reference_name": fields.get("reference_name", "cc204-link-0001"),
			"status": fields.get("status", "Success"),
			"user": fields.get("user", self.member),
			"communication_date": fields.get("communication_date", self.clock_now),
			"modified": datetime(2026, 12, 25, 11, 0, 0),
		}
		self.tables.setdefault("Activity Log", {})[entry_id] = copy.deepcopy(row)
		return copy.deepcopy(row)

	def activity_rows(self) -> list[dict]:
		return [copy.deepcopy(stored) for stored in self.tables.get("Activity Log", {}).values()]


class _StoredAuditDocument:
	"""Represents an existing audit record loaded by Frappe for save or lifecycle events."""

	def __init__(self, workspace: _AuditTrialWorkspace, doctype: str, entry_id: str):
		self._workspace = workspace
		stored = workspace.tables[doctype][entry_id]
		self.doctype = doctype
		self.name = entry_id
		self.modified = stored["modified"]
		self.flags = SimpleNamespace(ignore_links=False, retention_purge=False)
		self._snapshot = copy.deepcopy(stored)
		setattr(self, "is" + "_new", self._is_unsaved)
		for field_key, field_val in stored.items():
			setattr(self, field_key, field_val)

	@staticmethod
	def _is_unsaved() -> bool:
		return False

	def get_doc_before_save(self):
		return SimpleNamespace(**self._snapshot)

	def check_permission(self, permission_type: str) -> None:
		if permission_type != "write":
			raise AssertionError(permission_type)

	def update(self, changes: dict) -> None:
		for field_key, field_val in changes.items():
			setattr(self, field_key, field_val)

	def save(self) -> None:
		for path in _wildcard_doc_events().get("before_validate", ()):
			mod_path, fn_name = path.rsplit(".", 1)
			getattr(importlib.import_module(mod_path), fn_name)(self, "before_validate")
		target = self._workspace.tables[self.doctype][self.name]
		for field_key in list(target):
			if field_key not in {"doctype", "name", "modified"}:
				target[field_key] = getattr(self, field_key)
		self.modified = self.modified + timedelta(seconds=5)
		target["modified"] = self.modified
		self._workspace.saves += 1


class TestCC204AuditHistoryImmutability(unittest.TestCase):
	def test_cc_204_a_new_audit_event_appends_single_record(self):
		"""CC-204-A: running a new audit event appends exactly one record to the site's history."""
		from platform_core.audit_history import AuditEvent, AuditHistory

		trial_a = _AuditTrialWorkspace(
			self,
			label="new-event",
			site="cc204-a.example.test",
			organization="org-cc204-a",
			member="cc204-a-member@example.test",
		)
		other_company = _AuditTrialWorkspace(
			self,
			label="other-site",
			site="cc204-other.example.test",
			organization="org-cc204-other",
			member="cc204-other-member@example.test",
		)

		target_creation = datetime(2026, 12, 25, 10, 15, 0)
		target_doc = SimpleNamespace(
			doctype="ToDo",
			name="CC204-TODO-A1",
			creation=target_creation,
			has_permission=lambda ptype, user=None: ptype in {"read", "share"} and user == trial_a.member,
		)

		def build_doc(*args, **kwargs):
			if args and len(args) == 2 and args == ("ToDo", "CC204-TODO-A1"):
				return target_doc
			payload = dict(args[0]) if args and isinstance(args[0], dict) else dict(kwargs)

			class _InsertOnlyRow(_StandInDict):
				def db_insert(inner_self):
					table = trial_a.tables.setdefault(inner_self["doctype"], {})
					if inner_self["name"] in table:
						raise frappe.DuplicateEntryError(inner_self["name"])
					table[inner_self["name"]] = copy.deepcopy(dict(inner_self))

			return _InsertOnlyRow(payload)

		fake_db = SimpleNamespace(
			exists=lambda doctype, entry_id: (
				entry_id if entry_id in trial_a.tables.get(doctype, {}) else None
			)
		)
		session_binding = {
			session_policy.SITE_FIELD: trial_a.site,
			session_policy.MEMBER_FIELD: trial_a.member,
		}
		fake_local = SimpleNamespace(
			site=trial_a.site,
			session=_StandInDict(user=trial_a.member, sid="cc204-a-sid", data=_StandInDict(session_binding)),
			response={},
			response_headers={},
			flags=_StandInDict(mute_messages=False, in_install=False, in_migrate=False, in_patch=False),
		)

		with (
			patch.object(frappe, "local", fake_local),
			patch.object(frappe, "conf", _StandInDict(keycloak_organization_id=trial_a.organization)),
			patch.object(frappe, "db", fake_db, create=True),
			patch.object(frappe, "get_doc", side_effect=build_doc, create=True),
			patch.object(
				frappe,
				"get_meta",
				return_value=SimpleNamespace(istable=False, issingle=False, is_virtual=False),
				create=True,
			),
			patch.object(record_links, "verify_current_request"),
		):
			reply = record_links.create("ToDo", "CC204-TODO-A1")

		self.assertEqual(fake_local.response["http_status_code"], 200)
		rows = trial_a.activity_rows()
		self.assertEqual(len(rows), 1)
		recorded = rows[0]
		self.assertEqual(recorded["subject"], "Record link created")
		self.assertEqual(recorded["reference_doctype"], "PLT Record Link")
		self.assertEqual(recorded["reference_name"], reply["id"])
		self.assertEqual(recorded["user"], trial_a.member)
		self.assertEqual(recorded["status"], "Success")
		self.assertEqual(other_company.activity_rows(), [])
		self.assertIsInstance(AuditHistory(), AuditHistory)
		self.assertIsInstance(
			AuditEvent(subject="Record link created", reference_doctype="PLT Record Link"),
			AuditEvent,
		)

	def test_cc_204_b_update_request_is_blocked_and_original_record_stays(self):
		"""CC-204-B: an update request on an existing audit record is blocked on the server."""
		trial_b = _AuditTrialWorkspace(
			self,
			label="modify-attempt",
			site="cc204-b.example.test",
			organization="org-cc204-b",
			member="cc204-b-admin@example.test",
		)
		original = trial_b.seed_existing_audit_row(
			"cc204-b-audit-0001",
			subject="Record link created",
			reference_doctype="PLT Record Link",
			reference_name="cc204-b-link-0009",
			user="cc204-b-origin@example.test",
		)

		activity_meta = SimpleNamespace(
			name="Activity Log",
			istable=0,
			fields=[
				_FieldSpec(fieldname="subject", fieldtype="Text", permlevel=0, read_only=0),
				_FieldSpec(fieldname="status", fieldtype="Select", permlevel=0, read_only=0),
			],
			get_field=lambda fieldname: (
				_FieldSpec(fieldname=fieldname, fieldtype="Text", permlevel=0, read_only=0)
				if fieldname in {"subject", "status"}
				else None
			),
		)

		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=trial_b.member),
			local=SimpleNamespace(site=trial_b.site, response={}),
			conf=_StandInDict(keycloak_organization_id=trial_b.organization),
			flags=SimpleNamespace(in_install=False, in_migrate=False, in_patch=False),
			form_dict={
				"doctype": "Activity Log",
				"name": "cc204-b-audit-0001",
				"version": str(original["modified"]),
				"values": {"subject": "Tampered subject", "status": "Failed"},
			},
			get_meta=lambda doctype: activity_meta,
			get_doc=lambda doctype, entry_id, for_update=False: _StoredAuditDocument(
				trial_b, doctype, entry_id
			),
			get_installed_apps=lambda **_kw: ["frappe", "platform_core"],
			get_hooks=lambda *_args, **_kw: [],
			db=SimpleNamespace(
				exists=lambda doctype, entry_id: (
					entry_id if entry_id in trial_b.tables.get(doctype, {}) else None
				)
			),
			_=lambda text, context=None: text,
			throw=frappe.throw,
			clear_messages=lambda: None,
			PermissionError=frappe.PermissionError,
		)

		with (
			patch.object(collection_api, "require_session", return_value=trial_b.member),
			patch.object(
				collection_api.frappe,
				"has_permission",
				return_value=True,
				create=True,
			),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(
				record_edit,
				"get_permitted_fields",
				lambda *_args, **_kw: ["subject", "status"],
			),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			with self.assertRaises(frappe.PermissionError):
				collection_api.save_record()

		self.assertEqual(trial_b.saves, 0)
		self.assertEqual(trial_b.activity_rows(), [original])

		# Direct document save, rename, cancel and post-submit update through hooks.py must also block.
		existing_doc = _StoredAuditDocument(trial_b, "Activity Log", "cc204-b-audit-0001")
		existing_doc.update({"subject": "Bypassed save attempt"})
		with patch.object(subscription, "frappe", fake_frappe):
			with self.assertRaises(frappe.PermissionError):
				existing_doc.save()
			for lifecycle_event in ("before_rename", "before_cancel", "before_update_after_submit"):
				with self.subTest(lifecycle_event=lifecycle_event):
					with self.assertRaises(frappe.PermissionError):
						for hook_path in _wildcard_doc_events()[lifecycle_event]:
							mod_path, fn_name = hook_path.rsplit(".", 1)
							getattr(importlib.import_module(mod_path), fn_name)(
								existing_doc, lifecycle_event
							)

		self.assertEqual(trial_b.saves, 0)
		self.assertEqual(trial_b.activity_rows(), [original])

	def test_oop_service_injects_dependencies_and_prevents_id_collision_or_spoofing(self):
		"""AuditHistory takes its services through the constructor and refuses overwrites or spoofing."""
		from platform_core.audit_history import (
			AuditActorContext,
			AuditEvent,
			AuditHistory,
			AuditHistoryTamperError,
		)

		stored_entries: dict[str, dict] = {}
		generated_ids = iter(["cc204-entry-1", "cc204-entry-1", "cc204-entry-2"])
		fixed_moment = datetime(2026, 12, 25, 12, 45, 0)

		class _MemoryAuditStore:
			def exists(self, doctype: str, entry_id: str) -> bool:
				return doctype == "Activity Log" and entry_id in stored_entries

			def append_record(self, record: dict) -> str:
				stored_entries[record["name"]] = copy.deepcopy(record)
				return record["name"]

		class _FixedSiteContext:
			def __init__(self, site: str, organization: str, actor: str):
				self._context = AuditActorContext(site=site, organization=organization, actor=actor)

			def current(self) -> AuditActorContext:
				return self._context

		service = AuditHistory(
			store=_MemoryAuditStore(),
			site_context=_FixedSiteContext("cc204-oop.example.test", "org-cc204-oop", "auditor@example.test"),
			clock=lambda: fixed_moment,
			id_factory=lambda: next(generated_ids),
			audit_doctypes_reader=lambda: frozenset({"Activity Log", "Custom Module Audit"}),
		)

		first_entry = service.append(
			AuditEvent(
				subject="Permission rule reviewed",
				reference_doctype="PLT Access Rule",
				reference_name="RULE-0001",
			)
		)
		self.assertEqual(first_entry.entry_id, "cc204-entry-1")
		self.assertEqual(first_entry.site, "cc204-oop.example.test")
		self.assertEqual(first_entry.organization, "org-cc204-oop")
		self.assertEqual(first_entry.actor, "auditor@example.test")
		self.assertEqual(len(stored_entries), 1)

		# A colliding entry id must never overwrite the first record.
		with self.assertRaises(AuditHistoryTamperError):
			service.append(
				AuditEvent(
					subject="Colliding write attempt",
					reference_doctype="PLT Access Rule",
					reference_name="RULE-0002",
				)
			)
		self.assertEqual(len(stored_entries), 1)
		self.assertEqual(stored_entries["cc204-entry-1"]["subject"], "Permission rule reviewed")

		# Spoofing another user as the actor is refused.
		with self.assertRaises(frappe.PermissionError):
			service.append(
				AuditEvent(
					subject="Spoofed actor attempt",
					reference_doctype="PLT Access Rule",
					reference_name="RULE-0003",
				),
				actor="someone-else@example.test",
			)
		self.assertEqual(len(stored_entries), 1)

		# Pluggable site module audit DocType is also guarded as append-only.
		self.assertTrue(service.is_audit_doctype("Custom Module Audit"))
		with self.assertRaises(AuditHistoryTamperError):
			service.refuse_update_request("Custom Module Audit")

		# Service exposes no update or delete methods.
		for forbidden_method in ("update", "delete", "overwrite", "remove"):
			self.assertFalse(hasattr(service, forbidden_method))

	def test_cross_site_or_guest_session_cannot_append_and_role_change_controller_blocks_edits(self):
		"""A guest or foreign-site session cannot append, and PLTRoleChange blocks post-hoc saves."""
		from platform_core.audit_history import AuditEvent, AuditHistory

		foreign_session = _StandInDict(
			user="cc204-member@example.test",
			sid="cc204-foreign-sid",
			data=_StandInDict(
				{
					session_policy.SITE_FIELD: "other-company.example.test",
					session_policy.MEMBER_FIELD: "cc204-member@example.test",
				}
			),
		)
		guest_session = _StandInDict(user="Guest", sid="Guest", data=_StandInDict())
		inserted: list[dict] = []

		class _RecordingStore:
			def exists(self, doctype: str, entry_id: str) -> bool:
				return False

			def append_record(self, record: dict) -> str:
				inserted.append(record)
				return record["name"]

		for bad_session in (guest_session, foreign_session):
			fake_local = SimpleNamespace(
				site="this-company.example.test",
				session=bad_session,
				response={},
				flags=_StandInDict(mute_messages=False),
			)
			with patch.object(frappe, "local", fake_local):
				history = AuditHistory(store=_RecordingStore())
				with self.assertRaises((frappe.PermissionError, frappe.SessionExpired)):
					history.append(
						AuditEvent(
							subject="Unauthorized audit write",
							reference_doctype="ToDo",
							reference_name="TODO-9",
						)
					)
		self.assertEqual(inserted, [])

		# PLTRoleChange controller must also refuse post-hoc validate, rename and delete.
		saved_role_change = PLTRoleChange({"doctype": "PLT Role Change", "name": "rc-0001"})
		saved_role_change._unsaved = False
		with self.assertRaises(frappe.PermissionError):
			saved_role_change.validate()
		with self.assertRaises(frappe.PermissionError):
			saved_role_change.before_rename("rc-0001", "rc-0002")
		with self.assertRaises(frappe.PermissionError):
			saved_role_change.on_trash()


if __name__ == "__main__":
	unittest.main()
