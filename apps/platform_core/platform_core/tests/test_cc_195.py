# SPDX-License-Identifier: MIT
"""CC-195: resume an interrupted large file upload by requesting only missing chunks.

Expected behaviour from task CC-195 and `contracts/platform_core-access.openapi.yaml`:

- Each test opens its own isolated "cc-195" trial directory and site state. The interrupted
  three-part upload example and the foreign-company chunk example share no directory, no site,
  no user, no record and no upload identifier.
- Chunks are bound on the server to `upload_id`, the active company site, the authenticated
  owner and the target record.
- `get_file_upload_status` reports received and missing chunk indices so `ResumableUploadTransfer`
  requests and sends only missing chunks on resume.
- CC-195-A: in a three-part upload that hits an interruption, resuming re-sends only the missing
  chunk and assembles the three chunks in exact order into one File record.
- CC-195-B: a chunk belonging to another company is refused on the server and never added to the
  upload or the final assembled file.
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
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInPermissionError(Exception):
	http_status_code = 403


class _StandInFileTypeNotAllowed(_StandInValidationError):
	http_status_code = 417


def _stand_in_module(name: str, **attributes: object) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _windows_executable_bytes() -> bytes:
	"""Smallest Windows PE header used to verify that disguised programs are rejected on assembly."""
	header = bytearray(b"MZ" + bytes(0x3E))
	header[0x3C:0x40] = struct.pack("<I", 0x40)
	return bytes(header) + b"PE\0\0" + bytes(24)


def _stand_in_frappe_modules() -> dict[str, types.ModuleType]:
	"""Provide only the framework boundary when running outside a Frappe bench."""

	def whitelist(*_args: object, **_kwargs: object):
		def decorate(function):
			return function

		return decorate

	class StandInCriterion:
		@staticmethod
		def all(conditions):
			return tuple(conditions)

	class StandInDict(dict):
		def __getattr__(self, key: str):
			return self.get(key)

		def __setattr__(self, key: str, assigned: object) -> None:
			self[key] = assigned

	frappe_mod = _stand_in_module(
		"frappe",
		whitelist=whitelist,
		_=lambda text, context=None: text,
		_dict=StandInDict,
		ValidationError=_StandInValidationError,
		PermissionError=_StandInPermissionError,
		DoesNotExistError=LookupError,
		local=SimpleNamespace(),
		session=SimpleNamespace(user="Guest", sid="Guest", data={}),
		flags=SimpleNamespace(mute_messages=False),
		form_dict={},
		request=None,
		response={},
	)
	frappe_mod.__path__ = []
	api_package = _stand_in_module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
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
			FileTypeNotAllowed=_StandInFileTypeNotAllowed,
		),
		# CC-189 download addresses share the module. Their helpers are not used here.
		"frappe.utils": _stand_in_module("frappe.utils"),
		"frappe.utils.password": _stand_in_module("frappe.utils.password", get_encryption_key=None),
		"frappe.utils.response": _stand_in_module(
			"frappe.utils.response", make_access_log=None, send_private_file=None
		),
		"pypika": _stand_in_module("pypika"),
		"pypika.terms": _stand_in_module("pypika.terms", Criterion=StandInCriterion),
		"platform_core.api": api_package,
		"platform_core.access.engine": _stand_in_module("platform_core.access.engine"),
		"platform_core.access.rules": _stand_in_module(
			"platform_core.access.rules", active_rules=dict
		),
	}


def _load_product_modules():
	target_names = (
		"platform_core.site_guard",
		"platform_core.upload_guard",
		"platform_core.access.files",
		"platform_core.api.file_upload",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in target_names)
	with patch.dict(sys.modules, _stand_in_frappe_modules()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in target_names)


site_guard, upload_guard, access_files, file_upload_api, company_rate_limit = _load_product_modules()


class _MemoryCounter:
	"""CC-P199 counts upload requests per company. The trial keeps the counter in memory."""

	def __init__(self) -> None:
		self.counts: dict[str, int] = {}

	def increment(self, key: str, ttl_seconds: int) -> int:
		self.counts[key] = self.counts.get(key, 0) + 1
		return self.counts[key]


@dataclass
class _SavedFileRow:
	name: str
	owner: str
	file_name: str
	file_url: str
	content: bytes
	is_private: int
	attached_to_doctype: str | None
	attached_to_name: str | None


class _CompanySiteState:
	"""Isolated company site with its own disk path, users, roles, target records and File table."""

	def __init__(self, site_name: str, root_dir: Path, max_bytes: int = 25 * 1024 * 1024) -> None:
		self.site_name = site_name
		self.site_dir = root_dir / site_name
		(self.site_dir / "private" / "files").mkdir(parents=True, exist_ok=True)
		(self.site_dir / "public" / "files").mkdir(parents=True, exist_ok=True)
		self.max_bytes = max_bytes
		self.roles_by_user: dict[str, set[str]] = {}
		self.records: dict[tuple[str, str], set[str]] = {}
		self.doctypes: set[str] = {"User", "File", "ToDo"}
		self.saved_files: list[_SavedFileRow] = []

	def add_member(self, email: str, *roles: str) -> None:
		self.roles_by_user[email] = set(roles) | {"Desk User"}

	def add_record(self, doctype: str, record_name: str, *writers: str) -> None:
		self.doctypes.add(doctype)
		self.records[(doctype, record_name)] = set(writers)

	def revoke_record_access(self, doctype: str, record_name: str, email: str) -> None:
		self.records.get((doctype, record_name), set()).discard(email)

	def has_permission(self, doctype: str, ptype: str = "read", doc: object = None, user: str | None = None) -> bool:
		resolved_user = user or ""
		if not resolved_user or resolved_user == "Guest" or resolved_user not in self.roles_by_user:
			return False
		if resolved_user == "Administrator":
			return True
		if doctype == "User":
			target_user = doc if isinstance(doc, str) else getattr(doc, "name", None)
			return ptype == "read" and target_user == resolved_user
		if doctype == "File":
			return ptype in ("read", "write", "create") and "Desk User" in self.roles_by_user[resolved_user]
		record_name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		if record_name is None:
			return doctype in self.doctypes
		allowed_users = self.records.get((doctype, str(record_name)))
		if allowed_users is None:
			return False
		return ptype in ("read", "write") and resolved_user in allowed_users


class _InsertedFileDocument:
	"""Stand-in File document that enforces UploadContentGuard and writes to the company's site."""

	def __init__(self, company_state: _CompanySiteState, active_user: str, fields: dict[str, object]) -> None:
		self._company_state = company_state
		self._active_user = active_user
		self.doctype = "File"
		self.name = f"FILE-{len(company_state.saved_files) + 1:04d}"
		self.file_name = str(fields["file_name"])
		raw_content = fields["content"]
		self.content = raw_content.encode("utf-8") if isinstance(raw_content, str) else bytes(raw_content)
		self.is_private = int(bool(fields.get("is_private", 1)))
		self.attached_to_doctype = fields.get("attached_to_doctype")
		self.attached_to_name = fields.get("attached_to_name")
		prefix = "/private/files/" if self.is_private else "/files/"
		self.file_url = f"{prefix}{self.file_name}"
		self.file_size = len(self.content)
		self.content_hash = hashlib.sha256(self.content).hexdigest()

	def insert(self):
		problem = upload_guard.content_problem(self.file_name, self.content)
		if problem is not None:
			raise _StandInFileTypeNotAllowed(f"Disallowed file content: {problem}")
		target_folder = "private" if self.is_private else "public"
		disk_path = self._company_state.site_dir / target_folder / "files" / self.file_name
		disk_path.write_bytes(self.content)
		self._company_state.saved_files.append(
			_SavedFileRow(
				name=self.name,
				owner=self._active_user,
				file_name=self.file_name,
				file_url=self.file_url,
				content=self.content,
				is_private=self.is_private,
				attached_to_doctype=self.attached_to_doctype,
				attached_to_name=self.attached_to_name,
			)
		)
		return self


