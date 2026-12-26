"""The file list on governed document types (G-121) and resumable chunked uploads (CC-195).

A private file is read through the record it is attached to. Frappe's `File` hook asks the
record (`frappe/core/doctype/file/file.py:1108`), so the single file and its download already
follow the rule. Frappe's list condition for `File` looks only at the document type of the
record (`file.py:1128`). A user who may read the type would see every attachment of it in the
file list: the file name and the name of the record it belongs to.

The engine adds one condition to the file list. A file attached to a governed document type is
listed only if its record passes the list rule of the user. Other files are left to Frappe.

A private file attached to a record is opened only for a user who may read the record (CC-35).
Frappe lets the owner of a file, and anyone the file is shared with, read it without asking the
record (`frappe/core/doctype/file/file.py`, `has_permission`). So the record is asked again on
every download and on every read of the file document. Public files are left to Frappe.

A temporary download address opens one private file for one minute (CC-189). The address carries
the file, the record the file is attached to, the member and the end time, signed with the site
key. Every read checks the signature, the end time, the member, the record of the file and the
record permission again. At the end time the address is closed for good. Nothing is stored, so
no scheduled job is needed to clean up old addresses.

Large uploads can be split into ordered chunks bound to a server-issued upload identifier
(CC-195). Each upload session is bound to one company site, one authenticated owner and the
optional target record. After an interruption, the status check lists received and missing
chunks so only missing chunks are sent again before assembling and verifying the final file.

Every upload session ends `UPLOAD_SESSION_LIFETIME_SECONDS` after it opens (CC-P222). After the end
time the server refuses new chunks, status checks and completion for the session. A System
Manager removes expired sessions and their chunks by hand with `purge_expired_uploads`. No
scheduled job runs the cleanup. A session written before CC-P222 has no stored end time, so its
end time is counted from the time its manifest was written.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol
from urllib.parse import quote
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils.password import get_encryption_key
from frappe.utils.response import make_access_log, send_private_file
from pypika.terms import Criterion

from platform_core.access import engine, rules
from platform_core.site_guard import normalize_site_name, verify_current_request
from platform_core.upload_guard import content_problem

FILE = "File"
UPLOAD_ID_PATTERN = re.compile(r"[a-f0-9]{32}")
MAX_UPLOAD_CHUNKS = 1024
MAX_IDENTIFIER_LENGTH = 140
UPLOAD_FOLDER = "resumable_uploads"
UPLOAD_SESSION_LIFETIME_SECONDS = 24 * 60 * 60
UPLOAD_EXPIRED = "This upload has expired. Start a new upload."
TRANSLATION_CONTEXT = "platform_core.access"


def record_allows_read(file, user: str | None = None) -> bool:
	"""May the user read the record a private file is attached to? `True` if the rule does not apply."""
	if not file.get("is_private"):
		return True
	doctype, name = file.get("attached_to_doctype"), file.get("attached_to_name")
	if not doctype or not name:
		return True
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	try:
		return bool(frappe.has_permission(doctype, "read", doc=name, user=user))
	except frappe.DoesNotExistError:
		# The record was deleted. Nobody can read it, so nobody gets its private file.
		frappe.clear_last_message()
		return False


def list_criterion(user: str) -> Criterion | None:
	"""The condition for the file list. Returns `None` if no document type is governed."""
	governed = sorted(rules.active_rules())
	if not governed:
		return None
	file = frappe.qb.DocType(FILE)
	conditions = []
	for doctype in governed:
		table = frappe.qb.DocType(doctype)
		visible = frappe.qb.from_(table).select(table.name).where(engine.list_criterion(doctype, user))
		conditions.append(
			file.attached_to_doctype.isnull()
			| (file.attached_to_doctype != doctype)
			| file.attached_to_name.isin(visible)
		)
	return Criterion.all(conditions)


DOWNLOAD_LIFETIME_SECONDS = 60
DOWNLOAD_METHOD = "platform_core.api.access.download_file"
# The signing key is derived from the site key, so it is used for nothing else.
DOWNLOAD_KEY_PURPOSE = b"platform_core.access.files.download_link"
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,1024}\.[A-Za-z0-9_-]{43}")
DOWNLOAD_HEADERS = {
	"Cache-Control": "private, no-store",
	"Referrer-Policy": "no-referrer",
	"X-Robots-Tag": "noindex, nofollow",
}
UNAVAILABLE = "This download address is not valid."
EXPIRED = "This download address has expired."


def _now() -> int:
	return int(time.time())


def _encode(payload: dict) -> str:
	text = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
	return base64.urlsafe_b64encode(text).rstrip(b"=").decode("ascii")


def _decode(body: str) -> dict:
	return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _signature(body: str) -> str:
	key = hmac.new(str(get_encryption_key()).encode(), DOWNLOAD_KEY_PURPOSE, hashlib.sha256).digest()
	digest = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
	return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _refuse(message: str = UNAVAILABLE):
	frappe.throw(_(message), frappe.PermissionError)


def _load_file(name: str):
	try:
		return frappe.get_doc(FILE, name)
	except frappe.DoesNotExistError:
		frappe.clear_last_message()
		return None


def _member() -> str:
	user = frappe.session.user
	if not user or user == "Guest":
		_refuse()
	return user


def issue_download_link(file_name: str) -> dict:
	"""Make a one-minute download address for a private file of a record the member may read."""
	user = _member()
	file = _load_file(file_name) if isinstance(file_name, str) and file_name else None
	if (
		not file
		or not file.get("is_private")
		or not file.get("attached_to_doctype")
		or not file.get("attached_to_name")
		or not file.is_downloadable()
	):
		_refuse()
	expires_at = _now() + DOWNLOAD_LIFETIME_SECONDS
	body = _encode(
		{
			"file": file.name,
			"doctype": file.attached_to_doctype,
			"record": file.attached_to_name,
			"user": user,
			"exp": expires_at,
		}
	)
	token = f"{body}.{_signature(body)}"
	return {
		"path": f"/api/method/{DOWNLOAD_METHOD}?token={quote(token)}",
		"expires_at": expires_at,
		"expires_in": DOWNLOAD_LIFETIME_SECONDS,
	}


def _verified_payload(token: object) -> dict:
	if not isinstance(token, str) or not TOKEN_SHAPE.fullmatch(token):
		_refuse()
	body, signature = token.split(".")
	if not hmac.compare_digest(_signature(body), signature):
		_refuse()
	try:
		payload = _decode(body)
	except ValueError:
		_refuse()
	if not isinstance(payload, dict) or type(payload.get("exp")) is not int:
		_refuse()
	return payload


def open_download_link(token: object):
	"""Send the file of a temporary download address. Every read checks the whole right again."""
	payload = _verified_payload(token)
	# The time limit is checked on every read. At the end time the address is closed.
	if _now() >= payload["exp"]:
		_refuse(EXPIRED)
	user = _member()
	if not hmac.compare_digest(str(payload.get("user")), user):
		_refuse()
	file = _load_file(str(payload.get("file")))
	if (
		not file
		or not file.get("is_private")
		or file.get("attached_to_doctype") != payload.get("doctype")
		or file.get("attached_to_name") != payload.get("record")
		or not str(file.get("file_url") or "").startswith("/private/")
		# The record permission and the closed report rule are asked again (CC-35).
		or not file.is_downloadable()
	):
		_refuse()
	make_access_log(doctype=FILE, document=file.name, file_type=os.path.splitext(file.file_url)[-1][1:])
	response = send_private_file(file.file_url.split("/private", 1)[1], filename=file.file_name)
	response.headers.update(DOWNLOAD_HEADERS)
	return response


def get_max_file_size() -> int:
	"""Return the active site's maximum allowed upload size in bytes."""
	from frappe.core.api.file import get_max_file_size as frappe_max_file_size

	return int(frappe_max_file_size())


