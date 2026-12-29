# SPDX-License-Identifier: MIT
"""CC-P380: submit and cancel a draft document through the shared panel endpoints.

Expected behaviour comes from task CC-P380 and `contracts/platform_core-collection.openapi.yaml`:

- CC-P380-A: a member with the `submit` right submits a draft sales, purchase or journal document.
  The document becomes submitted and the action is recorded with the member and the time.
  The same member with the `cancel` right cancels the submitted document.
- CC-P380-B: a member without the `submit` right is refused with HTTP 403. The document stays
  a draft and nothing is recorded.
- CC-P380-C: when the document changed after it was opened, the request gets HTTP 409
  `VersionConflictError` and the document stays a draft.
- Drafts first: the form save cannot set `docstatus`, so a new document is always a draft.

Each test builds its own isolated `cc-p380` trial site with invented invoice data and calls the
real product entry points `platform_core.api.collection.submit_record` and `cancel_record`.
The Frappe document is a stand-in; the real `Document.submit` and `Document.cancel` run on a bench.
"""

from __future__ import annotations

import html
import importlib
import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

SALES_INVOICE = "Sales Invoice"
PURCHASE_INVOICE = "Purchase Invoice"
JOURNAL_ENTRY = "Journal Entry"
NOTE_DOCTYPE = "Note"
APPROVER = "approver@cc-p380.example.test"
CLERK = "clerk@cc-p380.example.test"


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _StandInPermissionError(PermissionError):
	http_status_code = 403


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInTimestampMismatchError(_StandInValidationError):
	pass


def _stand_in_modules() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda wrapped: wrapped

	frappe_utils = _build_module(
		"frappe.utils",
		cstr=lambda raw: "" if raw is None else str(raw),
		sbool=bool,
		escape_html=html.escape,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: datetime(2026, 12, 29, 12, 0, 0),
		get_datetime=lambda raw: raw,
		add_to_date=lambda base, **_kw: base,
	)
	frappe_stub = _build_module(
		"frappe",
		conf={},
		whitelist=passthrough_decorator,
		has_permission=lambda *_args, **_kwargs: True,
		get_hooks=lambda _hook_name: [],
		get_roles=lambda _user=None: [],
		_=lambda text, lang=None, context=None: text,
		PermissionError=_StandInPermissionError,
		ValidationError=_StandInValidationError,
		DoesNotExistError=LookupError,
		TimestampMismatchError=_StandInTimestampMismatchError,
		UniqueValidationError=type("UniqueValidationError", (_StandInValidationError,), {}),
		local=SimpleNamespace(site="cc-p380.example.test", response={}, response_headers={}),
		db=SimpleNamespace(exists=lambda *_a, **_k: False, get_value=lambda *_a, **_k: None),
		utils=frappe_utils,
		clear_messages=lambda: None,
		log_error=lambda *_args, **_kwargs: None,
		only_for=lambda *_args, **_kwargs: None,
	)
	frappe_stub.__path__ = []
	api_pkg = _build_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_stub,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.model": _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=frozenset({"Section Break", "Column Break", "Tab Break", "HTML", "Button"}),
			get_permitted_fields=None,
		),
		"frappe.permissions": _build_module(
			"frappe.permissions",
			has_permission=lambda *_args, **_kwargs: True,
			is_system_user=lambda _user: True,
		),
		"requests": _build_module("requests", post=None, RequestException=OSError),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http",
			conditional_response=None,
			no_store=lambda: None,
			require_session=lambda: APPROVER,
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
		"platform_core.subscription": _build_module(
			"platform_core.subscription", require_export=lambda *_args, **_kwargs: None
		),
	}


def _load_product_modules():
	module_names = (
		"platform_core.api.collection",
		"platform_core.shell.document_status",
		"platform_core.shell.record_edit",
		"platform_core.shell.error_response",
		"platform_core.version_check",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(mod_name) for mod_name in module_names]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_ins = _stand_in_modules()
	saved_modules = {key: sys.modules[key] for key in stand_ins if key in sys.modules}
	sys.modules.update(stand_ins)
	try:
		return [importlib.import_module(mod_name) for mod_name in module_names]
	finally:
		for key in stand_ins:
			if key in saved_modules:
				sys.modules[key] = saved_modules[key]
			else:
				sys.modules.pop(key, None)


