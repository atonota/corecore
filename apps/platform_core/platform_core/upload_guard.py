# SPDX-License-Identifier: MIT
"""G-48 and CC-188: verify the file type from its content before accepting or publishing a file.

Frappe checks only the extension of an uploaded file (`frappe/core/doctype/file/file.py`,
`validate_file_extension`) and derives `file_type` and `content_type` from `file_name` alone
(`set_file_type` and `save_file`). A program or an HTML/SVG document renamed to `image.png` or
`invoice.pdf` would bypass extension-only checks, and an image saved under another image extension
would record the wrong content type.

`FileContentVerifier` takes its allowed-types collaborator and content inspector through its
constructor. It inspects the uploaded bytes, rejects programs, active browser markup and mismatched
signatures, compares the detected content type against the permitted types, and records the
verified `file_type` and `content_type` on `File` before any bytes are written to disk.

CC-P240: after the type check, `UploadScreening` (`platform_core.upload_screening`) refuses an
archive over the site limits for unpacked size, member count or compression ratio. It reads only
the table of contents. Then it runs the virus scanner the site selected. No scanner selected means
no scan.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import struct
from collections.abc import Iterable
from dataclasses import dataclass

import frappe
from frappe import _

from platform_core import upload_screening

ZIP = (b"PK\x03\x04", b"PK\x05\x06")
OLE = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",)
# A password protected Office file is an OLE file. A renamed modern file is a ZIP.
OFFICE = ZIP + OLE

# Signatures at the start of the file, by lower case extension.
SIGNATURES = {
	"zip": ZIP,
	# Office Open XML and OpenDocument files are ZIP archives.
	"xlsx": OFFICE,
	"docx": OFFICE,
	"pptx": OFFICE,
	"ods": ZIP,
	"odt": ZIP,
	# Old Office files are OLE files. Word also saves RTF, Excel also saves XML.
	"xls": (*OFFICE, b"<?xml"),
	"doc": (*OFFICE, b"{\\rtf"),
}
# Phones and browsers often save an image under another image extension.
# Image tools read the bytes, so any image signature is accepted for any image name
# when the detected image type itself is permitted on the site.
IMAGE_EXTENSIONS = frozenset(("png", "jpg", "jpeg", "gif", "webp", "heic"))
TEXT_EXTENSIONS = frozenset(("csv", "txt", "xml"))
HEIC_BRANDS = frozenset((b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"))
DEFAULT_ALLOWED_FILE_TYPES: tuple[str, ...] = (
	"pdf",
	"jpg",
	"jpeg",
	"png",
	"webp",
	"gif",
	"heic",
	"csv",
	"txt",
	"xlsx",
	"xls",
	"ods",
	"docx",
	"doc",
	"odt",
	"pptx",
	"xml",
	"zip",
)
MEDIA_TYPES_BY_EXTENSION = {
	"pdf": "application/pdf",
	"png": "image/png",
	"jpg": "image/jpeg",
	"jpeg": "image/jpeg",
	"gif": "image/gif",
	"webp": "image/webp",
	"heic": "image/heic",
	"zip": "application/zip",
	"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
	"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	"pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
	"ods": "application/vnd.oasis.opendocument.spreadsheet",
	"odt": "application/vnd.oasis.opendocument.text",
	"xls": "application/vnd.ms-excel",
	"doc": "application/msword",
	"csv": "text/csv",
	"txt": "text/plain",
	"xml": "application/xml",
}
# Readers accept the PDF header within the first 1024 bytes (PDF 1.7, Annex H.3).
PDF_HEADER_WINDOW = 1024
MARKUP_HEADER_WINDOW = 2048
MARKUP_TAG_DELIMITERS = frozenset(b" \t\r\n>/")
PROGRAM_PREFIXES = (
	b"\x7fELF",  # Linux
	b"\xfe\xed\xfa\xce",  # macOS, 32 bit
	b"\xfe\xed\xfa\xcf",  # macOS, 64 bit
	b"\xce\xfa\xed\xfe",  # macOS, 32 bit, little endian
	b"\xcf\xfa\xed\xfe",  # macOS, 64 bit, little endian
	b"\xca\xfe\xba\xbe",  # macOS universal program
	b"#!",  # script with an interpreter line
)


@dataclass(frozen=True)
class VerifiedContentType:
	"""Canonical file type and media type determined after inspecting the file bytes."""

	file_type: str
	media_type: str
	extension: str


class ContentVerificationError(ValueError):
	"""Base error raised when uploaded content fails type verification."""


class ContentMismatchError(ContentVerificationError):
	"""Raised when the bytes are executable, active markup or do not match the file extension."""

	def __init__(self, reason: str):
		super().__init__(reason)
		self.reason = reason


class DisallowedContentTypeError(ContentVerificationError):
	"""Raised when the detected content type is outside the permitted types list."""

	def __init__(self, detected_type: str):
		super().__init__(detected_type)
		self.detected_type = detected_type


def _extension_of(file_name: str | None) -> str:
	return os.path.splitext(file_name or "")[1].lstrip(".").lower()


def _normalize_type_names(entries: Iterable[str]) -> frozenset[str]:
	return frozenset(
		cleaned
		for entry in entries
		if isinstance(entry, str) and (cleaned := entry.strip().lstrip(".").lower())
	)


class StaticAllowedFileTypes:
	"""Immutable permitted-types provider for isolated sandboxes and modular callers."""

	def __init__(self, allowed: Iterable[str]):
		self._allowed = _normalize_type_names(allowed)

	def allowed_types(self) -> frozenset[str]:
		return self._allowed


class SiteAllowedFileTypes:
	"""Permitted-types provider backed by the site's System Settings or the product defaults."""

	def __init__(
		self,
		settings_reader=None,
		default_types: Iterable[str] = DEFAULT_ALLOWED_FILE_TYPES,
	):
		self._settings_reader = settings_reader
		self._default_types = _normalize_type_names(default_types)

	def allowed_types(self) -> frozenset[str]:
		reader = self._settings_reader
		if reader is None:
			reader = getattr(frappe, "get_system_settings", None)
		configured = reader("allowed_file_extensions") if callable(reader) else None
		if isinstance(configured, str) and configured.strip():
			return _normalize_type_names(configured.splitlines())
		return self._default_types