@dataclass(frozen=True, slots=True)
class UploadSession:
	"""Server-side metadata binding an upload identifier to one company site, user and record."""

	upload_id: str
	company_site: str
	owner: str
	file_name: str
	chunk_count: int
	total_size: int
	is_private: bool = True
	attached_to_doctype: str | None = None
	attached_to_name: str | None = None
	expires_at: int = 0

	def expired(self, now: int) -> bool:
		return now >= self.expires_at

	def to_dict(self) -> dict[str, object]:
		return {
			"upload_id": self.upload_id,
			"company_site": self.company_site,
			"owner": self.owner,
			"file_name": self.file_name,
			"chunk_count": self.chunk_count,
			"total_size": self.total_size,
			"is_private": self.is_private,
			"attached_to_doctype": self.attached_to_doctype,
			"attached_to_name": self.attached_to_name,
			"expires_at": self.expires_at,
		}


@dataclass(frozen=True, slots=True)
class PurgedUploads:
	"""Upload sessions and chunk files removed by one expired-upload cleanup run."""

	removed_uploads: tuple[str, ...]
	removed_chunks: int

	def to_dict(self) -> dict[str, object]:
		return {
			"removed_uploads": list(self.removed_uploads),
			"removed_chunks": self.removed_chunks,
		}


