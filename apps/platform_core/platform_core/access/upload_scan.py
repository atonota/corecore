# SPDX-License-Identifier: MIT
"""CC-P354: a panel upload is saved only after the virus scanner says it is clean.

Panel accounts (Frappe Website Users) could not upload files (G-48), because an unscanned file was a
risk. `ScannedUploadService` opens one upload route for them with these rules:

1. The upload passes the same access and content checks as every other upload
   (`platform_core.access.files.FrappeUploadAccessGateway` and `platform_core.upload_guard`).
2. The bytes go to a quarantine folder first. The folder is outside `public/files` and
   `private/files`, and no `File` record points to it, so nobody can download a held file.
3. The scanner reads the held file. Only a clean answer saves the `File` record.
4. An infected file is deleted and one `PLT Upload Incident` record is opened.
5. If the scanner is not configured, does not answer in time or answers something unknown, the file
   is deleted and the upload is refused (fail closed).

The production scanner is a ClamAV daemon reached over TCP with its `INSTREAM` command
(`ClamdScanner`). The address comes from the site settings `upload_scanner_host`,
`upload_scanner_port` and `upload_scanner_timeout`. This module installs no scanner on the server.
"""

from __future__ import annotations

import enum
import hashlib
import os
import re
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import frappe

from platform_core.access.files import (
	CompletedUpload,
	FrappeAssembledFileWriter,
	FrappeUploadAccessGateway,
	UploadSession,
	_clean_file_name,
	_clean_optional_name,
)
from platform_core.site_guard import normalize_site_name

INCIDENT_DOCTYPE = "PLT Upload Incident"
QUARANTINE_FOLDER = "upload_quarantine"
TRANSLATION_CONTEXT = "platform_core.access"
DEFAULT_SCANNER_PORT = 3310
DEFAULT_SCANNER_TIMEOUT_SECONDS = 10.0
MAX_SCANNER_TIMEOUT_SECONDS = 60.0
# clamd reads the stream in chunks. Each chunk starts with its length as a 4 byte big endian number.
CLAMD_CHUNK_SIZE = 64 * 1024
MAX_SCANNER_REPLY_BYTES = 4096
QUARANTINE_TOKEN = re.compile(r"[a-f0-9]{32}")
SIGNATURE_LENGTH = 140


class ScanOutcome(enum.Enum):
	CLEAN = "clean"
	INFECTED = "infected"


@dataclass(frozen=True)
class ScanResult:
	"""The scanner's answer. `signature` names the threat of an infected file."""

	outcome: ScanOutcome
	signature: str | None = None


class ScannerUnavailableError(Exception):
	"""The scanner is not configured, cannot be reached, timed out or gave an unknown answer."""


class MalwareScanner(Protocol):
	def scan(self, path: Path) -> ScanResult:
		"""Scan the held file at `path`. Raise `ScannerUnavailableError` when no answer is possible."""


class ClamdScanner:
	"""Scans a file with a ClamAV daemon over TCP (`zINSTREAM`)."""

	def __init__(
		self,
		host: str,
		port: int = DEFAULT_SCANNER_PORT,
		timeout: float = DEFAULT_SCANNER_TIMEOUT_SECONDS,
		connect: Callable[..., socket.socket] = socket.create_connection,
	) -> None:
		self._host = host
		self._port = port
		self._timeout = timeout
		self._connect = connect

	def scan(self, path: Path) -> ScanResult:
		try:
			with self._connect((self._host, self._port), timeout=self._timeout) as connection:
				connection.settimeout(self._timeout)
				connection.sendall(b"zINSTREAM\0")
				with open(path, "rb") as stream:
					while chunk := stream.read(CLAMD_CHUNK_SIZE):
						connection.sendall(struct.pack(">I", len(chunk)) + chunk)
				connection.sendall(struct.pack(">I", 0))
				reply = self._read_reply(connection)
		except (OSError, TimeoutError) as error:
			raise ScannerUnavailableError("The scanner did not answer.") from error
		return parse_clamd_reply(reply)

	@staticmethod
	def _read_reply(connection: socket.socket) -> bytes:
		reply = b""
		while b"\0" not in reply and len(reply) < MAX_SCANNER_REPLY_BYTES:
			part = connection.recv(MAX_SCANNER_REPLY_BYTES)
			if not part:
				break
			reply += part
		return reply