def is_windows_program(content: bytes) -> bool:
	"""MZ alone also starts plain text, so the PE header it points to must exist too."""
	if not content.startswith(b"MZ") or len(content) < 0x40:
		return False
	offset = struct.unpack_from("<I", content, 0x3C)[0]
	return content[offset : offset + 4] == b"PE\0\0"


def _detect_image_type(content: bytes) -> VerifiedContentType | None:
	if content.startswith(b"\x89PNG\r\n\x1a\n"):
		return VerifiedContentType("PNG", "image/png", "png")
	if content.startswith(b"\xff\xd8\xff"):
		return VerifiedContentType("JPG", "image/jpeg", "jpg")
	if content.startswith((b"GIF87a", b"GIF89a")):
		return VerifiedContentType("GIF", "image/gif", "gif")
	if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
		return VerifiedContentType("WEBP", "image/webp", "webp")
	if len(content) >= 12 and content[4:8] == b"ftyp" and content[8:12] in HEIC_BRANDS:
		return VerifiedContentType("HEIC", "image/heic", "heic")
	return None


def is_image(content: bytes) -> bool:
	return _detect_image_type(content) is not None


def is_pdf(content: bytes) -> bool:
	"""The header may follow a short preamble, but no markup: an HTML page must not pass."""
	start = content[:PDF_HEADER_WINDOW].find(b"%PDF-")
	return start >= 0 and b"<" not in content[:start]


def is_active_markup(content: bytes) -> bool:
	"""Detect HTML, SVG or script markup even after an XML declaration or leading comments."""
	window = content[:MARKUP_HEADER_WINDOW].lstrip()
	if window.startswith(b"\xef\xbb\xbf"):
		window = window[3:].lstrip()
	while True:
		if window.startswith(b"<?"):
			closing = window.find(b"?>")
			if closing < 0:
				break
			window = window[closing + 2 :].lstrip()
		elif window.startswith(b"<!--"):
			closing = window.find(b"-->")
			if closing < 0:
				break
			window = window[closing + 3 :].lstrip()
		else:
			break
	head = window[:64].lower()
	if head.startswith(b"<!doctype html"):
		return True
	for tag in (b"<html", b"<svg", b"<script"):
		if head.startswith(tag) and (len(head) == len(tag) or head[len(tag)] in MARKUP_TAG_DELIMITERS):
			return True
	return False


def signature_matches(ext: str, content: bytes) -> bool | None:
	"""True or False for a type with a known signature, None for any other type."""
	if ext == "pdf":
		return is_pdf(content)
	if ext in IMAGE_EXTENSIONS:
		return is_image(content)
	if ext in SIGNATURES:
		return content.startswith(SIGNATURES[ext])
	return None


