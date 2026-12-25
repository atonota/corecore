# SPDX-License-Identifier: MIT
"""G-48: an uploaded file whose bytes do not match its name is refused (AJA-38).

Frappe checks only the extension of an uploaded file. These tests load the content guard with a
fake Frappe, so they run without a site. The real upload path is tested in
`platform_core/tests/test_upload_security.py`.
"""

import ast
import base64
import importlib
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
HOOKS = APP / "platform_core" / "hooks.py"
GUARD = "platform_core.upload_guard.UploadContentGuard"


class FakeValidationError(Exception):
    pass


class FakeFileTypeError(FakeValidationError):
    pass


def windows_program() -> bytes:
    """The smallest header that Windows reads as a program: MZ, then a pointer to "PE\\0\\0"."""
    header = bytearray(b"MZ" + bytes(0x3E))
    header[0x3C:0x40] = struct.pack("<I", 0x40)
    return bytes(header) + b"PE\0\0" + bytes(16)


PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(16)
JPEG = b"\xff\xd8\xff\xe0" + bytes(16)
GIF = b"GIF89a" + bytes(16)
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + bytes(8)
HEIC = b"\x00\x00\x00\x18ftypheic" + bytes(12)
MP4 = b"\x00\x00\x00\x18ftypisom" + bytes(12)
RTF = b"{\\rtf1\\ansi Hello}"
SPREADSHEET_XML = b'<?xml version="1.0"?><Workbook/>'
ZIP = b"PK\x03\x04" + bytes(26)
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16)
ELF = b"\x7fELF\x02\x01\x01" + bytes(9)
MACH_O = b"\xcf\xfa\xed\xfe" + bytes(12)
SCRIPT = b"#!/bin/sh\necho x\n"
HTML = b"<html><script>alert(1)</script></html>"