def parse_clamd_reply(reply: bytes) -> ScanResult:
	"""Read `stream: OK` or `stream: <name> FOUND`. Every other answer means no decision."""
	text = reply.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
	if text == "stream: OK":
		return ScanResult(ScanOutcome.CLEAN)
	if text.startswith("stream: ") and text.endswith(" FOUND"):
		signature = text[len("stream: ") : -len(" FOUND")].strip()
		return ScanResult(ScanOutcome.INFECTED, signature[:SIGNATURE_LENGTH] or None)
	raise ScannerUnavailableError("The scanner gave an unknown answer.")


class UnconfiguredScanner:
	"""Used when the site has no scanner address. Every upload is refused."""

	def scan(self, path: Path) -> ScanResult:
		raise ScannerUnavailableError("No virus scanner is configured for this site.")


def configured_scanner() -> MalwareScanner:
	"""The scanner named in the site settings, or a scanner that refuses every file."""
	host = frappe.conf.get("upload_scanner_host")
	if not isinstance(host, str) or not host.strip():
		return UnconfiguredScanner()
	try:
		port = int(frappe.conf.get("upload_scanner_port") or DEFAULT_SCANNER_PORT)
		timeout = float(frappe.conf.get("upload_scanner_timeout") or DEFAULT_SCANNER_TIMEOUT_SECONDS)
	except (TypeError, ValueError):
		return UnconfiguredScanner()
	if not (0 < port < 65536) or not (0 < timeout <= MAX_SCANNER_TIMEOUT_SECONDS):
		return UnconfiguredScanner()
	return ClamdScanner(host.strip(), port, timeout)