@dataclass(frozen=True, slots=True)
class UploadProgress:
	"""Received and missing chunk indices for a resumable upload."""

	upload_id: str
	chunk_count: int
	received_chunks: tuple[int, ...]
	missing_chunks: tuple[int, ...]

	@property
	def complete(self) -> bool:
		return not self.missing_chunks

	def to_dict(self) -> dict[str, object]:
		return {
			"upload_id": self.upload_id,
			"chunk_count": self.chunk_count,
			"received_chunks": list(self.received_chunks),
			"missing_chunks": list(self.missing_chunks),
			"complete": self.complete,
		}


@dataclass(frozen=True, slots=True)
class CompletedUpload:
	"""Metadata of the final verified and saved File document."""

	upload_id: str
	file_id: str
	file_name: str
	file_url: str
	file_size: int
	content_hash: str
	is_private: bool
	attached_to_doctype: str | None = None
	attached_to_name: str | None = None

	def to_dict(self) -> dict[str, object]:
		return {
			"upload_id": self.upload_id,
			"file_id": self.file_id,
			"file_name": self.file_name,
			"file_url": self.file_url,
			"file_size": self.file_size,
			"content_hash": self.content_hash,
			"is_private": self.is_private,
			"attached_to_doctype": self.attached_to_doctype,
			"attached_to_name": self.attached_to_name,
		}