class _CC195TrialSandbox:
	"""Isolated cc-195 trial area holding independent company sites and HTTP request simulation."""

	def __init__(self, test_case: unittest.TestCase) -> None:
		self._temp_dir = tempfile.TemporaryDirectory(prefix="cc-195-")
		test_case.addCleanup(self._temp_dir.cleanup)
		self.root_path = Path(self._temp_dir.name)
		self.sites: dict[str, _CompanySiteState] = {}
		self.permission_error = getattr(access_files.frappe, "PermissionError", _StandInPermissionError)
		self.validation_error = getattr(access_files.frappe, "ValidationError", _StandInValidationError)

	def create_company_site(self, site_name: str, *, max_bytes: int = 25 * 1024 * 1024) -> _CompanySiteState:
		company_state = _CompanySiteState(site_name, self.root_path, max_bytes=max_bytes)
		self.sites[site_name] = company_state
		return company_state

	@contextmanager
	def request_as(
		self,
		site_name: str,
		user: str,
		*,
		method: str = "POST",
		path: str = "/api/method/platform_core.api.file_upload.upload_file_chunk",
		host_header: str | None = None,
		site_header: str | None = None,
		session_site: str | None = None,
		uploaded_file_bytes: bytes | None = None,
		uploaded_file_name: str = "chunk.part",
	):
		company_state = self.sites[site_name]
		resolved_host = host_header or site_name
		headers = {"Host": resolved_host}
		if site_header is not None:
			headers["X-Frappe-Site-Name"] = site_header
		sid = "Guest" if user == "Guest" else f"sid-{hashlib.sha256(f'{site_name}:{user}'.encode()).hexdigest()[:16]}"
		bound_session_site = session_site or site_name
		files_map = {}
		if uploaded_file_bytes is not None:
			files_map["file"] = SimpleNamespace(
				filename=uploaded_file_name,
				stream=SimpleNamespace(read=lambda: uploaded_file_bytes),
			)
		fake_request = SimpleNamespace(
			method=method,
			path=path,
			host=resolved_host,
			headers=headers,
			args={},
			cookies={"sid": sid} if sid != "Guest" else {},
			files=files_map,
		)
		fake_session = SimpleNamespace(
			user=user,
			sid=sid,
			data={"site": bound_session_site} if sid != "Guest" else {},
			get=lambda key, default=None: {
				"user": user,
				"sid": sid,
				"data": {"site": bound_session_site} if sid != "Guest" else {},
			}.get(key, default),
		)
		fake_local = SimpleNamespace(
			site=site_name,
			request_site=site_name,
			initialised=True,
			request=fake_request,
			session=fake_session,
			response={},
			response_headers={},
			form_dict={},
		)

		def throw(message: str, exc: type[Exception] | None = None):
			error_type = exc or self.validation_error
			raise error_type(message)

		def exists(doctype: str, name: object = None) -> bool:
			if doctype == "DocType":
				return str(name) in company_state.doctypes
			return (doctype, str(name)) in company_state.records

		def get_site_path(*parts: str) -> str:
			return str(company_state.site_dir.joinpath(*parts))

		def get_roles(target_user: str | None = None) -> list[str]:
			chosen = target_user or fake_session.user
			return sorted(company_state.roles_by_user.get(chosen, set()))

		def get_doc(fields: object, *_extra: object, **_kwargs: object):
			if isinstance(fields, dict) and fields.get("doctype") == "File":
				if not company_state.has_permission("File", "create", user=fake_session.user):
					throw("No permission to upload files.", self.permission_error)
				return _InsertedFileDocument(company_state, fake_session.user, fields)
			raise LookupError("Unexpected document lookup")

		fake_db = SimpleNamespace(exists=exists)
		with ExitStack() as stack:
			if not REAL_FRAPPE:
				stack.enter_context(
					patch.dict(
						sys.modules,
						{
							"frappe": access_files.frappe,
							"frappe.core.doctype.file.exceptions": _stand_in_module(
								"frappe.core.doctype.file.exceptions",
								FileTypeNotAllowed=_StandInFileTypeNotAllowed,
							),
						},
					)
				)
			for module_target in (site_guard, upload_guard, access_files, file_upload_api):
				if hasattr(module_target, "frappe"):
					frappe_ref = getattr(module_target, "frappe")
					stack.enter_context(patch.object(frappe_ref, "local", fake_local, create=True))
					stack.enter_context(patch.object(frappe_ref, "session", fake_session, create=True))
					stack.enter_context(patch.object(frappe_ref, "request", fake_request, create=True))
					stack.enter_context(patch.object(frappe_ref, "response", fake_local.response, create=True))
					stack.enter_context(patch.object(frappe_ref, "form_dict", fake_local.form_dict, create=True))
					stack.enter_context(
						patch.object(frappe_ref, "flags", SimpleNamespace(mute_messages=False), create=True)
					)
					stack.enter_context(patch.object(frappe_ref, "db", fake_db, create=True))
					stack.enter_context(patch.object(frappe_ref, "throw", side_effect=throw, create=True))
					stack.enter_context(
						patch.object(frappe_ref, "has_permission", side_effect=company_state.has_permission, create=True)
					)
					stack.enter_context(
						patch.object(frappe_ref, "get_site_path", side_effect=get_site_path, create=True)
					)
					stack.enter_context(patch.object(frappe_ref, "get_roles", side_effect=get_roles, create=True))
					stack.enter_context(patch.object(frappe_ref, "get_doc", side_effect=get_doc, create=True))
					stack.enter_context(
						patch.object(frappe_ref, "clear_last_message", side_effect=lambda: None, create=True)
					)
					stack.enter_context(
						patch.object(frappe_ref, "_", side_effect=lambda text, context=None: text, create=True)
					)
			stack.enter_context(
				patch.object(access_files, "get_max_file_size", return_value=company_state.max_bytes)
			)
			limiter = company_rate_limit.CompanyRateLimiter(_MemoryCounter())
			stack.enter_context(patch.object(company_rate_limit, "default_limiter", lambda: limiter))
			stack.enter_context(patch.object(company_rate_limit.frappe, "conf", {}, create=True))
			yield fake_local