class QuarantineStore:
	"""Holds unscanned bytes in the site's private folder, outside every downloadable path."""

	def __init__(self, directory_resolver: Callable[[], Path] | None = None) -> None:
		self._directory_resolver = directory_resolver or self._default_directory

	@staticmethod
	def _default_directory() -> Path:
		return Path(frappe.get_site_path("private", QUARANTINE_FOLDER))

	def _path(self, token: str) -> Path:
		if not QUARANTINE_TOKEN.fullmatch(token or ""):
			raise ValueError("Invalid quarantine token.")
		return self._directory_resolver().resolve() / token

	def hold(self, content: bytes) -> str:
		directory = self._directory_resolver()
		directory.mkdir(mode=0o700, parents=True, exist_ok=True)
		token = uuid4().hex
		descriptor = os.open(self._path(token), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
		with os.fdopen(descriptor, "wb") as stream:
			stream.write(content)
		return token

	def path_of(self, token: str) -> Path:
		return self._path(token)

	def release(self, token: str) -> bytes:
		return self._path(token).read_bytes()

	def destroy(self, token: str) -> None:
		self._path(token).unlink(missing_ok=True)


class IncidentLog(Protocol):
	def record_infected(
		self, *, session: UploadSession, content_hash: str, file_size: int, signature: str | None
	) -> str:
		"""Open one incident record and return its name."""


class FrappeIncidentLog:
	"""Writes `PLT Upload Incident` and keeps it when the request is rolled back."""

	def record_infected(
		self, *, session: UploadSession, content_hash: str, file_size: int, signature: str | None
	) -> str:
		incident = frappe.get_doc(
			{
				"doctype": INCIDENT_DOCTYPE,
				"site": session.company_site,
				"uploaded_by": session.owner,
				"file_name": session.file_name,
				"file_size": file_size,
				"content_hash": content_hash,
				"signature": (signature or "")[:SIGNATURE_LENGTH],
				"detected_at": frappe.utils.now_datetime(),
				"attached_to_doctype": session.attached_to_doctype,
				"attached_to_name": session.attached_to_name,
			}
		)
		incident.flags.from_upload_scan = True
		# ignore-permissions: server-side scan result only; nobody may create an incident by hand.
		incident.insert(ignore_permissions=True)
		# The refused upload ends the request with an error, and Frappe then rolls back.
		# The incident must outlive that rollback.
		frappe.db.commit()
		return str(incident.name)


class UploadScanUnavailableError(frappe.ValidationError):
	http_status_code = 503


class InfectedUploadError(frappe.ValidationError):
	http_status_code = 422


class ScannedUploadService:
	"""Holds a panel upload in quarantine and saves it only after a clean scan."""

	def __init__(
		self,
		access_gateway: FrappeUploadAccessGateway,
		quarantine: QuarantineStore,
		scanner_factory: Callable[[], MalwareScanner],
		file_writer: FrappeAssembledFileWriter,
		incident_log: IncidentLog,
	) -> None:
		self._access_gateway = access_gateway
		self._quarantine = quarantine
		self._scanner_factory = scanner_factory
		self._file_writer = file_writer
		self._incident_log = incident_log

	def upload(
		self,
		*,
		file_name: str,
		content: bytes,
		is_private: bool = True,
		attached_to_doctype: str | None = None,
		attached_to_name: str | None = None,
	) -> CompletedUpload:
		session = self._authorized_session(
			file_name, content, is_private, attached_to_doctype, attached_to_name
		)
		token = self._quarantine.hold(content)
		try:
			verdict = self._scan(token)
			if verdict.outcome is ScanOutcome.INFECTED:
				self._quarantine.destroy(token)
				self._incident_log.record_infected(
					session=session,
					content_hash=hashlib.sha256(content).hexdigest(),
					file_size=len(content),
					signature=verdict.signature,
				)
				frappe.throw(
					frappe._(
						"The file contains a virus. It was deleted and a security record was opened.",
						context=TRANSLATION_CONTEXT,
					),
					InfectedUploadError,
				)
			return self._file_writer.write_file(session, self._quarantine.release(token))
		finally:
			self._quarantine.destroy(token)

	def _scan(self, token: str) -> ScanResult:
		try:
			verdict = self._scanner_factory().scan(self._quarantine.path_of(token))
		except Exception:
			# Fail closed: no answer is never a clean answer. The reason is not shown to the user.
			frappe.logger("platform_core.upload_scan").warning("UPLOAD_SCANNER_UNAVAILABLE")
			verdict = None
		if not isinstance(verdict, ScanResult) or not isinstance(verdict.outcome, ScanOutcome):
			self._quarantine.destroy(token)
			frappe.throw(
				frappe._(
					"The virus scanner did not answer, so the file was not saved. Try again later.",
					context=TRANSLATION_CONTEXT,
				),
				UploadScanUnavailableError,
			)
		return verdict

	def _authorized_session(
		self,
		file_name: str,
		content: bytes,
		is_private: bool,
		attached_to_doctype: str | None,
		attached_to_name: str | None,
	) -> UploadSession:
		gateway = self._access_gateway
		company_site = normalize_site_name(gateway.active_site())
		user = gateway.current_user()
		target_doctype = _clean_optional_name(attached_to_doctype)
		target_name = _clean_optional_name(attached_to_name)
		if target_doctype == "" or target_name == "" or bool(target_doctype) != bool(target_name):
			gateway.reject_input("Both target document type and target record name are required together.")
		gateway.authorize_upload(
			company_site=company_site,
			user=user,
			is_private=bool(is_private),
			attached_to_doctype=target_doctype,
			attached_to_name=target_name,
		)
		clean_name = _clean_file_name(file_name)
		if not clean_name:
			gateway.reject_input("The file name is not valid.")
		size_limit = gateway.max_file_size()
		if not isinstance(content, bytes) or not (1 <= len(content) <= size_limit):
			gateway.reject_input("Total file size must be between 1 and {0} bytes.", size_limit)
		gateway.verify_file_content(file_name=clean_name, content=content)
		return UploadSession(
			upload_id=uuid4().hex,
			company_site=company_site,
			owner=user,
			file_name=clean_name,
			chunk_count=1,
			total_size=len(content),
			is_private=bool(is_private),
			attached_to_doctype=target_doctype,
			attached_to_name=target_name,
			expires_at=0,
		)


def default_scanned_upload_service() -> ScannedUploadService:
	"""`ScannedUploadService` wired to the active site, its quarantine folder and its scanner."""
	return ScannedUploadService(
		access_gateway=FrappeUploadAccessGateway(),
		quarantine=QuarantineStore(),
		scanner_factory=configured_scanner,
		file_writer=FrappeAssembledFileWriter(),
		incident_log=FrappeIncidentLog(),
	)