class FileContentInspector:
	"""Inspects raw bytes to identify the real file type and detect extension spoofing."""

	def detect_image(self, content: bytes) -> VerifiedContentType | None:
		return _detect_image_type(content)

	def problem(self, file_name: str, content: bytes) -> str | None:
		"""Return 'program', 'mismatch' or None when the bytes fit the file name."""
		if not content:
			return None
		if is_windows_program(content) or content.startswith(PROGRAM_PREFIXES):
			return "program"
		if is_active_markup(content):
			return "mismatch"
		ext = _extension_of(file_name)
		if signature_matches(ext, content) is False:
			return "mismatch"
		if ext and ext not in IMAGE_EXTENSIONS and self.detect_image(content) is not None:
			return "mismatch"
		if ext and ext != "pdf" and is_pdf(content):
			return "mismatch"
		if ext and ext not in SIGNATURES and content.startswith(OFFICE):
			return "mismatch"
		return None

	def inspect(self, file_name: str, content: bytes) -> VerifiedContentType:
		if not content:
			raise ContentMismatchError("empty")
		detected_problem = self.problem(file_name, content)
		if detected_problem is not None:
			raise ContentMismatchError(detected_problem)
		detected_image = self.detect_image(content)
		if detected_image is not None:
			return detected_image
		if is_pdf(content):
			return VerifiedContentType("PDF", "application/pdf", "pdf")
		ext = _extension_of(file_name)
		if not ext:
			raise ContentMismatchError("unrecognized")
		media_type = (
			MEDIA_TYPES_BY_EXTENSION.get(ext)
			or mimetypes.guess_type(file_name or "")[0]
			or "application/octet-stream"
		)
		return VerifiedContentType(ext.upper(), media_type, ext)


_DEFAULT_INSPECTOR = FileContentInspector()


def content_problem(file_name: str, content: bytes) -> str | None:
	"""Return 'program', 'mismatch' or None when the bytes fit the name."""
	return _DEFAULT_INSPECTOR.problem(file_name, content)


class FileContentVerifier:
	"""Compares inspected file content against permitted types before a file is accepted."""

	def __init__(
		self,
		allowed_types_source,
		inspector: FileContentInspector | None = None,
	):
		if allowed_types_source is None or not callable(getattr(allowed_types_source, "allowed_types", None)):
			raise TypeError("allowed_types_source must provide an allowed_types() method.")
		if inspector is None:
			inspector = FileContentInspector()
		elif not callable(getattr(inspector, "inspect", None)):
			raise TypeError("inspector must provide an inspect() method.")
		self._allowed_types_source = allowed_types_source
		self._inspector = inspector

	def verify(self, file_name: str, content: bytes) -> VerifiedContentType:
		verified = self._inspector.inspect(file_name, content)
		permitted = self._allowed_types_source.allowed_types()
		if not self._is_permitted(verified, permitted):
			raise DisallowedContentTypeError(verified.file_type)
		return verified

	@staticmethod
	def _is_permitted(verified: VerifiedContentType, permitted: frozenset[str]) -> bool:
		if not permitted:
			return False
		candidates = {
			verified.extension.lower(),
			verified.file_type.lower(),
			verified.media_type.lower(),
		}
		if verified.media_type == "image/jpeg":
			candidates.update(("jpg", "jpeg"))
		return bool(candidates & permitted)


