# SPDX-License-Identifier: MIT
"""Shared CC-P234 support harness: Frappe stand-ins, FakeHelpdesk and the isolated trial site.

`open_cc_p234_trial` opens an isolated "cc-p234" trial directory and site context using fictional
sample records. It wires the real `platform_core.api.support` endpoints to the in-memory
FakeHelpdesk collaborator. `test_cc_p234` re-exports these names for existing callers.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import struct
import sys
import tempfile
import types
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