class _EndpointTransport:
	"""Calls the product HTTP entry points and optionally drops one chunk attempt to test resumption."""

	def __init__(self, sandbox: _CC195TrialSandbox, site_name: str, user: str) -> None:
		self._sandbox = sandbox
		self._site_name = site_name
		self._user = user
		self.sent_chunk_indices: list[int] = []
		self.status_queries: int = 0
		self.drop_once_indices: set[int] = set()

	def start_upload(
		self,
		*,
		file_name: str,
		chunk_count: int,
		total_size: int,
		is_private: bool = True,
		attached_to_doctype: str | None = None,
		attached_to_name: str | None = None,
	) -> dict[str, object]:
		with self._sandbox.request_as(
			self._site_name,
			self._user,
			method="POST",
			path="/api/method/platform_core.api.file_upload.start_file_upload",
		):
			return file_upload_api.start_file_upload(
				file_name=file_name,
				chunk_count=chunk_count,
				total_size=total_size,
				is_private=1 if is_private else 0,
				attached_to_doctype=attached_to_doctype,
				attached_to_name=attached_to_name,
			)

	def upload_chunk(self, *, upload_id: str, chunk_index: int, content: bytes) -> dict[str, object]:
		self.sent_chunk_indices.append(chunk_index)
		if chunk_index in self.drop_once_indices:
			self.drop_once_indices.discard(chunk_index)
			raise ConnectionError(f"Simulated network drop while sending chunk {chunk_index}.")
		with self._sandbox.request_as(
			self._site_name,
			self._user,
			method="POST",
			path="/api/method/platform_core.api.file_upload.upload_file_chunk",
			uploaded_file_bytes=content,
			uploaded_file_name=f"chunk-{chunk_index}.part",
		):
			return file_upload_api.upload_file_chunk(upload_id=upload_id, chunk_index=chunk_index)

	def upload_status(self, *, upload_id: str) -> dict[str, object]:
		self.status_queries += 1
		with self._sandbox.request_as(
			self._site_name,
			self._user,
			method="GET",
			path="/api/method/platform_core.api.file_upload.get_file_upload_status",
		):
			return file_upload_api.get_file_upload_status(upload_id=upload_id)

	def complete_upload(self, *, upload_id: str) -> dict[str, object]:
		with self._sandbox.request_as(
			self._site_name,
			self._user,
			method="POST",
			path="/api/method/platform_core.api.file_upload.complete_file_upload",
		):
			return file_upload_api.complete_file_upload(upload_id=upload_id)