class UploadAccessGateway(Protocol):
	"""Authorization and content-policy port injected into `ResumableUploadService`."""

	def active_site(self) -> str:
		"""Return the normalized active company site from server state."""

	def current_user(self) -> str:
		"""Return the authenticated session user, or `Guest`."""

	def max_file_size(self) -> int:
		"""Return the maximum permitted assembled file size in bytes."""

	def authorize_upload(
		self,
		*,
		company_site: str,
		user: str,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> None:
		"""Verify company site, user membership and target record permissions."""

	def verify_file_content(self, *, file_name: str, content: bytes) -> None:
		"""Verify that assembled file bytes match the declared extension and contain no executable."""

	def authorize_cleanup(self, *, company_site: str, user: str) -> None:
		"""Allow the expired-upload cleanup only to a System Manager of the active company site."""

	def deny(self, message: str) -> NoReturn:
		"""Abort with a permission error."""

	def reject_input(self, message: str, *format_args: object) -> NoReturn:
		"""Abort with an input validation error."""


class UploadChunkStore(Protocol):
	"""Company-partitioned persistence port for upload sessions and binary chunks."""

	def create_session(self, session: UploadSession) -> None:
		"""Persist a newly opened upload session under its company site."""

	def read_session(self, company_site: str, upload_id: str) -> UploadSession | None:
		"""Read the upload session for `(company_site, upload_id)`, or `None` if absent."""

	def write_chunk(self, company_site: str, upload_id: str, chunk_index: int, content: bytes) -> None:
		"""Persist `content` for `chunk_index` under `(company_site, upload_id)`."""

	def read_chunk(self, company_site: str, upload_id: str, chunk_index: int) -> bytes | None:
		"""Return stored bytes for `chunk_index` under `(company_site, upload_id)`, or `None`."""

	def received_indices(self, company_site: str, upload_id: str, chunk_count: int) -> tuple[int, ...]:
		"""Return sorted zero-based chunk indices stored for `(company_site, upload_id)`."""

	def remove_session(self, company_site: str, upload_id: str) -> None:
		"""Delete the temporary upload session and all stored chunks."""

	def list_upload_ids(self, company_site: str) -> tuple[str, ...]:
		"""Return the identifiers of every stored upload session under `company_site`."""


class AssembledFileWriter(Protocol):
	"""Persistence port that saves the final assembled `File` record."""

	def write_file(self, session: UploadSession, content: bytes) -> CompletedUpload:
		"""Create the `File` record for `session` and return its summary."""


class UploadTransport(Protocol):
	"""Client or in-process transport port used by `ResumableUploadTransfer`."""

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
		"""Open a new upload session and return its initial progress dictionary."""

	def upload_chunk(self, *, upload_id: str, chunk_index: int, content: bytes) -> dict[str, object]:
		"""Send one chunk bound to `upload_id`."""

	def upload_status(self, *, upload_id: str) -> dict[str, object]:
		"""Fetch current progress including `missing_chunks`."""

	def complete_upload(self, *, upload_id: str) -> dict[str, object]:
		"""Assemble all received chunks and return the saved file dictionary."""


def _clean_optional_name(raw_name: str | None) -> str | None:
	if raw_name is None:
		return None
	if not isinstance(raw_name, str):
		return ""
	trimmed = raw_name.strip()
	return trimmed or None


def _clean_file_name(raw_file_name: str) -> str:
	if not isinstance(raw_file_name, str):
		return ""
	candidate = raw_file_name.strip()
	if (
		not candidate
		or len(candidate) > MAX_IDENTIFIER_LENGTH
		or "\x00" in candidate
		or "/" in candidate
		or "\\" in candidate
		or candidate in {".", ".."}
		or os.path.basename(candidate) != candidate
	):
		return ""
	return candidate


class ResumableUploadService:
	"""Coordinate chunked uploads bound to an upload ID, company site, user and target record."""

	def __init__(
		self,
		access_gateway: UploadAccessGateway,
		chunk_store: UploadChunkStore,
		file_writer: AssembledFileWriter,
		clock: Callable[[], int] | None = None,
	) -> None:
		if access_gateway is None or not callable(getattr(access_gateway, "authorize_upload", None)):
			raise TypeError("access_gateway must implement UploadAccessGateway.")
		if chunk_store is None or not callable(getattr(chunk_store, "write_chunk", None)):
			raise TypeError("chunk_store must implement UploadChunkStore.")
		if file_writer is None or not callable(getattr(file_writer, "write_file", None)):
			raise TypeError("file_writer must implement AssembledFileWriter.")
		self._access_gateway = access_gateway
		self._chunk_store = chunk_store
		self._file_writer = file_writer
		self._clock = clock or _now

	def start_upload(
		self,
		*,
		file_name: str,
		chunk_count: int,
		total_size: int,
		is_private: bool = True,
		attached_to_doctype: str | None = None,
		attached_to_name: str | None = None,
	) -> UploadProgress:
		company_site = normalize_site_name(self._access_gateway.active_site())
		user = self._access_gateway.current_user()
		target_doctype = _clean_optional_name(attached_to_doctype)
		target_name = _clean_optional_name(attached_to_name)
		if target_doctype == "" or target_name == "":
			self._access_gateway.reject_input("Both target document type and target record name are required together.")
		if bool(target_doctype) != bool(target_name):
			self._access_gateway.reject_input("Both target document type and target record name are required together.")
		if target_doctype and (
			len(target_doctype) > MAX_IDENTIFIER_LENGTH or len(target_name or "") > MAX_IDENTIFIER_LENGTH
		):
			self._access_gateway.deny("This upload is not available.")

		self._access_gateway.authorize_upload(
			company_site=company_site,
			user=user,
			is_private=bool(is_private),
			attached_to_doctype=target_doctype,
			attached_to_name=target_name,
		)

		clean_name = _clean_file_name(file_name)
		if not clean_name:
			self._access_gateway.reject_input("The file name is not valid.")
		if type(chunk_count) is not int or not (1 <= chunk_count <= MAX_UPLOAD_CHUNKS):
			self._access_gateway.reject_input(
				"Chunk count must be between 1 and {0}.",
				MAX_UPLOAD_CHUNKS,
			)
		size_limit = self._access_gateway.max_file_size()
		if type(total_size) is not int or not (1 <= total_size <= size_limit):
			self._access_gateway.reject_input(
				"Total file size must be between 1 and {0} bytes.",
				size_limit,
			)
		if chunk_count > total_size:
			self._access_gateway.reject_input("Chunk count cannot exceed total file size.")

		upload_id = uuid4().hex
		session = UploadSession(
			upload_id=upload_id,
			company_site=company_site,
			owner=user,
			file_name=clean_name,
			chunk_count=chunk_count,
			total_size=total_size,
			is_private=bool(is_private),
			attached_to_doctype=target_doctype,
			attached_to_name=target_name,
			expires_at=int(self._clock()) + UPLOAD_SESSION_LIFETIME_SECONDS,
		)
		self._chunk_store.create_session(session)
		return UploadProgress(
			upload_id=upload_id,
			chunk_count=chunk_count,
			received_chunks=(),
			missing_chunks=tuple(range(chunk_count)),
		)

	def _authorized_session(self, upload_id: str, chunk_company_site: str | None = None) -> UploadSession:
		active_site = normalize_site_name(self._access_gateway.active_site())
		user = self._access_gateway.current_user()
		if not active_site or not user or user == "Guest":
			self._access_gateway.deny("This upload is not available.")
		if not isinstance(upload_id, str) or not UPLOAD_ID_PATTERN.fullmatch(upload_id):
			self._access_gateway.deny("This upload is not available.")
		if chunk_company_site is not None and normalize_site_name(chunk_company_site) != active_site:
			self._access_gateway.deny("This upload is not available.")
		session = self._chunk_store.read_session(active_site, upload_id)
		if session is None or normalize_site_name(session.company_site) != active_site or session.owner != user:
			self._access_gateway.deny("This upload is not available.")
		self._access_gateway.authorize_upload(
			company_site=active_site,
			user=user,
			is_private=session.is_private,
			attached_to_doctype=session.attached_to_doctype,
			attached_to_name=session.attached_to_name,
		)
		if session.expired(int(self._clock())):
			self._access_gateway.reject_input(UPLOAD_EXPIRED)
		return session

	def _build_progress(self, session: UploadSession) -> UploadProgress:
		received = self._chunk_store.received_indices(
			session.company_site,
			session.upload_id,
			session.chunk_count,
		)
		received_set = set(received)
		missing = tuple(index for index in range(session.chunk_count) if index not in received_set)
		return UploadProgress(
			upload_id=session.upload_id,
			chunk_count=session.chunk_count,
			received_chunks=received,
			missing_chunks=missing,
		)

	def store_chunk(
		self,
		*,
		upload_id: str,
		chunk_index: int,
		content: bytes,
		chunk_company_site: str | None = None,
	) -> UploadProgress:
		session = self._authorized_session(upload_id, chunk_company_site=chunk_company_site)
		if type(chunk_index) is not int or not (0 <= chunk_index < session.chunk_count):
			self._access_gateway.reject_input("Chunk index is outside the upload range.")
		if not isinstance(content, bytes) or not content:
			self._access_gateway.reject_input("Chunk payload must be non-empty bytes.")

		existing_chunk = self._chunk_store.read_chunk(session.company_site, session.upload_id, chunk_index)
		if existing_chunk is not None:
			if existing_chunk != content:
				self._access_gateway.reject_input("Uploaded chunk content conflicts with the stored chunk.")
			return self._build_progress(session)

		stored_bytes = len(content)
		for index in self._chunk_store.received_indices(
			session.company_site,
			session.upload_id,
			session.chunk_count,
		):
			prior_bytes = self._chunk_store.read_chunk(session.company_site, session.upload_id, index)
			if prior_bytes is not None:
				stored_bytes += len(prior_bytes)
		if stored_bytes > session.total_size or stored_bytes > self._access_gateway.max_file_size():
			self._access_gateway.reject_input("Uploaded chunks exceed the declared file size.")

		self._chunk_store.write_chunk(session.company_site, session.upload_id, chunk_index, content)
		return self._build_progress(session)

	def upload_status(self, *, upload_id: str) -> UploadProgress:
		session = self._authorized_session(upload_id)
		return self._build_progress(session)

	def request_missing_chunks(self, *, upload_id: str) -> tuple[int, ...]:
		"""Return only the missing zero-based chunk indices for `upload_id`."""
		return self.upload_status(upload_id=upload_id).missing_chunks

	def complete_upload(self, *, upload_id: str) -> CompletedUpload:
		session = self._authorized_session(upload_id)
		progress = self._build_progress(session)
		if progress.missing_chunks:
			self._access_gateway.reject_input("Upload is incomplete; missing chunks remain.")

		ordered_parts: list[bytes] = []
		for index in range(session.chunk_count):
			part_bytes = self._chunk_store.read_chunk(session.company_site, session.upload_id, index)
			if part_bytes is None:
				self._access_gateway.reject_input("Upload is incomplete; missing chunks remain.")
			ordered_parts.append(part_bytes)
		assembled_bytes = b"".join(ordered_parts)
		if len(assembled_bytes) != session.total_size or len(assembled_bytes) > self._access_gateway.max_file_size():
			self._access_gateway.reject_input("Assembled file size does not match the declared size.")

		self._access_gateway.verify_file_content(file_name=session.file_name, content=assembled_bytes)
		completed = self._file_writer.write_file(session, assembled_bytes)
		self._chunk_store.remove_session(session.company_site, session.upload_id)
		return completed

	def purge_expired_uploads(self) -> PurgedUploads:
		"""Remove every expired upload session of the active company site with all of its chunks."""
		active_site = normalize_site_name(self._access_gateway.active_site())
		user = self._access_gateway.current_user()
		if not active_site or not user or user == "Guest":
			self._access_gateway.deny("No permission to remove expired uploads.")
		self._access_gateway.authorize_cleanup(company_site=active_site, user=user)

		now = int(self._clock())
		removed_uploads: list[str] = []
		removed_chunks = 0
		for upload_id in self._chunk_store.list_upload_ids(active_site):
			session = self._chunk_store.read_session(active_site, upload_id)
			if session is None or not session.expired(now):
				continue
			removed_chunks += len(
				self._chunk_store.received_indices(active_site, upload_id, session.chunk_count)
			)
			self._chunk_store.remove_session(active_site, upload_id)
			removed_uploads.append(upload_id)
		return PurgedUploads(removed_uploads=tuple(removed_uploads), removed_chunks=removed_chunks)


class ResumableUploadTransfer:
	"""Coordinator that opens a chunked upload and re-sends only missing chunks after interruption."""

	def __init__(self, transport: UploadTransport) -> None:
		if transport is None or not callable(getattr(transport, "upload_status", None)):
			raise TypeError("transport must implement UploadTransport.")
		self._transport = transport

	def begin(
		self,
		*,
		file_name: str,
		chunks: Sequence[bytes],
		is_private: bool = True,
		attached_to_doctype: str | None = None,
		attached_to_name: str | None = None,
	) -> str:
		if not chunks or any(not isinstance(part, bytes) or not part for part in chunks):
			raise ValueError("chunks must be a non-empty sequence of non-empty byte parts.")
		started = self._transport.start_upload(
			file_name=file_name,
			chunk_count=len(chunks),
			total_size=sum(len(part) for part in chunks),
			is_private=is_private,
			attached_to_doctype=attached_to_doctype,
			attached_to_name=attached_to_name,
		)
		return str(started["upload_id"])

	def resume(self, *, upload_id: str, chunks: Sequence[bytes]) -> dict[str, object]:
		"""Ask for missing chunks of `upload_id`, send only those chunks and complete the file."""
		status = self._transport.upload_status(upload_id=upload_id)
		missing_indices = list(status["missing_chunks"])
		for chunk_index in missing_indices:
			self._transport.upload_chunk(
				upload_id=upload_id,
				chunk_index=int(chunk_index),
				content=chunks[int(chunk_index)],
			)
		return self._transport.complete_upload(upload_id=upload_id)


@contextmanager
def _muted_messages():
	flags = getattr(frappe, "flags", None)
	if flags is None:
		yield
		return
	previous = getattr(flags, "mute_messages", False)
	flags.mute_messages = True
	try:
		yield
	finally:
		flags.mute_messages = previous


class FrappeUploadAccessGateway:
	"""Production `UploadAccessGateway` backed by Frappe session, site guard and record permissions."""

	def active_site(self) -> str:
		return normalize_site_name(getattr(frappe.local, "site", None))

	def current_user(self) -> str:
		session = getattr(frappe.local, "session", None)
		user = getattr(session, "user", None) if session is not None else getattr(frappe.session, "user", None)
		return str(user or "Guest")

	def max_file_size(self) -> int:
		return get_max_file_size()

	def deny(self, message: str) -> NoReturn:
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str, *format_args: object) -> NoReturn:
		translated = frappe._(message, context=TRANSLATION_CONTEXT)
		if format_args:
			translated = translated.format(*format_args)
		frappe.throw(translated, frappe.ValidationError)

	def authorize_upload(
		self,
		*,
		company_site: str,
		user: str,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> None:
		verify_current_request(after_auth=True)
		active = self.active_site()
		if not active or normalize_site_name(company_site) != active:
			self.deny("This upload is not available.")
		if not user or user == "Guest":
			self.deny("No permission to upload files.")
		if not is_private and user != "Administrator" and "System Manager" not in frappe.get_roles(user):
			self.deny("Only a System Manager may upload a public file.")

		if attached_to_doctype and attached_to_name:
			with _muted_messages():
				if not frappe.db.exists("DocType", attached_to_doctype):
					self.deny("This upload is not available.")
				if not frappe.db.exists(attached_to_doctype, attached_to_name):
					self.deny("This upload is not available.")
				readable = bool(
					frappe.has_permission(attached_to_doctype, "read", doc=attached_to_name, user=user)
				)
				writable = bool(
					frappe.has_permission(attached_to_doctype, "write", doc=attached_to_name, user=user)
				)
			if not (readable and writable):
				self.deny("This upload is not available.")
			return

		if not frappe.has_permission(FILE, "create", user=user):
			self.deny("No permission to upload files.")

	def verify_file_content(self, *, file_name: str, content: bytes) -> None:
		if content_problem(file_name, content):
			from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

			extension = os.path.splitext(file_name or "")[1].lstrip(".").upper()
			frappe.throw(
				frappe._("The content of the file does not match the {0} file type.").format(extension),
				FileTypeNotAllowed,
			)

	def authorize_cleanup(self, *, company_site: str, user: str) -> None:
		verify_current_request(after_auth=True)
		active = self.active_site()
		if not active or normalize_site_name(company_site) != active:
			self.deny("No permission to remove expired uploads.")
		if not user or user == "Guest" or "System Manager" not in frappe.get_roles(user):
			self.deny("No permission to remove expired uploads.")


class SiteDirectoryChunkStore:
	"""Stores each upload session and its chunks inside the active Frappe site's private directory."""

	def __init__(self, directory_resolver: Callable[[], Path] | None = None) -> None:
		self._directory_resolver = directory_resolver or self._default_directory

	@staticmethod
	def _default_directory() -> Path:
		return Path(frappe.get_site_path("private", UPLOAD_FOLDER))

	def _session_dir(self, company_site: str, upload_id: str) -> Path | None:
		normalized_site = normalize_site_name(company_site)
		if not normalized_site or not isinstance(upload_id, str) or not UPLOAD_ID_PATTERN.fullmatch(upload_id):
			return None
		base_dir = self._directory_resolver().resolve()
		target_dir = (base_dir / upload_id).resolve()
		if not target_dir.is_relative_to(base_dir):
			return None
		return target_dir

	@staticmethod
	def _atomic_write(directory: Path, target_path: Path, raw_bytes: bytes) -> None:
		directory.mkdir(parents=True, exist_ok=True)
		staging_path = directory / f".part-{uuid4().hex}"
		try:
			staging_path.write_bytes(raw_bytes)
			os.replace(staging_path, target_path)
		except BaseException:
			if staging_path.exists():
				staging_path.unlink(missing_ok=True)
			raise

	def create_session(self, session: UploadSession) -> None:
		session_dir = self._session_dir(session.company_site, session.upload_id)
		if session_dir is None:
			raise ValueError("Invalid company site or upload identifier.")
		manifest_bytes = json.dumps(session.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
		self._atomic_write(session_dir, session_dir / "manifest.json", manifest_bytes)

	def read_session(self, company_site: str, upload_id: str) -> UploadSession | None:
		session_dir = self._session_dir(company_site, upload_id)
		if session_dir is None:
			return None
		manifest_path = session_dir / "manifest.json"
		if not manifest_path.is_file():
			return None
		try:
			manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			return None
		if normalize_site_name(manifest.get("company_site")) != normalize_site_name(company_site):
			return None
		stored_end = manifest.get("expires_at")
		if type(stored_end) is int:
			expires_at = stored_end
		else:
			# Sessions written before CC-P222 have no end time. Count it from the manifest write time.
			try:
				expires_at = int(manifest_path.stat().st_mtime) + UPLOAD_SESSION_LIFETIME_SECONDS
			except OSError:
				return None
		return UploadSession(
			upload_id=str(manifest["upload_id"]),
			company_site=str(manifest["company_site"]),
			owner=str(manifest["owner"]),
			file_name=str(manifest["file_name"]),
			chunk_count=int(manifest["chunk_count"]),
			total_size=int(manifest["total_size"]),
			is_private=bool(manifest["is_private"]),
			attached_to_doctype=manifest.get("attached_to_doctype"),
			attached_to_name=manifest.get("attached_to_name"),
			expires_at=expires_at,
		)

	@staticmethod
	def _chunk_filename(chunk_index: int) -> str:
		return f"chunk_{chunk_index:04d}.part"

	def write_chunk(self, company_site: str, upload_id: str, chunk_index: int, content: bytes) -> None:
		session_dir = self._session_dir(company_site, upload_id)
		if session_dir is None or not (session_dir / "manifest.json").is_file():
			raise ValueError("Upload session does not exist.")
		target_path = session_dir / self._chunk_filename(chunk_index)
		self._atomic_write(session_dir, target_path, content)

	def read_chunk(self, company_site: str, upload_id: str, chunk_index: int) -> bytes | None:
		session_dir = self._session_dir(company_site, upload_id)
		if session_dir is None:
			return None
		chunk_path = session_dir / self._chunk_filename(chunk_index)
		if not chunk_path.is_file():
			return None
		return chunk_path.read_bytes()

	def received_indices(self, company_site: str, upload_id: str, chunk_count: int) -> tuple[int, ...]:
		session_dir = self._session_dir(company_site, upload_id)
		if session_dir is None or not session_dir.is_dir():
			return ()
		indices = [
			index
			for index in range(chunk_count)
			if (session_dir / self._chunk_filename(index)).is_file()
		]
		return tuple(indices)

	def remove_session(self, company_site: str, upload_id: str) -> None:
		session_dir = self._session_dir(company_site, upload_id)
		if session_dir is not None and session_dir.is_dir():
			shutil.rmtree(session_dir, ignore_errors=True)

	def list_upload_ids(self, company_site: str) -> tuple[str, ...]:
		if not normalize_site_name(company_site):
			return ()
		base_dir = self._directory_resolver()
		if not base_dir.is_dir():
			return ()
		return tuple(
			sorted(
				entry.name
				for entry in base_dir.iterdir()
				if entry.is_dir() and not entry.is_symlink() and UPLOAD_ID_PATTERN.fullmatch(entry.name)
			)
		)


class FrappeAssembledFileWriter:
	"""Inserts the verified assembled `File` document through Frappe's standard permission checks."""

	def write_file(self, session: UploadSession, content: bytes) -> CompletedUpload:
		document = frappe.get_doc(
			{
				"doctype": FILE,
				"file_name": session.file_name,
				"content": content,
				"is_private": 1 if session.is_private else 0,
				"attached_to_doctype": session.attached_to_doctype,
				"attached_to_name": session.attached_to_name,
			}
		)
		document.insert()
		digest = hashlib.sha256(content).hexdigest()
		return CompletedUpload(
			upload_id=session.upload_id,
			file_id=str(document.name),
			file_name=str(document.file_name),
			file_url=str(document.file_url),
			file_size=len(content),
			content_hash=digest,
			is_private=bool(document.is_private),
			attached_to_doctype=session.attached_to_doctype,
			attached_to_name=session.attached_to_name,
		)


def default_resumable_upload_service() -> ResumableUploadService:
	"""Construct `ResumableUploadService` wired to the active Frappe site adapters."""
	return ResumableUploadService(
		access_gateway=FrappeUploadAccessGateway(),
		chunk_store=SiteDirectoryChunkStore(),
		file_writer=FrappeAssembledFileWriter(),
	)