collection_api, document_status, record_edit, error_response, version_check = _load_product_modules()


class _Meta(SimpleNamespace):
	def get_field(self, fieldname: str):
		return None


class _StoredDocument:
	def __init__(self, doctype: str, name: str, modified: datetime) -> None:
		self.doctype = doctype
		self.name = name
		self.docstatus = 0
		self.modified = modified
		self.modified_by = "creator@cc-p380.example.test"
		self.comments: list[dict[str, object]] = []


class _DocumentDouble:
	"""Locked Frappe `Document` stand-in. `submit` and `cancel` move `docstatus` like Frappe."""

	def __init__(self, site: CC380TrialSite, stored: _StoredDocument, user: str) -> None:
		self._site = site
		self._stored = stored
		self._user = user
		self.doctype = stored.doctype
		self.name = stored.name
		self.docstatus = stored.docstatus
		self.modified = stored.modified
		self.modified_by = stored.modified_by

	def get_all_children(self) -> list:
		return []

	def check_permission(self, permission_type: str) -> None:
		if permission_type not in self._site.rights.get(self._user, set()):
			raise self._site.permission_error(f"No {permission_type} right on {self.doctype} for this company")

	def _store(self, new_status: int) -> None:
		self.check_permission({1: "submit", 2: "cancel"}[new_status])
		self.docstatus = new_status
		self.modified = self._site.advance_clock()
		self.modified_by = self._user
		self._stored.docstatus = new_status
		self._stored.modified = self.modified
		self._stored.modified_by = self._user

	def submit(self):
		if self.docstatus != 0:
			raise AssertionError("Frappe refuses to submit a non-draft")
		self._store(1)
		return self

	def cancel(self):
		if self.docstatus != 1:
			raise AssertionError("Frappe refuses to cancel a non-submitted document")
		self._store(2)
		return self

	def add_comment(self, comment_type: str = "Comment", text: str | None = None, **extra):
		entry = {"comment_type": comment_type, "text": text, "owner": self._user, "creation": self.modified}
		entry.update(extra)
		self._stored.comments.append(entry)
		return SimpleNamespace(**entry)