class UploadGuardTests(unittest.TestCase):
    def setUp(self):
        self.messages = []

        def throw(message, exc=FakeValidationError):
            self.messages.append(message)
            raise exc(message)

        self.frappe = SimpleNamespace(
            _=lambda text: text,
            throw=throw,
            request=object(),
            ValidationError=FakeValidationError,
        )
        modules = {
            "frappe": self.frappe,
            "frappe.core.doctype.file.exceptions": SimpleNamespace(FileTypeNotAllowed=FakeFileTypeError),
            "frappe.core": SimpleNamespace(),
            "frappe.core.doctype": SimpleNamespace(),
            "frappe.core.doctype.file": SimpleNamespace(),
            "frappe.core.doctype.file.utils": SimpleNamespace(
                decode_file_content=lambda content: base64.b64decode(
                    content.split(",")[-1] if isinstance(content, str) else content.split(b",")[-1]
                )
            ),
        }
        stack = [patch.object(sys, "path", [str(APP), *sys.path]), patch.dict(sys.modules, modules)]
        for patcher in stack:
            patcher.start()
            self.addCleanup(patcher.stop)
        sys.modules.pop("platform_core.upload_guard", None)
        self.guard = importlib.import_module("platform_core.upload_guard")

    # The pure check.

    def test_program_is_refused_under_any_name(self):
        for content in (windows_program(), ELF, MACH_O, SCRIPT):
            for name in ("report.pdf", "notes.txt", "table.csv", "invoice.xml", "photo.jpg"):
                with self.subTest(name=name, content=content[:4]):
                    self.assertEqual(self.guard.content_problem(name, content), "program")

    def test_signature_must_match_the_extension(self):
        cases = {
            "pdf": PDF,
            "png": PNG,
            "jpg": JPEG,
            "jpeg": JPEG,
            "gif": GIF,
            "webp": WEBP,
            "heic": HEIC,
            "zip": ZIP,
            "xlsx": ZIP,
            "docx": ZIP,
            "pptx": ZIP,
            "ods": ZIP,
            "odt": ZIP,
            "xls": OLE,
            "doc": OLE,
        }
        for ext, good in cases.items():
            with self.subTest(ext=ext):
                self.assertIsNone(self.guard.content_problem(f"file.{ext.upper()}", good))
                self.assertEqual(self.guard.content_problem(f"file.{ext}", HTML), "mismatch")

    def test_encrypted_and_renamed_office_files_pass(self):
        # A password protected xlsx or docx is an OLE file. A renamed modern file is a ZIP.
        for name in ("a.xlsx", "a.docx", "a.pptx", "a.xls", "a.doc"):
            with self.subTest(name=name):
                self.assertIsNone(self.guard.content_problem(name, OLE))
                self.assertIsNone(self.guard.content_problem(name, ZIP))
        self.assertIsNone(self.guard.content_problem("a.doc", RTF))
        self.assertIsNone(self.guard.content_problem("a.xls", SPREADSHEET_XML))
        self.assertEqual(self.guard.content_problem("a.xls", HTML), "mismatch")
        self.assertEqual(self.guard.content_problem("a.xlsx", RTF), "mismatch")

    def test_any_image_signature_passes_for_an_image_name(self):
        for name in ("a.jpg", "a.jpeg", "a.png", "a.gif", "a.webp", "a.heic"):
            for content in (PNG, JPEG, GIF, WEBP, HEIC):
                with self.subTest(name=name, content=content[:4]):
                    self.assertIsNone(self.guard.content_problem(name, content))
            self.assertEqual(self.guard.content_problem(name, MP4), "mismatch")

    def test_markup_before_the_pdf_header_is_refused(self):
        polyglot = b"<html><script>alert(1)</script>" + b" " * 100 + PDF
        self.assertEqual(self.guard.content_problem("a.pdf", polyglot), "mismatch")

    def test_short_and_odd_windows_headers_are_not_programs(self):
        out_of_range = bytearray(b"MZ" + bytes(0x50))
        out_of_range[0x3C:0x40] = struct.pack("<I", 0xFFFFFF)
        self.assertIsNone(self.guard.content_problem("a.txt", bytes(out_of_range)))
        self.assertIsNone(self.guard.content_problem("a.txt", b"MZ" + bytes(0x3E)))
        self.assertIsNone(self.guard.content_problem("a.txt", b"M"))

    def test_pdf_header_may_follow_a_short_preamble(self):
        # Readers accept the header within the first 1024 bytes (PDF 1.7, Annex H.3).
        self.assertIsNone(self.guard.content_problem("a.pdf", b"\r\n" * 10 + PDF))
        self.assertEqual(self.guard.content_problem("a.pdf", b" " * 1100 + PDF), "mismatch")

    def test_text_files_keep_any_text(self):
        for name in ("a.csv", "a.txt", "a.xml", "no-extension"):
            with self.subTest(name=name):
                self.assertIsNone(self.guard.content_problem(name, b"MZ Holding;12;TRY\n"))
                self.assertIsNone(self.guard.content_problem(name, b"<?xml version='1.0'?><a/>"))

    def test_empty_content_is_left_to_frappe(self):
        self.assertIsNone(self.guard.content_problem("a.pdf", b""))

    # The File extension class.

    def make_file(self, frappe_refuses=False, **values):
        calls = []

        class Base:
            def validate_file_extension(self):
                calls.append("frappe")
                if frappe_refuses:
                    raise FakeFileTypeError("frappe")

            def get(self, key, default=None):
                return getattr(self, key, default)

        cls = type("File", (self.guard.UploadContentGuard, Base), {})
        doc = cls()
        doc.is_folder = 0
        doc.is_remote_file = False
        doc.decode = False
        for field, field_value in values.items():
            setattr(doc, field, field_value)
        return doc, calls

    def test_upload_with_wrong_bytes_is_refused_after_frappe_check(self):
        doc, calls = self.make_file(file_name="invoice.pdf", content=windows_program())
        with self.assertRaises(FakeFileTypeError):
            doc.validate_file_extension()
        self.assertEqual(calls, ["frappe"])
        self.assertIn("PDF", self.messages[0])
        self.assertNotIn("invoice", self.messages[0])

    def test_base64_upload_is_decoded_before_the_check(self):
        payload = "data:application/pdf;base64," + base64.b64encode(HTML).decode()
        doc, _calls = self.make_file(file_name="a.pdf", content=payload, decode=True)
        with self.assertRaises(FakeFileTypeError):
            doc.validate_file_extension()
        payload = base64.b64encode(PDF).decode()
        doc, _calls = self.make_file(file_name="a.pdf", content=payload, decode=True)
        doc.validate_file_extension()

    def test_matching_upload_and_text_string_pass(self):
        doc, calls = self.make_file(file_name="a.pdf", content=PDF)
        doc.validate_file_extension()
        doc, _calls = self.make_file(file_name="a.csv", content="name;total\n")
        doc.validate_file_extension()
        self.assertEqual(calls, ["frappe"])

    def test_code_without_request_folder_and_remote_file_are_skipped(self):
        # Frappe skips its own extension check for these too (file.py validate_file_extension).
        for values in ({"is_folder": 1}, {"is_remote_file": True}):
            with self.subTest(values=values):
                doc, _calls = self.make_file(file_name="a.pdf", content=ELF, **values)
                doc.validate_file_extension()
        self.frappe.request = None
        doc, _calls = self.make_file(file_name="a.pdf", content=ELF)
        doc.validate_file_extension()

    def test_frappe_refusal_stops_before_the_content_check(self):
        doc, _calls = self.make_file(frappe_refuses=True, file_name="a.exe", content=ELF)
        with self.assertRaises(FakeFileTypeError):
            doc.validate_file_extension()
        self.assertEqual(self.messages, [])


class HookRegistrationTests(unittest.TestCase):
    def test_file_extension_list_keeps_the_report_gate_and_adds_the_guard(self):
        tree = ast.parse(HOOKS.read_text())
        assigned = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "extend_doctype_class" for t in node.targets)
        ]
        self.assertEqual(len(assigned), 1)
        classes = ast.literal_eval(assigned[0])["File"]
        # CC-197 adds the storage selection after the guard. The guard still runs before it.
        self.assertEqual(
            classes,
            [
                "platform_core.access.reports.GuardedFile",
                GUARD,
                "platform_core.file_storage.TenantStorageFile",
            ],
        )


if __name__ == "__main__":
    unittest.main()