class TestCC195ResumableFileUpload(unittest.TestCase):
	def test_cc_195_a_interrupted_three_part_upload_resends_only_missing_chunk(self):
		"""CC-195-A: an interrupted 3-part upload asks for and re-sends only the missing chunk."""
		sandbox = _CC195TrialSandbox(self)
		site_alpha = "sirket-a.cc195.example.test"
		member_alpha = "uye.a@sirket-a.cc195.example.test"
		record_alpha = "CC195-A-TODO-0001"
		company_alpha = sandbox.create_company_site(site_alpha)
		company_alpha.add_member(member_alpha)
		company_alpha.add_record("ToDo", record_alpha, member_alpha)

		first_part = b"CC-195-A first segment of large document.\n"
		second_part = b"CC-195-A second segment interrupted mid-transfer.\n"
		third_part = b"CC-195-A third segment of large document.\n"
		parts = (first_part, second_part, third_part)
		expected_bytes = first_part + second_part + third_part

		transport = _EndpointTransport(sandbox, site_alpha, member_alpha)
		transfer = access_files.ResumableUploadTransfer(transport)
		upload_id = transfer.begin(
			file_name="buyuk-rapor.txt",
			chunks=parts,
			is_private=True,
			attached_to_doctype="ToDo",
			attached_to_name=record_alpha,
		)

		# First attempt: chunks 0 and 2 succeed, while chunk 1 suffers a connection interruption.
		transport.upload_chunk(upload_id=upload_id, chunk_index=0, content=first_part)
		transport.drop_once_indices.add(1)
		with self.assertRaises(ConnectionError):
			transport.upload_chunk(upload_id=upload_id, chunk_index=1, content=second_part)
		transport.upload_chunk(upload_id=upload_id, chunk_index=2, content=third_part)

		# Before resuming, no final File exists and status reports only chunk 1 as missing.
		self.assertEqual(company_alpha.saved_files, [])
		mid_status = transport.upload_status(upload_id=upload_id)
		self.assertEqual(
			mid_status,
			{
				"upload_id": upload_id,
				"chunk_count": 3,
				"received_chunks": [0, 2],
				"missing_chunks": [1],
				"complete": False,
			},
		)

		# Resume asks the server for missing chunks and sends ONLY chunk 1 (not 0 or 2 again).
		transport.sent_chunk_indices.clear()
		completed = transfer.resume(upload_id=upload_id, chunks=parts)

		self.assertEqual(transport.sent_chunk_indices, [1])
		self.assertEqual(len(company_alpha.saved_files), 1)
		saved = company_alpha.saved_files[0]
		self.assertEqual(saved.content, expected_bytes)
		self.assertEqual(saved.file_name, "buyuk-rapor.txt")
		self.assertEqual(saved.is_private, 1)
		self.assertEqual((saved.attached_to_doctype, saved.attached_to_name), ("ToDo", record_alpha))
		self.assertEqual(completed["upload_id"], upload_id)
		self.assertEqual(completed["file_size"], len(expected_bytes))
		self.assertEqual(completed["content_hash"], hashlib.sha256(expected_bytes).hexdigest())

	def test_cc_195_b_foreign_company_chunk_is_not_added_to_upload(self):
		"""CC-195-B: a chunk from another company is refused and never added to the upload."""
		sandbox = _CC195TrialSandbox(self)
		primary_site = "sirket-bir.cc195.example.test"
		foreign_site = "sirket-iki.cc195.example.test"
		primary_member = "uye@sirket-bir.cc195.example.test"
		foreign_member = "uye@sirket-iki.cc195.example.test"
		primary_record = "CC195-B-TODO-0101"
		foreign_record = "CC195-B-TODO-0202"

		primary_company = sandbox.create_company_site(primary_site)
		primary_company.add_member(primary_member)
		primary_company.add_record("ToDo", primary_record, primary_member)

		foreign_company = sandbox.create_company_site(foreign_site)
		foreign_company.add_member(foreign_member)
		foreign_company.add_record("ToDo", foreign_record, foreign_member)

		first_part = b"Primary company chunk zero.\n"
		second_part = b"Primary company chunk one.\n"
		third_part = b"Primary company chunk two.\n"
		foreign_part = b"FOREIGN-COMPANY-INJECTED-CHUNK\n"

		primary_transport = _EndpointTransport(sandbox, primary_site, primary_member)
		started = primary_transport.start_upload(
			file_name="sozlesme-ek.txt",
			chunk_count=3,
			total_size=len(first_part) + len(second_part) + len(third_part),
			is_private=True,
			attached_to_doctype="ToDo",
			attached_to_name=primary_record,
		)
		upload_id = str(started["upload_id"])
		primary_transport.upload_chunk(upload_id=upload_id, chunk_index=0, content=first_part)

		# 1. Calling from the foreign company's own site with the upload_id is refused.
		foreign_transport = _EndpointTransport(sandbox, foreign_site, foreign_member)
		with self.assertRaises(sandbox.permission_error):
			foreign_transport.upload_chunk(upload_id=upload_id, chunk_index=1, content=foreign_part)

		# 2. A cross-site session bound to the foreign company targeting the primary site is refused.
		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(
				primary_site,
				primary_member,
				session_site=foreign_site,
				uploaded_file_bytes=foreign_part,
			):
				file_upload_api.upload_file_chunk(upload_id=upload_id, chunk_index=1)

		# 3. A chunk explicitly tagged with the foreign company's site is refused by the service.
		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(primary_site, primary_member):
				service = access_files.default_resumable_upload_service()
				service.store_chunk(
					upload_id=upload_id,
					chunk_index=1,
					content=foreign_part,
					chunk_company_site=foreign_site,
				)

		# None of the foreign attempts added chunk 1; chunks 1 and 2 remain missing.
		status_after_attacks = primary_transport.upload_status(upload_id=upload_id)
		self.assertEqual(status_after_attacks["received_chunks"], [0])
		self.assertEqual(status_after_attacks["missing_chunks"], [1, 2])
		self.assertEqual(foreign_company.saved_files, [])

		# Primary company resumes legitimately; assembled file holds only primary company bytes.
		transfer = access_files.ResumableUploadTransfer(primary_transport)
		primary_transport.sent_chunk_indices.clear()
		transfer.resume(upload_id=upload_id, chunks=(first_part, second_part, third_part))

		self.assertEqual(primary_transport.sent_chunk_indices, [1, 2])
		self.assertEqual(len(primary_company.saved_files), 1)
		assembled = primary_company.saved_files[0].content
		self.assertEqual(assembled, first_part + second_part + third_part)
		self.assertNotIn(foreign_part, assembled)

	def test_sequential_interruption_on_last_chunk_resends_only_third_chunk(self):
		"""When ResumableUploadTransfer drops on chunk 2 during initial run, retry sends only chunk 2."""
		sandbox = _CC195TrialSandbox(self)
		site_name = "sirket-seq.cc195.example.test"
		member = "uye.seq@sirket-seq.cc195.example.test"
		record_name = "CC195-SEQ-0001"
		company_state = sandbox.create_company_site(site_name)
		company_state.add_member(member)
		company_state.add_record("ToDo", record_name, member)

		parts = (b"alpha-", b"beta-", b"gamma")
		transport = _EndpointTransport(sandbox, site_name, member)
		transfer = access_files.ResumableUploadTransfer(transport)
		upload_id = transfer.begin(
			file_name="notlar.txt",
			chunks=parts,
			attached_to_doctype="ToDo",
			attached_to_name=record_name,
		)

		transport.drop_once_indices.add(2)
		with self.assertRaises(ConnectionError):
			transfer.resume(upload_id=upload_id, chunks=parts)
		self.assertEqual(transport.sent_chunk_indices, [0, 1, 2])

		transport.sent_chunk_indices.clear()
		completed = transfer.resume(upload_id=upload_id, chunks=parts)
		self.assertEqual(transport.sent_chunk_indices, [2])
		self.assertEqual(company_state.saved_files[0].content, b"alpha-beta-gamma")
		self.assertEqual(completed["file_size"], len(b"alpha-beta-gamma"))

	def test_json_base64_chunk_and_completeness_and_content_guards(self):
		"""JSON base64 chunks work; premature completion, revoked permissions and disguised programs fail."""
		sandbox = _CC195TrialSandbox(self)
		site_name = "sirket-guard.cc195.example.test"
		owner = "sahip@sirket-guard.cc195.example.test"
		colleague = "meslektas@sirket-guard.cc195.example.test"
		record_name = "CC195-GUARD-0001"
		company_state = sandbox.create_company_site(site_name)
		company_state.add_member(owner)
		company_state.add_member(colleague)
		company_state.add_record("ToDo", record_name, owner, colleague)

		# Public upload by a non-System-Manager is refused.
		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(site_name, owner):
				file_upload_api.start_file_upload(
					file_name="acik.txt", chunk_count=1, total_size=4, is_private=0
				)

		# Guest cannot start an upload.
		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(site_name, "Guest"):
				file_upload_api.start_file_upload(
					file_name="misafir.txt", chunk_count=1, total_size=4, is_private=1
				)

		# Another member of the same company cannot push chunks into owner's upload_id.
		with sandbox.request_as(site_name, owner):
			started = file_upload_api.start_file_upload(
				file_name="tablo.csv",
				chunk_count=2,
				total_size=10,
				is_private=1,
				attached_to_doctype="ToDo",
				attached_to_name=record_name,
			)
			upload_id = started["upload_id"]
			encoded_first = base64.b64encode(b"a;b\n1").decode("ascii")
			file_upload_api.upload_file_chunk(upload_id=upload_id, chunk_index=0, content=encoded_first)

			# Premature completion while chunk 1 is still missing is rejected.
			with self.assertRaises(sandbox.validation_error):
				file_upload_api.complete_file_upload(upload_id=upload_id)

		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(site_name, colleague):
				file_upload_api.upload_file_chunk(
					upload_id=upload_id,
					chunk_index=1,
					content=base64.b64encode(b";2\n34").decode("ascii"),
				)

		# Revoking the owner's record permission mid-upload blocks further chunks.
		company_state.revoke_record_access("ToDo", record_name, owner)
		with self.assertRaises(sandbox.permission_error):
			with sandbox.request_as(site_name, owner):
				file_upload_api.upload_file_chunk(
					upload_id=upload_id,
					chunk_index=1,
					content=base64.b64encode(b";2\n34").decode("ascii"),
				)

		# Disguised Windows executable split across chunks is rejected on assembly before saving File.
		company_state.add_record("ToDo", record_name, owner)
		executable = _windows_executable_bytes()
		split_point = len(executable) // 2
		exec_first, exec_second = executable[:split_point], executable[split_point:]
		with sandbox.request_as(site_name, owner):
			bad_started = file_upload_api.start_file_upload(
				file_name="fatura.pdf",
				chunk_count=2,
				total_size=len(executable),
				is_private=1,
				attached_to_doctype="ToDo",
				attached_to_name=record_name,
			)
			bad_id = bad_started["upload_id"]
			file_upload_api.upload_file_chunk(
				upload_id=bad_id,
				chunk_index=0,
				content=base64.b64encode(exec_first).decode("ascii"),
			)
			file_upload_api.upload_file_chunk(
				upload_id=bad_id,
				chunk_index=1,
				content=base64.b64encode(exec_second).decode("ascii"),
			)
			with self.assertRaises(Exception):
				file_upload_api.complete_file_upload(upload_id=bad_id)
		self.assertEqual(company_state.saved_files, [])

	def test_services_require_dependencies_through_constructors(self):
		"""Services enforce constructor dependency injection and reject missing ports."""
		with self.assertRaises(TypeError):
			access_files.ResumableUploadService(None, None, None)
		with self.assertRaises(TypeError):
			access_files.ResumableUploadTransfer(None)


if __name__ == "__main__":
	unittest.main()