class CC380TrialSite:
	"""Isolated `cc-p380` trial site with draft sales, purchase and journal documents."""

	def __init__(self) -> None:
		self.site_name = "cc-p380.example.test"
		self.clock = datetime(2026, 12, 29, 9, 0, 0, 120000)
		self.permission_error = record_edit.frappe.PermissionError
		self.validation_error = record_edit.frappe.ValidationError
		self.metas = {
			SALES_INVOICE: _Meta(name=SALES_INVOICE, istable=0, is_submittable=1),
			PURCHASE_INVOICE: _Meta(name=PURCHASE_INVOICE, istable=0, is_submittable=1),
			JOURNAL_ENTRY: _Meta(name=JOURNAL_ENTRY, istable=0, is_submittable=1),
			NOTE_DOCTYPE: _Meta(name=NOTE_DOCTYPE, istable=0, is_submittable=0),
		}
		self.rights = {
			APPROVER: {"read", "write", "submit", "cancel"},
			CLERK: {"read", "write"},
		}
		self.documents = {
			(SALES_INVOICE, "ACC-SINV-2026-00001"): _StoredDocument(
				SALES_INVOICE, "ACC-SINV-2026-00001", self.clock
			),
			(PURCHASE_INVOICE, "ACC-PINV-2026-00001"): _StoredDocument(
				PURCHASE_INVOICE, "ACC-PINV-2026-00001", self.clock
			),
			(JOURNAL_ENTRY, "ACC-JV-2026-00001"): _StoredDocument(JOURNAL_ENTRY, "ACC-JV-2026-00001", self.clock),
			(NOTE_DOCTYPE, "NOTE-0001"): _StoredDocument(NOTE_DOCTYPE, "NOTE-0001", self.clock),
		}
		self.last_response: dict[str, object] = {}

	def advance_clock(self) -> datetime:
		self.clock += timedelta(seconds=5)
		return self.clock

	def stored(self, doctype: str, name: str) -> _StoredDocument:
		return self.documents[(doctype, name)]

	def version(self, doctype: str, name: str) -> str:
		return str(self.stored(doctype, name).modified)

	def call(self, endpoint_name: str, user: str, form: dict[str, object]):
		"""Invoke the product HTTP entry point `platform_core.api.collection.<endpoint_name>`."""
		response_store: dict[str, object] = {}
		self.last_response = response_store

		def throw(message: str, exc_type=None):
			raise (exc_type or self.validation_error)(message)

		def get_meta(doctype: str):
			if doctype not in self.metas:
				raise LookupError(doctype)
			return self.metas[doctype]

		def get_doc(doctype: str, name: str | None = None, for_update: bool = False):
			if not for_update:
				raise AssertionError("submit and cancel must lock the record")
			stored = self.documents.get((doctype, name))
			if stored is None:
				raise LookupError(name)
			return _DocumentDouble(self, stored, user)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kw):
			return doctype == "User" and ptype == "read" and doc == user

		runtime = SimpleNamespace(
			conf={},
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(site=self.site_name, response=response_store, response_headers={}),
			form_dict=dict(form),
			get_meta=get_meta,
			get_doc=get_doc,
			has_permission=has_permission,
			_=lambda text, lang=None, context=None: text,
			throw=throw,
			clear_messages=lambda: None,
			log_error=lambda *_args, **_kwargs: None,
			PermissionError=self.permission_error,
			ValidationError=self.validation_error,
			DoesNotExistError=LookupError,
			TimestampMismatchError=record_edit.frappe.TimestampMismatchError,
		)
		endpoint = unwrap(getattr(collection_api, endpoint_name))
		with (
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(collection_api, "frappe", runtime),
			patch.object(document_status, "frappe", runtime),
			patch.object(record_edit, "frappe", runtime),
			patch.object(error_response, "frappe", runtime),
			patch.object(version_check, "frappe", runtime),
			patch.object(version_check, "_", runtime._),
		):
			return endpoint()


def _form(site: CC380TrialSite, doctype: str, name: str, version: str | None = None) -> dict[str, object]:
	return {"doctype": doctype, "name": name, "version": version or site.version(doctype, name)}


