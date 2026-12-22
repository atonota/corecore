# SPDX-License-Identifier: MIT
"""G-48: refuse an uploaded file whose bytes do not match its name (AJA-38).

Frappe checks only the extension of an uploaded file
(`frappe/core/doctype/file/file.py`, `validate_file_extension`). A program renamed to
`invoice.pdf` passes that check. This extension of File reads the first bytes before Frappe
writes the file to disk (`before_insert` calls `validate_file_extension` before `save_file`).

Two rules apply:

1. A program is refused under any name. Windows, Linux and macOS programs and scripts with a
   `#!` line count as programs.
2. A file with a known binary type must start with the signature of that type. For example a
   `.pdf` file must hold the PDF header. Text types such as `.csv`, `.txt` and `.xml` have no
   signature, so only the first rule applies to them.

The guard follows Frappe's own extension check: it runs only while a web request is active,
and it skips folders and remote files. Files written in a background job are not checked.
"""

from __future__ import annotations

import os
import struct

import frappe
from frappe import _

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
# Image tools read the bytes, so any image signature is accepted for any image name.
IMAGE_EXTENSIONS = frozenset(("png", "jpg", "jpeg", "gif", "webp", "heic"))
HEIC_BRANDS = frozenset((b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"))
# Readers accept the PDF header within the first 1024 bytes (PDF 1.7, Annex H.3).
PDF_HEADER_WINDOW = 1024
PROGRAM_PREFIXES = (
	b"\x7fELF",  # Linux
	b"\xfe\xed\xfa\xce",  # macOS, 32 bit
	b"\xfe\xed\xfa\xcf",  # macOS, 64 bit
	b"\xce\xfa\xed\xfe",  # macOS, 32 bit, little endian
	b"\xcf\xfa\xed\xfe",  # macOS, 64 bit, little endian
	b"\xca\xfe\xba\xbe",  # macOS universal program
	b"#!",  # script with an interpreter line
)


def is_windows_program(content: bytes) -> bool:
	"""MZ alone also starts plain text, so the PE header it points to must exist too."""
	if not content.startswith(b"MZ") or len(content) < 0x40:
		return False
	offset = struct.unpack_from("<I", content, 0x3C)[0]
	return content[offset : offset + 4] == b"PE\0\0"


def is_image(content: bytes) -> bool:
	return (
		content.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
		or (content[:4] == b"RIFF" and content[8:12] == b"WEBP")
		or (content[4:8] == b"ftyp" and content[8:12] in HEIC_BRANDS)
	)


def is_pdf(content: bytes) -> bool:
	"""The header may follow a short preamble, but no markup: an HTML page must not pass."""
	start = content[:PDF_HEADER_WINDOW].find(b"%PDF-")
	return start >= 0 and b"<" not in content[:start]


def signature_matches(ext: str, content: bytes) -> bool | None:
	"""True or False for a type with a known signature, None for any other type."""
	if ext == "pdf":
		return is_pdf(content)
	if ext in IMAGE_EXTENSIONS:
		return is_image(content)
	if ext in SIGNATURES:
		return content.startswith(SIGNATURES[ext])
	return None


def content_problem(file_name: str, content: bytes) -> str | None:
	"""Return "program", "mismatch" or None when the bytes fit the name."""
	if not content:
		return None
	if is_windows_program(content) or content.startswith(PROGRAM_PREFIXES):
		return "program"
	ext = os.path.splitext(file_name or "")[1].lstrip(".").lower()
	if signature_matches(ext, content) is False:
		return "mismatch"
	return None


class UploadContentGuard:
	"""Extension of File. It calls super(), so the extensions of other apps keep running."""

	def validate_file_extension(self):
		super().validate_file_extension()
		if self.is_folder or self.is_remote_file or not frappe.request:
			return
		content = self.get("content")
		if not content:
			return
		if getattr(self, "decode", False):
			from frappe.core.doctype.file.utils import decode_file_content

			content = decode_file_content(content)
		if isinstance(content, str):
			content = content.encode("utf-8")
		if content_problem(self.file_name, content):
			from frappe.core.doctype.file.exceptions import FileTypeNotAllowed

			# Like Frappe's own message, it names only the extension, not the name the user sent.
			ext = os.path.splitext(self.file_name or "")[1].lstrip(".").upper()
			frappe.throw(
				_("The content of the file does not match the {0} file type.").format(ext),
				exc=FileTypeNotAllowed,
			)