class UploadContentGuard:
	"""Extension of File. It calls super(), so the extensions of other apps keep running."""

	def _content_verifier(self) -> FileContentVerifier:
		return FileContentVerifier(SiteAllowedFileTypes(), FileContentInspector())

	def _upload_screening(self) -> upload_screening.UploadScreening:
		return upload_screening.UploadScreening(
			upload_screening.SiteArchiveLimits(), upload_screening.SiteMalwareScanner()
		)

	def _screen_or_throw(self, raw_bytes: bytes) -> None:
		"""CC-P240: archive limits and the selected virus scanner, once for the same bytes."""
		digest = hashlib.sha256(raw_bytes).hexdigest()
		if getattr(self, "_screened_digest", None) == digest:
			return
		from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

		try:
			self._upload_screening().screen(self.file_name, raw_bytes)
		except upload_screening.ArchiveLimitError:
			frappe.throw(
				_("The archive is too large when unpacked or cannot be read."),
				exc=FileTypeNotAllowed,
			)
		except upload_screening.MalwareFoundError:
			frappe.throw(_("The virus scan found harmful content in the file."), exc=FileTypeNotAllowed)
		except upload_screening.ScannerUnavailableError:
			frappe.throw(
				_("The virus scan is not available. The file was not saved."),
				exc=frappe.ValidationError,
			)
		self._screened_digest = digest

	def _uploaded_bytes(self, content=None, *, decode: bool = False) -> bytes | None:
		raw = self.get("content") if content is None else content
		if not raw:
			return None
		if decode or getattr(self, "decode", False):
			from frappe.core.doctype.file.utils import decode_file_content

			raw = decode_file_content(raw)
		if isinstance(raw, str):
			raw = raw.encode("utf-8")
		return raw

	def _disk_bytes(self) -> bytes | None:
		full_path_getter = getattr(self, "get_full_path", None)
		if not callable(full_path_getter):
			return None
		full_path = full_path_getter()
		if not isinstance(full_path, str) or not os.path.isfile(full_path):
			return None
		with open(full_path, "rb") as handle:
			return handle.read()

	def _apply_verified_type(self, verified: VerifiedContentType) -> None:
		self.file_type = verified.file_type
		self.content_type = verified.media_type

	def _verify_or_throw(self, raw_bytes: bytes) -> VerifiedContentType:
		try:
			verified = self._content_verifier().verify(self.file_name, raw_bytes)
		except ContentMismatchError:
			from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

			# Like Frappe's own message, it names only the extension, not the name the user sent.
			ext = _extension_of(self.file_name).upper()
			frappe.throw(
				_("The content of the file does not match the {0} file type.").format(ext),
				exc=FileTypeNotAllowed,
			)
		except DisallowedContentTypeError as disallowed:
			from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

			frappe.throw(
				_("The {0} file type is not allowed.").format(disallowed.detected_type),
				exc=FileTypeNotAllowed,
			)
		self._screen_or_throw(raw_bytes)
		return verified

	def set_file_type(self):
		super().set_file_type()
		if self.is_folder or self.is_remote_file:
			return
		raw_bytes = self._uploaded_bytes()
		if not raw_bytes:
			return
		try:
			verified = _DEFAULT_INSPECTOR.inspect(self.file_name, raw_bytes)
		except ContentVerificationError:
			self.file_type = None
			self.content_type = None
			return
		self._apply_verified_type(verified)

	def validate_file_extension(self):
		super().validate_file_extension()
		if self.is_folder or self.is_remote_file or not frappe.request:
			return
		raw_bytes = self._uploaded_bytes()
		if not raw_bytes:
			return
		verified = self._verify_or_throw(raw_bytes)
		self._apply_verified_type(verified)

	def save_file(
		self,
		content: bytes | str | None = None,
		decode: bool = False,
		ignore_existing_file_check: bool = False,
		overwrite: bool = False,
	):
		raw_bytes = self._uploaded_bytes(content=content, decode=decode)
		file_url = self.get("file_url") or ""
		is_remote = (
			str(file_url).startswith(("http://", "https://", "/api/method/"))
			if content is not None
			else bool(self.is_remote_file)
		)
		verified: VerifiedContentType | None = None
		if not self.is_folder and not is_remote and raw_bytes:
			if frappe.request:
				verified = self._verify_or_throw(raw_bytes)
			else:
				try:
					verified = _DEFAULT_INSPECTOR.inspect(self.file_name, raw_bytes)
				except ContentVerificationError:
					verified = None
		if verified is not None:
			self._apply_verified_type(verified)
		saved = super().save_file(
			content=content,
			decode=decode,
			ignore_existing_file_check=ignore_existing_file_check,
			overwrite=overwrite,
		)
		if verified is not None:
			self._apply_verified_type(verified)
		return saved

	def validate(self):
		if (
			not self.is_folder
			and not self.is_remote_file
			and frappe.request
			and not self.get("is_private")
			and callable(getattr(self, "is_new", None))
			and not self.is_new()
			and callable(getattr(self, "has_value_changed", None))
			and self.has_value_changed("is_private")
		):
			raw_bytes = self._uploaded_bytes() or self._disk_bytes()
			if raw_bytes:
				verified = self._verify_or_throw(raw_bytes)
				self._apply_verified_type(verified)
		parent_validate = getattr(super(), "validate", None)
		return parent_validate() if parent_validate else None