class TestCCP380SubmitAndCancel(unittest.TestCase):
	def test_authorized_member_submits_draft_and_action_is_recorded(self):
		"""CC-P380-A: the draft becomes submitted; the member and the time are written to the record."""
		for doctype, name in (
			(SALES_INVOICE, "ACC-SINV-2026-00001"),
			(PURCHASE_INVOICE, "ACC-PINV-2026-00001"),
			(JOURNAL_ENTRY, "ACC-JV-2026-00001"),
		):
			with self.subTest(doctype=doctype):
				site = CC380TrialSite()
				stored = site.stored(doctype, name)
				self.assertEqual(stored.docstatus, 0)

				reply = site.call("submit_record", APPROVER, _form(site, doctype, name))

				self.assertEqual(stored.docstatus, 1)
				self.assertEqual(stored.modified_by, APPROVER)
				self.assertEqual(
					reply,
					{
						"name": name,
						"version": str(stored.modified),
						"docstatus": 1,
						"changed_by": APPROVER,
						"changed_at": str(stored.modified),
					},
				)
				self.assertEqual(len(stored.comments), 1)
				comment = stored.comments[0]
				self.assertEqual(comment["comment_type"], "Submitted")
				self.assertEqual(comment["owner"], APPROVER)
				self.assertEqual(comment["comment_email"], APPROVER)
				self.assertIn(APPROVER, comment["text"])
				self.assertIn(str(stored.modified), comment["text"])

	def test_authorized_member_cancels_submitted_document(self):
		"""CC-P380-A: cancellation uses the same endpoint pattern and is recorded too."""
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		site.call("submit_record", APPROVER, _form(site, SALES_INVOICE, stored.name))

		reply = site.call("cancel_record", APPROVER, _form(site, SALES_INVOICE, stored.name))

		self.assertEqual(stored.docstatus, 2)
		self.assertEqual(reply["docstatus"], 2)
		self.assertEqual(reply["changed_by"], APPROVER)
		self.assertEqual(reply["version"], str(stored.modified))
		self.assertEqual([entry["comment_type"] for entry in stored.comments], ["Submitted", "Cancelled"])

	def test_member_without_submit_right_is_refused_and_draft_stays(self):
		"""CC-P380-B: HTTP 403, the document stays a draft and nothing is recorded."""
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		before = stored.modified

		with self.assertRaises(site.permission_error) as refused:
			site.call("submit_record", CLERK, _form(site, SALES_INVOICE, stored.name))

		self.assertEqual(refused.exception.http_status_code, 403)
		# The detailed Frappe message may name another company. Only the generic text is returned.
		self.assertEqual(str(refused.exception), "Permission denied")
		self.assertEqual(stored.docstatus, 0)
		self.assertEqual(stored.modified, before)
		self.assertEqual(stored.comments, [])

	def test_member_without_cancel_right_is_refused(self):
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		site.call("submit_record", APPROVER, _form(site, SALES_INVOICE, stored.name))

		with self.assertRaises(site.permission_error):
			site.call("cancel_record", CLERK, _form(site, SALES_INVOICE, stored.name))

		self.assertEqual(stored.docstatus, 1)
		self.assertEqual(len(stored.comments), 1)

	def test_document_changed_after_opening_gets_conflict_warning(self):
		"""CC-P380-C: HTTP 409 with the latest version; the document stays a draft."""
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		opened_version = site.version(SALES_INVOICE, stored.name)
		stored.modified = site.advance_clock()

		with self.assertRaises(version_check.VersionConflictError) as conflict:
			site.call("submit_record", APPROVER, _form(site, SALES_INVOICE, stored.name, opened_version))

		self.assertEqual(conflict.exception.http_status_code, 409)
		self.assertEqual(
			site.last_response["conflict"],
			{
				"code": "VersionConflictError",
				"doctype": SALES_INVOICE,
				"name": stored.name,
				"current_version": str(stored.modified),
			},
		)
		self.assertEqual(stored.docstatus, 0)
		self.assertEqual(stored.comments, [])

	def test_only_a_draft_of_a_submittable_doctype_can_be_submitted(self):
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call("cancel_record", APPROVER, _form(site, SALES_INVOICE, stored.name))
		self.assertEqual(stored.docstatus, 0)

		site.call("submit_record", APPROVER, _form(site, SALES_INVOICE, stored.name))
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call("submit_record", APPROVER, _form(site, SALES_INVOICE, stored.name))
		self.assertEqual(stored.docstatus, 1)

		note = site.stored(NOTE_DOCTYPE, "NOTE-0001")
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call("submit_record", APPROVER, _form(site, NOTE_DOCTYPE, note.name))
		self.assertEqual(note.docstatus, 0)

	def test_missing_parameters_change_nothing(self):
		site = CC380TrialSite()
		stored = site.stored(SALES_INVOICE, "ACC-SINV-2026-00001")
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call("submit_record", APPROVER, {"doctype": SALES_INVOICE, "name": stored.name})
		self.assertEqual(stored.docstatus, 0)

	def test_form_save_cannot_set_docstatus(self):
		"""Drafts first: `save_record` refuses `docstatus`, so a new document is saved as a draft."""
		site = CC380TrialSite()
		runtime = SimpleNamespace(get_meta=lambda doctype: site.metas[doctype])

		def throw(message: str, exc_type=None):
			raise (exc_type or site.validation_error)(message)

		stub = SimpleNamespace(_=lambda text, context=None: text, throw=throw)
		with patch.object(record_edit, "frappe", stub):
			for doctype in (SALES_INVOICE, PURCHASE_INVOICE, JOURNAL_ENTRY):
				with self.subTest(doctype=doctype), self.assertRaises(record_edit.InvalidSaveRequest):
					record_edit.RecordWriteAuthorizer(runtime=runtime).authorize(
						doctype, APPROVER, {"docstatus": 1}, creating=True
					)


if __name__ == "__main__":
	unittest.main()
