# SPDX-License-Identifier: MIT
"""CC-P234 acceptance and unit tests for customer support replies, attachments and edits.

Each test opens its own isolated "cc-p234" trial directory and site context using fictional sample
records and an in-memory FakeHelpdesk collaborator:

- CC-P234-A: Customer writes a reply on their company ticket (`add_reply`), and FakeHelpdesk
  receives the reply once even when replayed with the same `Idempotency-Key`.
- CC-P234-B: Customer uploads an executable attachment (`upload_attachment_chunk`), and the server
  rejects it through `upload_guard` while valid chunked attachments assemble into private files.
- CC-P234-C: Customer edits a ticket with a stale `version` (`update_ticket`), and the server
  rejects the edit with HTTP 409 `VersionConflictError` without modifying the ticket.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import importlib.util
import struct
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInPermissionError(Exception):
	http_status_code = 403


class _StandInTimestampMismatchError(_StandInValidationError):
	http_status_code = 409


class _StandInFileTypeNotAllowedError(_StandInValidationError):
	http_status_code = 417


class _StandInQueryTimeoutError(Exception):
	pass


class _StandInQueryDeadlockError(Exception):
	pass


def _stand_in_module(module_name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _windows_pe_executable() -> bytes:
	"""Minimal Windows PE executable bytes used to verify `upload_guard` rejection."""
	dos_header = bytearray(b"MZ" + bytes(0x3E))
	dos_header[0x3C:0x40] = struct.pack("<I", 0x40)
	return bytes(dos_header) + b"PE\0\0" + bytes(32)


def _minimal_valid_pdf() -> bytes:
	"""Minimal ISO 32000 PDF with exact xref offsets accepted by both `upload_guard` and `pypdf`."""
	pdf_stream = b"%PDF-1.4\n"
	catalog_offset = len(pdf_stream)
	pdf_stream += b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
	pages_offset = len(pdf_stream)
	pdf_stream += b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
	xref_offset = len(pdf_stream)
	trailer_block = (
		b"xref\n0 3\n"
		b"0000000000 65535 f \n"
		+ f"{catalog_offset:010d} 00000 n \n".encode("ascii")
		+ f"{pages_offset:010d} 00000 n \n".encode("ascii")
		+ b"trailer\n<< /Size 3 /Root 1 0 R >>\n"
		+ f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
	)
	return pdf_stream + trailer_block


def _stand_in_frappe_modules() -> dict[str, types.ModuleType]:
	def whitelist(*_args: object, **_kwargs: object):
		def decorate(endpoint_fn):
			return endpoint_fn

		return decorate

	def throw_error(message: str, exc: type[BaseException] = _StandInValidationError):
		if isinstance(exc, BaseException):
			raise exc
		raise exc(message)

	class StandInCriterion:
		@staticmethod
		def all(conditions):
			return tuple(conditions)

	class StandInDict(dict):
		def __getattr__(self, key: str):
			return self.get(key)

		def __setattr__(self, key: str, assigned: object) -> None:
			self[key] = assigned

	class StandInDocument:
		pass

	fixed_moment = datetime(2026, 12, 26, 10, 0, 0, tzinfo=UTC)

	def add_to_date(base_moment, seconds: int = 0, hours: int = 0):
		from datetime import timedelta

		return base_moment + timedelta(seconds=seconds, hours=hours)

	frappe_module = _stand_in_module(
		"frappe",
		whitelist=whitelist,
		_=lambda text, context=None: text,
		_dict=StandInDict,
		ValidationError=_StandInValidationError,
		PermissionError=_StandInPermissionError,
		TimestampMismatchError=_StandInTimestampMismatchError,
		DoesNotExistError=LookupError,
		QueryTimeoutError=_StandInQueryTimeoutError,
		QueryDeadlockError=_StandInQueryDeadlockError,
		local=SimpleNamespace(),
		session=StandInDict(user="Guest", sid="Guest"),
		conf={},
		flags=SimpleNamespace(mute_messages=False),
		form_dict={},
		request=None,
		response={},
		throw=throw_error,
	)
	frappe_module.__path__ = []

	api_pkg = _stand_in_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE_ROOT / "api")]
	identity_pkg = _stand_in_module("platform_core.identity")
	identity_pkg.__path__ = [str(PACKAGE_ROOT / "identity")]
	idempotency_pkg = _stand_in_module("platform_core.idempotency")
	idempotency_pkg.__path__ = [str(PACKAGE_ROOT / "idempotency")]

	return {
		"frappe": frappe_module,
		"frappe.model": _stand_in_module("frappe.model"),
		"frappe.model.document": _stand_in_module("frappe.model.document", Document=StandInDocument),
		"frappe.rate_limiter": _stand_in_module("frappe.rate_limiter", rate_limit=whitelist),
		"frappe.core": _stand_in_module("frappe.core"),
		"frappe.core.api": _stand_in_module("frappe.core.api"),
		"frappe.core.api.file": _stand_in_module(
			"frappe.core.api.file", get_max_file_size=lambda: 25 * 1024 * 1024
		),
		"frappe.core.doctype": _stand_in_module("frappe.core.doctype"),
		"frappe.core.doctype.file": _stand_in_module("frappe.core.doctype.file"),
		"frappe.core.doctype.file.exceptions": _stand_in_module(
			"frappe.core.doctype.file.exceptions",
			FileTypeNotAllowed=_StandInFileTypeNotAllowedError,
		),
		"frappe.utils": _stand_in_module(
			"frappe.utils",
			add_to_date=add_to_date,
			get_datetime=lambda raw: raw,
			now_datetime=lambda: fixed_moment,
			cint=lambda raw: int(raw or 0),
		),
		"frappe.utils.password": _stand_in_module("frappe.utils.password", get_encryption_key=None),
		"frappe.utils.response": _stand_in_module(
			"frappe.utils.response", make_access_log=None, send_private_file=None
		),
		"pypika": _stand_in_module("pypika"),
		"pypika.terms": _stand_in_module("pypika.terms", Criterion=StandInCriterion),
		"platform_core.api": api_pkg,
		"platform_core.identity": identity_pkg,
		"platform_core.idempotency": idempotency_pkg,
		"platform_core.access.engine": _stand_in_module("platform_core.access.engine"),
		"platform_core.access.rules": _stand_in_module("platform_core.access.rules", active_rules=dict),
	}


_STAND_IN_MODULES: dict[str, types.ModuleType] | None = None if REAL_FRAPPE else _stand_in_frappe_modules()


def _load_support_modules():
	module_names = (
		"platform_core.site_guard",
		"platform_core.upload_guard",
		"platform_core.version_check",
		"platform_core.access.files",
		"platform_core.idempotency.core",
		"platform_core.idempotency.write_guard",
		"platform_core.customer_support",
		"platform_core.api.support",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in module_names)
	with patch.dict(sys.modules, _STAND_IN_MODULES):
		if str(PACKAGE_ROOT.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE_ROOT.parent))
		loaded = tuple(importlib.import_module(name) for name in module_names)
		for name, mod in zip(module_names, loaded, strict=True):
			_STAND_IN_MODULES[name] = mod
		return loaded


(
	site_guard,
	upload_guard,
	version_check,
	access_files,
	idempotency_core,
	write_guard,
	customer_support,
	support_api,
) = _load_support_modules()


@dataclass
class FakeTicket:
	name: str
	company: str
	site: str
	subject: str
	description: str
	status: str = "Open"
	modified: str = "2026-12-26 10:00:00.000000"
	revision_counter: int = 1


@dataclass
class FakeReply:
	name: str
	ticket: str
	company: str
	site: str
	author: str
	message: str
	attachments: tuple[str, ...] = ()


@dataclass
class FakeSavedFile:
	name: str
	owner: str
	company_site: str
	file_name: str
	file_url: str
	content: bytes
	is_private: bool
	attached_to_doctype: str | None
	attached_to_name: str | None


@dataclass
class FakeHelpdesk:
	"""In-memory Helpdesk representation verifying replies, private attachments and ticket versions."""

	tickets: dict[str, FakeTicket] = field(default_factory=dict)
	replies: list[FakeReply] = field(default_factory=list)
	files: dict[str, FakeSavedFile] = field(default_factory=dict)

	def seed_ticket(
		self,
		*,
		name: str,
		company: str,
		site: str,
		subject: str,
		description: str,
		status: str = "Open",
		modified: str = "2026-12-26 10:00:00.000000",
	) -> FakeTicket:
		seeded = FakeTicket(
			name=name,
			company=company,
			site=site,
			subject=subject,
			description=description,
			status=status,
			modified=modified,
		)
		self.tickets[name] = seeded
		return seeded

	def read_ticket(self, ticket_name: str):
		found = self.tickets.get(ticket_name)
		if found is None:
			return None
		return customer_support.SupportTicketRecord(
			name=found.name,
			company=found.company,
			site=found.site,
			subject=found.subject,
			description=found.description,
			status=found.status,
			modified=found.modified,
		)

	def verify_private_attachments(self, ticket_name: str, attachment_ids) -> tuple[str, ...]:
		frappe_runtime = sys.modules["frappe"]
		verified_ids: list[str] = []
		for file_id in attachment_ids:
			stored_file = self.files.get(file_id)
			if (
				stored_file is None
				or not stored_file.is_private
				or stored_file.attached_to_doctype != "HD Ticket"
				or stored_file.attached_to_name != ticket_name
			):
				frappe_runtime.throw("Not permitted", frappe_runtime.PermissionError)
			verified_ids.append(stored_file.name)
		return tuple(verified_ids)

	def create_reply(self, *, scope, ticket_name: str, message: str, attachments: tuple[str, ...]):
		reply_id = f"HREP-{len(self.replies) + 1:04d}"
		recorded = FakeReply(
			name=reply_id,
			ticket=ticket_name,
			company=scope.company,
			site=scope.site,
			author=scope.user,
			message=message,
			attachments=tuple(attachments),
		)
		self.replies.append(recorded)
		return customer_support.TicketReplyRecord(
			name=recorded.name,
			ticket=recorded.ticket,
			message=recorded.message,
			author=recorded.author,
			attachments=recorded.attachments,
		)

	def update_ticket_with_version(
		self,
		*,
		scope,
		ticket_name: str,
		version: str,
		changes: dict[str, str],
	) -> dict[str, str]:
		frappe_runtime = sys.modules["frappe"]
		target_ticket = self.tickets.get(ticket_name)
		if (
			target_ticket is None
			or target_ticket.company != scope.company
			or target_ticket.site != scope.site
		):
			frappe_runtime.throw("Not permitted", frappe_runtime.PermissionError)
		locked_doc = SimpleNamespace(
			doctype="HD Ticket",
			name=target_ticket.name,
			modified=target_ticket.modified,
		)
		version_check.check_version(locked_doc, version)
		for field_name, updated_text in changes.items():
			setattr(target_ticket, field_name, updated_text)
		target_ticket.revision_counter += 1
		target_ticket.modified = f"2026-12-26 10:00:{target_ticket.revision_counter:02d}.000000"
		return {"name": target_ticket.name, "version": target_ticket.modified}


class _TrialAssembledFileWriter:
	"""File writer collaborator saving verified private files into FakeHelpdesk and trial disk."""

	def __init__(self, helpdesk: FakeHelpdesk, private_files_dir: Path) -> None:
		self._helpdesk = helpdesk
		self._private_files_dir = private_files_dir

	def write_file(self, session, content: bytes):
		self._private_files_dir.mkdir(parents=True, exist_ok=True)
		file_id = f"FILE-{len(self._helpdesk.files) + 1:04d}"
		file_url = (
			f"/private/files/{session.file_name}" if session.is_private else f"/files/{session.file_name}"
		)
		(self._private_files_dir / f"{file_id}-{session.file_name}").write_bytes(content)
		self._helpdesk.files[file_id] = FakeSavedFile(
			name=file_id,
			owner=session.owner,
			company_site=session.company_site,
			file_name=session.file_name,
			file_url=file_url,
			content=content,
			is_private=bool(session.is_private),
			attached_to_doctype=session.attached_to_doctype,
			attached_to_name=session.attached_to_name,
		)
		return access_files.CompletedUpload(
			upload_id=session.upload_id,
			file_id=file_id,
			file_name=session.file_name,
			file_url=file_url,
			file_size=len(content),
			content_hash=hashlib.sha256(content).hexdigest(),
			is_private=bool(session.is_private),
			attached_to_doctype=session.attached_to_doctype,
			attached_to_name=session.attached_to_name,
		)


@dataclass
class SupportTrialSandbox:
	"""Isolated "cc-p234" trial site context wiring the real endpoints to FakeHelpdesk."""

	root_dir: Path
	site_name: str
	company_id: str
	helpdesk: FakeHelpdesk
	active_memberships: set[tuple[str, str]]
	permitted_tickets: dict[tuple[str, str], set[str]]
	support_api: types.ModuleType
	idempotency_core: types.ModuleType
	version_check: types.ModuleType
	file_type_error: type[BaseException]
	frappe_runtime: types.ModuleType
	request_headers: dict[str, str]
	response_container: dict[str, object]
	response_headers: dict[str, str]

	def switch_request(
		self,
		*,
		user: str,
		site: str | None = None,
		company: str | None = None,
		idempotency_key: str | None = None,
		payload: dict[str, object] | None = None,
	) -> None:
		active_site = site if site is not None else self.site_name
		active_company = company if company is not None else self.company_id
		self.request_headers.clear()
		if idempotency_key is not None:
			self.request_headers["Idempotency-Key"] = idempotency_key
		self.response_container.clear()
		self.response_headers.clear()
		self.frappe_runtime.local.session.user = user
		self.frappe_runtime.local.session["sid"] = "Guest" if user == "Guest" else "sid-member"
		self.frappe_runtime.conf["keycloak_organization_id"] = active_company
		self.frappe_runtime.local.site = active_site
		self.frappe_runtime.local.form_dict = dict(payload or {})
		self.frappe_runtime.local.request = SimpleNamespace(
			host=active_site,
			headers=self.request_headers,
			files={},
		)
		if not REAL_FRAPPE:
			self.frappe_runtime.session.user = user
			self.frappe_runtime.form_dict = self.frappe_runtime.local.form_dict
			self.frappe_runtime.request = self.frappe_runtime.local.request


@contextmanager
def _preserve_local_attributes(local_target, **assigned_attributes: object):
	sentinel = object()
	prior_attributes = {
		attr_name: getattr(local_target, attr_name, sentinel) for attr_name in assigned_attributes
	}
	for attr_name, attr_entry in assigned_attributes.items():
		setattr(local_target, attr_name, attr_entry)
	try:
		yield
	finally:
		for attr_name, prior_entry in prior_attributes.items():
			if prior_entry is sentinel:
				if hasattr(local_target, attr_name):
					delattr(local_target, attr_name)
			else:
				setattr(local_target, attr_name, prior_entry)


@contextmanager
def open_cc_p234_trial(
	*,
	site_name: str = "cc-p234.test",
	company_id: str = "org-cc-p234-alpha",
	member_email: str = "deniz@cc-p234.example.test",
):
	"""Open an isolated cc-p234 trial site directory and wire `platform_core.api.support`."""
	with ExitStack() as cleanup_stack:
		if not REAL_FRAPPE and _STAND_IN_MODULES is not None:
			cleanup_stack.enter_context(patch.dict(sys.modules, _STAND_IN_MODULES))

		frappe_runtime = sys.modules["frappe"]
		file_exceptions = importlib.import_module("frappe.core.doctype.file.exceptions")
		file_type_error = file_exceptions.FileTypeNotAllowed

		trial_root = Path(cleanup_stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-p234-")))
		helpdesk = FakeHelpdesk()
		active_memberships: set[tuple[str, str]] = {(member_email, company_id)}
		permitted_tickets: dict[tuple[str, str], set[str]] = {}

		request_headers: dict[str, str] = {"Idempotency-Key": str(uuid4())}
		response_container: dict[str, object] = {}
		response_headers: dict[str, str] = {}

		def has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
			caller = user or frappe_runtime.session.user
			if not caller or caller == "Guest":
				return False
			if doctype == "User":
				return doc in (None, caller)
			if doctype != "HD Ticket":
				return False
			if doc is None:
				return True
			ticket_id = doc if isinstance(doc, str) else getattr(doc, "name", "")
			allowed_actions = permitted_tickets.get((caller, str(ticket_id)))
			if allowed_actions is None:
				ticket_row = helpdesk.tickets.get(str(ticket_id))
				return ticket_row is not None
			return ptype in allowed_actions

		def db_exists(doctype: str, filters=None):
			if doctype == "DocType":
				return filters in ("HD Ticket", "File", "User")
			if doctype == "PLT Organization Membership" and isinstance(filters, dict):
				candidate_pair = (str(filters.get("user", "")), str(filters.get("organization", "")))
				if filters.get("status") == "active" and candidate_pair in active_memberships:
					return f"MEM-{candidate_pair[0]}"
				return None
			if doctype == "HD Ticket" and isinstance(filters, str):
				return filters if filters in helpdesk.tickets else None
			return None

		def site_chunk_dir() -> Path:
			current_site = getattr(frappe_runtime.local, "site", "") or site_name
			return trial_root / current_site / "private" / "resumable_uploads"

		def site_private_files_dir() -> Path:
			current_site = getattr(frappe_runtime.local, "site", "") or site_name
			return trial_root / current_site / "private" / "files"

		chunk_store = access_files.SiteDirectoryChunkStore(directory_resolver=site_chunk_dir)
		file_writer = _TrialAssembledFileWriter(helpdesk, site_private_files_dir())
		scope_gateway = customer_support.FrappeSupportScopeGateway()
		upload_access_gateway = customer_support.SupportUploadAccessGateway(
			scope_gateway=scope_gateway,
			helpdesk_gateway=helpdesk,
		)
		upload_service = access_files.ResumableUploadService(
			access_gateway=upload_access_gateway,
			chunk_store=chunk_store,
			file_writer=file_writer,
		)
		idempotency_service = write_guard.WriteIdempotencyService(
			store=write_guard.InMemoryWriteIdempotencyStore(),
			clock=write_guard.SiteClock(),
		)
		file_key_store = customer_support.DirectoryChunkUploadKeyStore(directory_resolver=site_chunk_dir)
		service = customer_support.CustomerSupportService(
			scope_gateway=scope_gateway,
			helpdesk_gateway=helpdesk,
			upload_service=upload_service,
			idempotency_service=idempotency_service,
			chunk_store=chunk_store,
			file_key_store=file_key_store,
		)

		cleanup_stack.enter_context(
			patch.object(frappe_runtime, "has_permission", has_permission, create=True)
		)
		cleanup_stack.enter_context(
			patch.object(
				frappe_runtime,
				"get_installed_apps",
				lambda *_args, **_kwargs: ["frappe", "platform_core"],
				create=True,
			)
		)
		cleanup_stack.enter_context(
			patch.object(frappe_runtime, "get_roles", lambda user=None: ["Website User"], create=True)
		)
		cleanup_stack.enter_context(
			patch.object(frappe_runtime, "get_system_settings", lambda _key: None, create=True)
		)
		cleanup_stack.enter_context(
			patch.object(frappe_runtime, "db", SimpleNamespace(exists=db_exists), create=True)
		)
		trial_session = frappe_runtime._dict(user=member_email, sid="sid-member")
		if REAL_FRAPPE:
			merged_conf = frappe_runtime._dict(dict(getattr(frappe_runtime.local, "conf", {}) or {}))
			merged_conf["keycloak_organization_id"] = company_id
			cleanup_stack.enter_context(
				_preserve_local_attributes(
					frappe_runtime.local,
					site=site_name,
					request=SimpleNamespace(host=site_name, headers=request_headers, files={}),
					form_dict={},
					response=response_container,
					response_headers=response_headers,
					session=trial_session,
					conf=merged_conf,
				)
			)
		else:
			cleanup_stack.enter_context(
				patch.object(
					frappe_runtime,
					"local",
					SimpleNamespace(
						site=site_name,
						request=SimpleNamespace(host=site_name, headers=request_headers, files={}),
						form_dict={},
						response=response_container,
						response_headers=response_headers,
						session=trial_session,
					),
					create=True,
				)
			)
			cleanup_stack.enter_context(patch.object(frappe_runtime, "session", trial_session, create=True))
			cleanup_stack.enter_context(
				patch.object(
					frappe_runtime,
					"conf",
					{"keycloak_organization_id": company_id},
					create=True,
				)
			)
			cleanup_stack.enter_context(
				patch.object(frappe_runtime, "response", response_container, create=True)
			)
		cleanup_stack.enter_context(patch.object(support_api, "customer_support_service", lambda: service))

		sandbox = SupportTrialSandbox(
			root_dir=trial_root,
			site_name=site_name,
			company_id=company_id,
			helpdesk=helpdesk,
			active_memberships=active_memberships,
			permitted_tickets=permitted_tickets,
			support_api=support_api,
			idempotency_core=idempotency_core,
			version_check=version_check,
			file_type_error=file_type_error,
			frappe_runtime=frappe_runtime,
			request_headers=request_headers,
			response_container=response_container,
			response_headers=response_headers,
		)
		sandbox.switch_request(user=member_email, idempotency_key=str(uuid4()))
		yield sandbox


class TestCCP234CustomerSupport(unittest.TestCase):
	"""Verify CC-P234-A, CC-P234-B and CC-P234-C through `platform_core.api.support`."""

	def test_cc_p234_a_customer_reply_reaches_fake_helpdesk_once(self):
		with open_cc_p234_trial(
			site_name="cc-p234-a.test",
			company_id="org-cc-p234-a",
			member_email="elif@cc-p234-a.example.test",
		) as trial:
			trial.helpdesk.seed_ticket(
				name="HD-1001",
				company="org-cc-p234-a",
				site="cc-p234-a.test",
				subject="Faturalama sorusu",
				description="Son donem faturasi gorunmuyor.",
			)
			action_key = str(uuid4())
			body = {"ticket": "HD-1001", "message": "Ekran goruntusunu kontrol ettik, sorun suruyor."}
			trial.switch_request(
				user="elif@cc-p234-a.example.test",
				idempotency_key=action_key,
				payload=body,
			)

			first_reply = trial.support_api.add_reply(**body)
			self.assertEqual(len(trial.helpdesk.replies), 1)
			recorded = trial.helpdesk.replies[0]
			self.assertEqual(recorded.ticket, "HD-1001")
			self.assertEqual(recorded.company, "org-cc-p234-a")
			self.assertEqual(recorded.site, "cc-p234-a.test")
			self.assertEqual(recorded.author, "elif@cc-p234-a.example.test")
			self.assertEqual(recorded.message, "Ekran goruntusunu kontrol ettik, sorun suruyor.")
			self.assertEqual(
				first_reply,
				{
					"name": recorded.name,
					"ticket": "HD-1001",
					"message": "Ekran goruntusunu kontrol ettik, sorun suruyor.",
					"author": "elif@cc-p234-a.example.test",
					"attachments": [],
				},
			)

			# Duplicate submission with the same Idempotency-Key returns the same reply without a second entry.
			trial.switch_request(
				user="elif@cc-p234-a.example.test",
				idempotency_key=action_key,
				payload=body,
			)
			replayed_reply = trial.support_api.add_reply(**body)
			self.assertEqual(replayed_reply, first_reply)
			self.assertEqual(len(trial.helpdesk.replies), 1)
			self.assertEqual(trial.response_headers.get("Idempotent-Replayed"), "true")

			# Reusing the same Idempotency-Key with different details is rejected with 422.
			altered_body = {"ticket": "HD-1001", "message": "Baska bir metin"}
			trial.switch_request(
				user="elif@cc-p234-a.example.test",
				idempotency_key=action_key,
				payload=altered_body,
			)
			with self.assertRaises(trial.idempotency_core.IdempotencyKeyReusedError) as conflict_err:
				trial.support_api.add_reply(**altered_body)
			self.assertEqual(conflict_err.exception.http_status_code, 422)
			self.assertEqual(len(trial.helpdesk.replies), 1)

	def test_cc_p234_b_executable_attachment_is_rejected_by_upload_guard(self):
		with open_cc_p234_trial(
			site_name="cc-p234-b.test",
			company_id="org-cc-p234-b",
			member_email="mert@cc-p234-b.example.test",
		) as trial:
			trial.helpdesk.seed_ticket(
				name="HD-2001",
				company="org-cc-p234-b",
				site="cc-p234-b.test",
				subject="Dosya yukleme hatasi",
				description="Log eklemek istiyorum.",
			)

			# Disguised Windows PE executable split across two chunks must be rejected on assembly.
			pe_bytes = _windows_pe_executable()
			first_half = pe_bytes[:24]
			second_half = pe_bytes[24:]

			chunk_zero_body = {
				"ticket": "HD-2001",
				"file_name": "belge.pdf",
				"chunk_index": 0,
				"chunk_count": 2,
				"total_size": len(pe_bytes),
				"content": base64.b64encode(first_half).decode("ascii"),
			}
			trial.switch_request(
				user="mert@cc-p234-b.example.test",
				idempotency_key=str(uuid4()),
				payload=chunk_zero_body,
			)
			progress = trial.support_api.upload_attachment_chunk(**chunk_zero_body)
			self.assertFalse(progress["complete"])
			self.assertTrue(progress["is_private"])
			upload_id = str(progress["upload_id"])

			chunk_one_body = {
				"ticket": "HD-2001",
				"upload_id": upload_id,
				"chunk_index": 1,
				"content": base64.b64encode(second_half).decode("ascii"),
			}
			trial.switch_request(
				user="mert@cc-p234-b.example.test",
				idempotency_key=str(uuid4()),
				payload=chunk_one_body,
			)
			with self.assertRaises(trial.file_type_error):
				trial.support_api.upload_attachment_chunk(**chunk_one_body)
			self.assertEqual(trial.helpdesk.files, {})

			# Direct .exe or shell script upload is rejected as well.
			for bad_name, bad_bytes in (
				("kurulum.exe", pe_bytes),
				("calistir.sh", b"#!/bin/sh\necho pwned\n"),
				("etiket.png", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
			):
				bad_body = {
					"ticket": "HD-2001",
					"file_name": bad_name,
					"content": base64.b64encode(bad_bytes).decode("ascii"),
				}
				trial.switch_request(
					user="mert@cc-p234-b.example.test",
					idempotency_key=str(uuid4()),
					payload=bad_body,
				)
				with self.assertRaises(trial.file_type_error):
					trial.support_api.upload_attachment_chunk(**bad_body)
			self.assertEqual(trial.helpdesk.files, {})

	def test_private_chunked_attachment_assembles_and_attaches_to_reply(self):
		with open_cc_p234_trial(
			site_name="cc-p234-attach.test",
			company_id="org-cc-p234-attach",
			member_email="zeynep@cc-p234-attach.example.test",
		) as trial:
			trial.helpdesk.seed_ticket(
				name="HD-2050",
				company="org-cc-p234-attach",
				site="cc-p234-attach.test",
				subject="PDF faturasi",
				description="Iki parcali PDF gonderiyorum.",
			)
			pdf_bytes = _minimal_valid_pdf()
			part_zero = pdf_bytes[:20]
			part_one = pdf_bytes[20:]

			first_chunk_body = {
				"ticket": "HD-2050",
				"file_key": "fatura-eki",
				"file_name": "ornek-fatura.pdf",
				"chunk_index": 0,
				"chunk_count": 2,
				"total_size": len(pdf_bytes),
				"content": base64.b64encode(part_zero).decode("ascii"),
			}
			trial.switch_request(
				user="zeynep@cc-p234-attach.example.test",
				idempotency_key=str(uuid4()),
				payload=first_chunk_body,
			)
			first_step = trial.support_api.upload_attachment_chunk(**first_chunk_body)
			self.assertFalse(first_step["complete"])
			self.assertEqual(first_step["received_chunks"], [0])
			self.assertEqual(first_step["missing_chunks"], [1])

			# Re-sending the same chunk (file_key, chunk_index, sha256) keeps a single stored part.
			trial.switch_request(
				user="zeynep@cc-p234-attach.example.test",
				idempotency_key=str(uuid4()),
				payload=first_chunk_body,
			)
			duplicate_step = trial.support_api.upload_attachment_chunk(**first_chunk_body)
			self.assertEqual(duplicate_step["received_chunks"], [0])
			self.assertEqual(duplicate_step["missing_chunks"], [1])

			second_chunk_body = {
				"ticket": "HD-2050",
				"file_key": "fatura-eki",
				"chunk_index": 1,
				"content": base64.b64encode(part_one).decode("ascii"),
			}
			trial.switch_request(
				user="zeynep@cc-p234-attach.example.test",
				idempotency_key=str(uuid4()),
				payload=second_chunk_body,
			)
			completed = trial.support_api.upload_attachment_chunk(**second_chunk_body)
			self.assertTrue(completed["complete"])
			self.assertTrue(completed["is_private"])
			self.assertEqual(completed["attached_to_doctype"], "HD Ticket")
			self.assertEqual(completed["attached_to_name"], "HD-2050")
			self.assertTrue(str(completed["file_url"]).startswith("/private/"))
			self.assertEqual(completed["content_hash"], hashlib.sha256(pdf_bytes).hexdigest())
			self.assertEqual(len(trial.helpdesk.files), 1)
			saved_file = trial.helpdesk.files[str(completed["file_id"])]
			self.assertTrue(saved_file.is_private)
			self.assertEqual(saved_file.content, pdf_bytes)

			reply_body = {
				"ticket": "HD-2050",
				"message": "PDF dosyasi eklendi.",
				"attachments": [str(completed["file_id"])],
			}
			trial.switch_request(
				user="zeynep@cc-p234-attach.example.test",
				idempotency_key=str(uuid4()),
				payload=reply_body,
			)
			reply_summary = trial.support_api.add_reply(**reply_body)
			self.assertEqual(reply_summary["attachments"], [str(completed["file_id"])])

	def test_cc_p234_c_stale_version_edit_returns_http_409_conflict(self):
		with open_cc_p234_trial(
			site_name="cc-p234-c.test",
			company_id="org-cc-p234-c",
			member_email="kaan@cc-p234-c.example.test",
		) as trial:
			seeded = trial.helpdesk.seed_ticket(
				name="HD-3001",
				company="org-cc-p234-c",
				site="cc-p234-c.test",
				subject="Ilk baslik",
				description="Ilk aciklama",
				modified="2026-12-26 10:00:01.000000",
			)
			initial_version = seeded.modified

			# First edit with the current version succeeds and advances the ticket version.
			first_edit = {
				"ticket": "HD-3001",
				"version": initial_version,
				"subject": "Guncel baslik",
				"description": "Guncel aciklama",
			}
			trial.switch_request(user="kaan@cc-p234-c.example.test", payload=first_edit)
			updated = trial.support_api.update_ticket(**first_edit)
			self.assertEqual(updated["name"], "HD-3001")
			self.assertNotEqual(updated["version"], initial_version)
			self.assertEqual(seeded.subject, "Guncel baslik")

			# Second tab arrives with the stale initial_version and receives HTTP 409 VersionConflictError.
			stale_edit = {
				"ticket": "HD-3001",
				"version": initial_version,
				"subject": "Eski sekmeden gelen baslik",
			}
			trial.switch_request(user="kaan@cc-p234-c.example.test", payload=stale_edit)
			with self.assertRaises(trial.version_check.VersionConflictError) as stale_err:
				trial.support_api.update_ticket(**stale_edit)
			self.assertEqual(stale_err.exception.http_status_code, 409)
			self.assertEqual(
				trial.response_container.get("conflict"),
				{
					"code": "VersionConflictError",
					"doctype": "HD Ticket",
					"name": "HD-3001",
					"current_version": updated["version"],
				},
			)
			self.assertEqual(seeded.subject, "Guncel baslik")
			self.assertEqual(seeded.description, "Guncel aciklama")

	def test_missing_idempotency_key_and_cross_ticket_isolation(self):
		with open_cc_p234_trial(
			site_name="cc-p234-edges.test",
			company_id="org-cc-p234-edges",
			member_email="cem@cc-p234-edges.example.test",
		) as trial:
			trial.helpdesk.seed_ticket(
				name="HD-5001",
				company="org-cc-p234-edges",
				site="cc-p234-edges.test",
				subject="Birinci kayit",
				description="Aciklama bir",
			)
			trial.helpdesk.seed_ticket(
				name="HD-5002",
				company="org-cc-p234-edges",
				site="cc-p234-edges.test",
				subject="Ikinci kayit",
				description="Aciklama iki",
			)

			# Missing Idempotency-Key returns 400 IdempotencyKeyMissingError on both write endpoints.
			reply_body = {"ticket": "HD-5001", "message": "Anahtarsiz yanit"}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=None,
				payload=reply_body,
			)
			with self.assertRaises(trial.idempotency_core.IdempotencyKeyMissingError) as key_err:
				trial.support_api.add_reply(**reply_body)
			self.assertEqual(key_err.exception.http_status_code, 400)

			chunk_body = {
				"ticket": "HD-5001",
				"file_name": "not.txt",
				"content": base64.b64encode(b"metin").decode("ascii"),
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=None,
				payload=chunk_body,
			)
			with self.assertRaises(trial.idempotency_core.IdempotencyKeyMissingError):
				trial.support_api.upload_attachment_chunk(**chunk_body)

			# Cross-ticket upload_id reuse is refused with PermissionError.
			part_zero = {
				"ticket": "HD-5001",
				"file_name": "cift-parca.txt",
				"chunk_index": 0,
				"chunk_count": 2,
				"total_size": 10,
				"content": base64.b64encode(b"12345").decode("ascii"),
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=str(uuid4()),
				payload=part_zero,
			)
			opened = trial.support_api.upload_attachment_chunk(**part_zero)
			cross_ticket_chunk = {
				"ticket": "HD-5002",
				"upload_id": str(opened["upload_id"]),
				"chunk_index": 1,
				"content": base64.b64encode(b"67890").decode("ascii"),
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=str(uuid4()),
				payload=cross_ticket_chunk,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.upload_attachment_chunk(**cross_ticket_chunk)

			# Linux ELF binary disguised as PNG is rejected and cleans up its chunk folder.
			elf_binary = b"\x7fELF\x02\x01\x01\x00" + bytes(24)
			elf_body = {
				"ticket": "HD-5001",
				"file_name": "ekran.png",
				"content": base64.b64encode(elf_binary).decode("ascii"),
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=str(uuid4()),
				payload=elf_body,
			)
			with self.assertRaises(trial.file_type_error):
				trial.support_api.upload_attachment_chunk(**elf_body)
			upload_root = trial.root_dir / "cc-p234-edges.test" / "private" / "resumable_uploads"
			leftover_dirs = [
				entry.name
				for entry in upload_root.iterdir()
				if entry.is_dir() and not entry.name.startswith(".")
			]
			self.assertEqual(leftover_dirs, [str(opened["upload_id"])])

			# Attaching a file belonging to HD-5001 onto a reply for HD-5002 is refused.
			valid_attach = {
				"ticket": "HD-5001",
				"file_name": "kayit1.txt",
				"content": base64.b64encode(b"ornek icerik").decode("ascii"),
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=str(uuid4()),
				payload=valid_attach,
			)
			saved_attach = trial.support_api.upload_attachment_chunk(**valid_attach)
			cross_reply = {
				"ticket": "HD-5002",
				"message": "Baska kaydin dosyasini eklemeyi deniyorum.",
				"attachments": [str(saved_attach["file_id"])],
			}
			trial.switch_request(
				user="cem@cc-p234-edges.example.test",
				idempotency_key=str(uuid4()),
				payload=cross_reply,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.add_reply(**cross_reply)

			# Invalid status or empty changes on update_ticket are rejected with ValidationError.
			trial.switch_request(user="cem@cc-p234-edges.example.test")
			with self.assertRaises(trial.frappe_runtime.ValidationError):
				trial.support_api.update_ticket(
					ticket="HD-5001",
					version="2026-12-26 10:00:00.000000",
					status="InternalEscalated",
				)
			with self.assertRaises(trial.frappe_runtime.ValidationError):
				trial.support_api.update_ticket(
					ticket="HD-5001",
					version="2026-12-26 10:00:00.000000",
				)


@unittest.skipUnless(REAL_FRAPPE, "Requires a running Frappe site such as cc-p234.test")
class TestCCP234RealFrappeSiteHTTP(unittest.TestCase):
	"""End-to-end WSGI HTTP verification on a real Frappe site with Website User permissions."""

	def setUp(self):
		import json as json_lib

		from frappe.sessions import Session
		from frappe.tests.test_api import make_request
		from frappe.utils import get_test_client

		self._json = json_lib
		self._make_request = make_request
		self._get_test_client = get_test_client
		self._Session = Session
		self.frappe = importlib.import_module("frappe")
		self.site = str(self.frappe.local.site)
		self.company_id = "org-cc-p234-http"
		self.member_email = "ayse.musteri@cc-p234.example.test"
		self.foreign_email = "yabanci.musteri@cc-p234.example.test"
		self.role_name = "PLT Support Trial Customer"

		from frappe.installer import update_site_config

		self._update_site_config = update_site_config
		self.frappe.set_user("Administrator")
		self._previous_company = self.frappe.get_site_config().get("keycloak_organization_id")
		self._update_site_config("keycloak_organization_id", self.company_id)
		self.frappe.conf["keycloak_organization_id"] = self.company_id

		self._ensure_trial_role_and_doctype()
		self._ensure_website_member(self.member_email, self.company_id)
		self._ensure_website_member(self.foreign_email, "org-cc-p234-foreign")

		self.ticket_doc = self.frappe.get_doc(
			{
				"doctype": "HD Ticket",
				"subject": "Deneme destek kaydi",
				"description": "Ilk aciklama metni",
				"status": "Open",
				"custom_platform_company": self.company_id,
				"custom_platform_site": self.site,
			}
		).insert()
		self.foreign_ticket_doc = self.frappe.get_doc(
			{
				"doctype": "HD Ticket",
				"subject": "Baska sirket kaydi",
				"description": "Gizli aciklama",
				"status": "Open",
				"custom_platform_company": "org-cc-p234-foreign",
				"custom_platform_site": self.site,
			}
		).insert()
		# Committed on purpose: WSGI request threads read committed database rows.
		self.frappe.db.commit()  # nosemgrep: frappe-request-commit

	def tearDown(self):
		self.frappe.set_user("Administrator")
		if self._previous_company is None:
			site_cfg_path = Path(self.frappe.get_site_path("site_config.json"))
			if site_cfg_path.is_file():
				parsed_cfg = self._json.loads(site_cfg_path.read_text(encoding="utf-8"))
				parsed_cfg.pop("keycloak_organization_id", None)
				site_cfg_path.write_text(
					self._json.dumps(parsed_cfg, indent=2) + "\n",
					encoding="utf-8",
				)
			self.frappe.conf.pop("keycloak_organization_id", None)
		else:
			self._update_site_config("keycloak_organization_id", self._previous_company)
			self.frappe.conf["keycloak_organization_id"] = self._previous_company

		for attached_file in self.frappe.get_all(
			"File",
			filters={"attached_to_doctype": "HD Ticket"},
			pluck="name",
		):
			self.frappe.delete_doc("File", attached_file, force=True)
		for comment_name in self.frappe.get_all(
			"Comment",
			filters={"reference_doctype": "HD Ticket"},
			pluck="name",
		):
			self.frappe.delete_doc("Comment", comment_name, force=True)
		for ticket_name in self.frappe.get_all("HD Ticket", pluck="name"):
			self.frappe.delete_doc("HD Ticket", ticket_name, force=True)
		self.frappe.db.delete(
			"PLT Idempotency Key",
			{"account": ("in", [self.member_email, self.foreign_email])},
		)
		for membership_row in self.frappe.get_all(
			"PLT Organization Membership",
			filters={"user": ("in", [self.member_email, self.foreign_email])},
			pluck="name",
		):
			self.frappe.delete_doc("PLT Organization Membership", membership_row, force=True)
		if self._created_hd_ticket_doctype and self.frappe.db.exists("DocType", "HD Ticket"):
			self.frappe.delete_doc("DocType", "HD Ticket", force=True)
		# Committed on purpose: clean up rows committed for WSGI requests.
		self.frappe.db.commit()  # nosemgrep: frappe-request-commit

	def _ensure_trial_role_and_doctype(self) -> None:
		if not self.frappe.db.exists("Role", self.role_name):
			self.frappe.get_doc(
				{
					"doctype": "Role",
					"role_name": self.role_name,
					"desk_access": 0,
				}
			).insert()
		self._created_hd_ticket_doctype = False
		if not self.frappe.db.exists("DocType", "HD Ticket"):
			self.frappe.get_doc(
				{
					"doctype": "DocType",
					"name": "HD Ticket",
					"module": "Custom",
					"custom": 1,
					"autoname": "hash",
					"fields": [
						{"fieldname": "subject", "label": "Subject", "fieldtype": "Data", "reqd": 1},
						{"fieldname": "description", "label": "Description", "fieldtype": "Small Text"},
						{
							"fieldname": "status",
							"label": "Status",
							"fieldtype": "Select",
							"options": "Open\nClosed",
							"default": "Open",
						},
						{
							"fieldname": "custom_platform_company",
							"label": "Platform Company",
							"fieldtype": "Data",
						},
						{
							"fieldname": "custom_platform_site",
							"label": "Platform Site",
							"fieldtype": "Data",
						},
					],
					"permissions": [
						{
							"role": self.role_name,
							"read": 1,
							"write": 1,
							"create": 1,
						},
						{
							"role": "System Manager",
							"read": 1,
							"write": 1,
							"create": 1,
							"delete": 1,
						},
					],
				}
			).insert()
			self._created_hd_ticket_doctype = True

	def _ensure_website_member(self, email: str, organization: str) -> None:
		if not self.frappe.db.exists("User", email):
			user_doc = self.frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Deneme",
					"user_type": "Website User",
					"send_welcome_email": 0,
					"roles": [{"role": self.role_name}],
				}
			)
			user_doc.insert()
		else:
			user_doc = self.frappe.get_doc("User", email)
			user_doc.user_type = "Website User"
			user_doc.set("roles", [{"role": self.role_name}])
			user_doc.save()

		if not self.frappe.db.exists(
			"PLT Organization Membership",
			{"user": email, "organization": organization, "status": "active"},
		):
			self.frappe.get_doc(
				{
					"doctype": "PLT Organization Membership",
					"user": email,
					"organization": organization,
					"status": "active",
				}
			).insert()

	def _open_member_client(self, email: str):
		from platform_core.identity import session_policy

		self.frappe.set_user("Administrator")
		with _preserve_local_attributes(
			self.frappe.local,
			form_dict=self.frappe._dict(),
			request=SimpleNamespace(
				host=self.site,
				cookies={},
				headers={},
				remote_addr="127.0.0.1",
			),
			request_ip="127.0.0.1",
		):
			session_obj = self._Session(
				user=email,
				full_name="Deneme Musteri",
				user_type="Website User",
			)
			session_obj.start()
			csrf_token = self.frappe.generate_hash()
			session_obj.data.data["csrf_token"] = csrf_token
			self.frappe.local.session_obj = session_obj
			self.frappe.local.session = session_obj.data
			session_policy.on_session_creation()
		# Committed on purpose: WSGI request threads read the session from MariaDB/Redis.
		self.frappe.db.commit()  # nosemgrep: frappe-request-commit
		client = self._get_test_client(use_cookies=True)
		client.set_cookie("sid", session_obj.sid, domain=self.site)
		return client, str(csrf_token)

	def _post_support(
		self,
		client,
		csrf_token: str,
		operation_name: str,
		body: dict[str, object],
		*,
		idempotency_key: str | None = None,
	):
		headers = {
			"Accept": "application/json",
			"Content-Type": "application/json",
			"X-Frappe-CSRF-Token": csrf_token,
		}
		if idempotency_key is not None:
			headers["Idempotency-Key"] = idempotency_key
		request_kwargs = {
			"path": f"/api/method/platform_core.api.support.{operation_name}",
			"method": "POST",
			"headers": headers,
			"base_url": f"http://{self.site}",
			"data": self._json.dumps(body),
		}
		with patch.dict(self.frappe.conf, {"keycloak_organization_id": self.company_id}):
			try:
				return self._make_request(client.open, args=(), kwargs=request_kwargs, site=self.site)
			finally:
				self.frappe.db.rollback()

	def test_http_reply_private_chunk_upload_guard_and_409_version_conflict(self):
		client, csrf_token = self._open_member_client(self.member_email)

		# CC-P234-B over HTTP: executable attachment is rejected with 417 FileTypeNotAllowed.
		pe_bytes = _windows_pe_executable()
		rejected_resp = self._post_support(
			client,
			csrf_token,
			"upload_attachment_chunk",
			{
				"ticket": self.ticket_doc.name,
				"file_name": "zararli.pdf",
				"content": base64.b64encode(pe_bytes).decode("ascii"),
			},
			idempotency_key=str(uuid4()),
		)
		self.assertEqual(rejected_resp.status_code, 417)
		self.assertEqual(rejected_resp.json.get("exc_type"), "FileTypeNotAllowed")
		self.assertEqual(
			self.frappe.db.count("File", {"attached_to_name": self.ticket_doc.name}),
			0,
		)

		pdf_bytes = _minimal_valid_pdf()
		first_part = self._post_support(
			client,
			csrf_token,
			"upload_attachment_chunk",
			{
				"ticket": self.ticket_doc.name,
				"file_key": "http-pdf-ek",
				"file_name": "fatura.pdf",
				"chunk_index": 0,
				"chunk_count": 2,
				"total_size": len(pdf_bytes),
				"content": base64.b64encode(pdf_bytes[:18]).decode("ascii"),
			},
			idempotency_key=str(uuid4()),
		)
		self.assertEqual(first_part.status_code, 200)
		self.assertFalse(first_part.json["message"]["complete"])

		second_part = self._post_support(
			client,
			csrf_token,
			"upload_attachment_chunk",
			{
				"ticket": self.ticket_doc.name,
				"file_key": "http-pdf-ek",
				"chunk_index": 1,
				"content": base64.b64encode(pdf_bytes[18:]).decode("ascii"),
			},
			idempotency_key=str(uuid4()),
		)
		self.assertEqual(second_part.status_code, 200)
		uploaded_msg = second_part.json["message"]
		self.assertTrue(uploaded_msg["complete"])
		self.assertTrue(uploaded_msg["is_private"])
		self.assertTrue(str(uploaded_msg["file_url"]).startswith("/private/"))
		file_id = str(uploaded_msg["file_id"])

		# CC-P234-A over HTTP: Website User adds reply with private attachment; replay creates no duplicate.
		reply_key = str(uuid4())
		reply_payload = {
			"ticket": self.ticket_doc.name,
			"message": "Fatura PDF dosyasini ekledim.",
			"attachments": [file_id],
		}
		reply_resp = self._post_support(
			client,
			csrf_token,
			"add_reply",
			reply_payload,
			idempotency_key=reply_key,
		)
		self.assertEqual(reply_resp.status_code, 200)
		self.assertEqual(reply_resp.json["message"]["attachments"], [file_id])

		replay_resp = self._post_support(
			client,
			csrf_token,
			"add_reply",
			reply_payload,
			idempotency_key=reply_key,
		)
		self.assertEqual(replay_resp.status_code, 200)
		self.assertEqual(replay_resp.headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(
			self.frappe.db.count(
				"Comment",
				{
					"reference_doctype": "HD Ticket",
					"reference_name": self.ticket_doc.name,
					"comment_type": "Comment",
				},
			),
			1,
		)

		# CC-P234-C over HTTP: current version updates ticket; stale version returns HTTP 409.
		current_modified = str(self.frappe.db.get_value("HD Ticket", self.ticket_doc.name, "modified"))
		update_resp = self._post_support(
			client,
			csrf_token,
			"update_ticket",
			{
				"ticket": self.ticket_doc.name,
				"version": current_modified,
				"subject": "Guncellenen destek basligi",
			},
		)
		self.assertEqual(update_resp.status_code, 200)
		advanced_version = str(update_resp.json["message"]["version"])
		self.assertNotEqual(advanced_version, current_modified)

		stale_resp = self._post_support(
			client,
			csrf_token,
			"update_ticket",
			{
				"ticket": self.ticket_doc.name,
				"version": current_modified,
				"subject": "Eski surumle yazma denemesi",
			},
		)
		self.assertEqual(stale_resp.status_code, 409)
		self.assertEqual(stale_resp.json.get("exc_type"), "VersionConflictError")
		self.assertEqual(
			stale_resp.json.get("conflict"),
			{
				"code": "VersionConflictError",
				"doctype": "HD Ticket",
				"name": self.ticket_doc.name,
				"current_version": advanced_version,
			},
		)

		# Foreign company ticket is denied with HTTP 403 and never leaks conflict metadata.
		foreign_resp = self._post_support(
			client,
			csrf_token,
			"update_ticket",
			{
				"ticket": self.foreign_ticket_doc.name,
				"version": "stale",
				"subject": "Baska sirketin kaydi",
			},
		)
		self.assertEqual(foreign_resp.status_code, 403)
		self.assertNotIn("conflict", foreign_resp.json or {})


if __name__ == "__main__":
	unittest.main()
