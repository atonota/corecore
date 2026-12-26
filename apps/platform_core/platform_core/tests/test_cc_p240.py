# SPDX-License-Identifier: MIT
"""CC-P240: check archives by their unpacked size and scan uploads with a virus scanner.

Expected behaviour comes from task CC-P240:

- CC-P240-A: a ZIP that grows very large when unpacked is uploaded. The server refuses it.
- CC-P240-B: the fake scanner finds the file harmful. The file is not stored.
- CC-P240-C: a normal xlsx file is uploaded. The file is stored.

The limits come from the site configuration. Only the table of contents of an archive is read.
No scanner selected keeps the behaviour from before CC-P240. Each case opens its own "cc-p240"
trial area (the CC-188 area: its own folders, record table and allowed types) and uses only made-up
sample data. A fake scanner stands in for a real one. No real scanner is called.
"""

from __future__ import annotations

import io
import sys
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import platform_core
from platform_core.tests.test_cc_188 import REAL_FRAPPE, CC188TrialArea

FAKE_SCANNER_NAME = "cc_p240_fake"
FAKE_SCANNER_PATH = "platform_core.tests.test_cc_p240.FakeMalwareScanner"
# A made-up marker that the fake scanner treats as harmful. It is not real malware.
FAKE_THREAT_MARKER = b"CC-P240-FAKE-THREAT-MARKER"


class FakeMalwareScanner:
	"""Test stand-in for a virus scanner. It records each call and flags the made-up marker.

	The class extends `MalwareScanner` once the product module is loaded in the trial area.
	"""

	calls: list[tuple[str, int]] = []  # noqa: RUF012 - shared record of the trial
	fail_with: Exception | None = None
	# A value other than True or False here makes the fake answer with a malformed verdict.
	verdict_clean: object = None


def _fake_scanner_class(screening_module):
	class Fake(screening_module.MalwareScanner):
		def scan(self, file_name, content):
			FakeMalwareScanner.calls.append((file_name, len(content)))
			if FakeMalwareScanner.fail_with is not None:
				raise FakeMalwareScanner.fail_with
			if FakeMalwareScanner.verdict_clean is not None:
				return screening_module.ScanVerdict(clean=FakeMalwareScanner.verdict_clean)
			if FAKE_THREAT_MARKER in content:
				return screening_module.ScanVerdict(clean=False, threat="CC-P240.Fake.Sample")
			return screening_module.ScanVerdict(clean=True)

	return Fake


def zip_bytes(members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w", compression=compression, compresslevel=9) as archive:
		for name, body in members.items():
			archive.writestr(name, body)
	return buffer.getvalue()


def sample_xlsx() -> bytes:
	"""A small, valid xlsx workbook with one sheet and made-up values."""
	return zip_bytes(
		{
			"[Content_Types].xml": (
				b'<?xml version="1.0" encoding="UTF-8"?>'
				b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
				b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
				b'<Default Extension="xml" ContentType="application/xml"/>'
				b'<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
				b'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
				b"</Types>"
			),
			"_rels/.rels": (
				b'<?xml version="1.0" encoding="UTF-8"?>'
				b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
				b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
				b"</Relationships>"
			),
			"xl/workbook.xml": (
				b'<?xml version="1.0" encoding="UTF-8"?>'
				b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
				b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
				b'<sheets><sheet name="Sample" sheetId="1" r:id="rId1"/></sheets></workbook>'
			),
			"xl/_rels/workbook.xml.rels": (
				b'<?xml version="1.0" encoding="UTF-8"?>'
				b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
				b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
				b"</Relationships>"
			),
			"xl/worksheets/sheet1.xml": (
				b'<?xml version="1.0" encoding="UTF-8"?>'
				b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
				b'<row r="1"><c r="A1" t="inlineStr"><is><t>Sample item</t></is></c><c r="B1"><v>42</v></c></row>'
				b"</sheetData></worksheet>"
			),
		}
	)


class CCP240TrialArea(CC188TrialArea):
	"""One isolated cc-p240 trial area with its own site configuration and registered scanners."""

	def __init__(self, label: str, allowed: tuple[str, ...], conf: dict | None = None):
		super().__init__(f"p240-{label}", allowed)
		self.conf = dict(conf or {})

	def __enter__(self) -> CCP240TrialArea:
		if not REAL_FRAPPE:
			# Load the product modules again inside the area, so they see this area's stand-in
			# Frappe. `from platform_core import ...` reuses the package attribute, so it goes too.
			self._stack.enter_context(patch.dict(sys.modules))
			self._stack.enter_context(patch.dict(platform_core.__dict__))
			sys.modules.pop("platform_core.upload_screening", None)
			platform_core.__dict__.pop("upload_screening", None)
		super().__enter__()
		self.screening = self.upload_guard.upload_screening
		self.scanner_class = _fake_scanner_class(self.screening)
		scanners = {FAKE_SCANNER_NAME: [FAKE_SCANNER_PATH]}
		loaded = {FAKE_SCANNER_PATH: self.scanner_class}
		frappe_module = self.screening.frappe
		other_hooks = getattr(frappe_module, "get_hooks", None)

		def get_hooks(hook=None, *args, **kwargs):
			if hook == self.screening.SCANNER_HOOK:
				return scanners
			if other_hooks is not None:
				return other_hooks(hook, *args, **kwargs)
			return {} if hook is None else []

		other_get_attr = getattr(frappe_module, "get_attr", None)

		def get_attr(path):
			if path in loaded:
				return loaded[path]
			if other_get_attr is None:
				raise AttributeError(path)
			return other_get_attr(path)

		site_conf = dict(getattr(frappe_module, "conf", None) or {})
		site_conf.update(self.conf)
		self._stack.enter_context(patch.object(frappe_module, "conf", site_conf, create=True))
		self._stack.enter_context(patch.object(frappe_module, "get_hooks", get_hooks, create=True))
		self._stack.enter_context(patch.object(frappe_module, "get_attr", get_attr, create=True))
		FakeMalwareScanner.calls = []
		FakeMalwareScanner.fail_with = None
		FakeMalwareScanner.verdict_clean = None
		return self

	def assert_nothing_stored(self, case: unittest.TestCase) -> None:
		case.assertEqual(self.published_files(), [])
		case.assertEqual(self.stored_private_files(), [])
		case.assertEqual(self.stored_rows, [])
		case.assertNotIn("wrote_file", self.events)


class TestCCP240ArchiveLimitsAndScan(unittest.TestCase):
	def test_cc_p240_a_zip_that_grows_too_large_is_refused(self):
		"""CC-P240-A: an archive over the unpacked size, ratio or entry limit is refused."""
		bomb = zip_bytes({"zeros.bin": bytes(8 * 1024 * 1024)})
		many = zip_bytes({f"note-{index}.txt": b"x" for index in range(40)})
		cases = (
			# Over the configured unpacked size. The ratio limit is high, so only size counts.
			("size", bomb, {"max_uncompressed_bytes": 1024 * 1024, "max_ratio": 1_000_000}),
			# Over the default ratio of 100. No setting at all.
			("ratio-default", bomb, None),
			# Over the configured entry count.
			("entries", many, {"max_entries": 10}),
		)
		for label, payload, limits in cases:
			conf = {} if limits is None else {"upload_archive_limits": limits}
			with self.subTest(case=label), CCP240TrialArea(f"a-{label}", ("zip",), conf) as area:
				with self.assertRaises(area.file_type_error):
					area.upload("sample-archive.zip", payload)
				area.assert_nothing_stored(self)

		# The same archive passes when the site setting allows it, so the limits come from it.
		generous = {"max_uncompressed_bytes": 16 * 1024 * 1024, "max_ratio": 1_000_000}
		with CCP240TrialArea("a-allowed", ("zip",), {"upload_archive_limits": generous}) as area:
			stored = area.upload("sample-archive.zip", bomb)
			self.assertEqual(stored.file_type, "ZIP")
			self.assertEqual(len(area.stored_rows), 1)

	def test_small_archive_of_repeated_text_passes_the_ratio_limit(self):
		"""The ratio limit applies only above its minimum unpacked size, so small files pass."""
		rows = zip_bytes({"sample-rows.csv": b"sample,row,0\n" * 30_000})
		self.assertGreater(len(b"sample,row,0\n" * 30_000), 100 * len(rows))
		with CCP240TrialArea("a-small-ratio", ("zip",)) as area:
			stored = area.upload("sample-rows.zip", rows)
			self.assertEqual(stored.file_type, "ZIP")
			self.assertEqual(len(area.stored_rows), 1)

	def test_cc_p240_a_only_the_table_of_contents_is_read(self):
		"""The archive check never opens or unpacks a member."""
		bomb = zip_bytes({"zeros.bin": bytes(4 * 1024 * 1024)})
		with CCP240TrialArea("a-no-unpack", ("zip",)) as area:
			with (
				patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("member opened")),
				patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError("member unpacked")),
				patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError("unpacked")),
			):
				with self.assertRaises(area.file_type_error):
					area.upload("sample-archive.zip", bomb)
			area.assert_nothing_stored(self)

	def test_cc_p240_b_file_the_fake_scanner_flags_is_not_stored(self):
		"""CC-P240-B: the fake scanner finds the file harmful, so nothing is stored."""
		harmful = b"Made-up sample notes.\n" + FAKE_THREAT_MARKER + b"\n"
		conf = {"upload_malware_scanner": FAKE_SCANNER_NAME}
		with CCP240TrialArea("b-flagged", ("txt",), conf) as area:
			with self.assertRaises(area.file_type_error):
				area.upload("sample-notes.txt", harmful)
			self.assertEqual(FakeMalwareScanner.calls[0], ("sample-notes.txt", len(harmful)))
			area.assert_nothing_stored(self)

		# A harmful part inside a workbook is refused too. It is stored without compression,
		# so the simple fake scanner can see the marker. A real scanner unpacks on its own side.
		conf = {"upload_malware_scanner": {"backend": FAKE_SCANNER_NAME, "mode": "sample"}}
		workbook = zip_bytes({"xl/notes.txt": FAKE_THREAT_MARKER}, compression=zipfile.ZIP_STORED)
		with CCP240TrialArea("b-flagged-xlsx", ("xlsx",), conf) as area:
			with self.assertRaises(area.file_type_error):
				area.upload("sample-book.xlsx", workbook)
			area.assert_nothing_stored(self)

	def test_selected_scanner_that_cannot_answer_refuses_the_upload(self):
		"""A selected scanner that is missing or fails never lets an unscanned file through."""
		cases = (
			("unregistered", {"upload_malware_scanner": "not-registered"}, None),
			("failing", {"upload_malware_scanner": FAKE_SCANNER_NAME}, ConnectionError("offline")),
			("misconfigured", {"upload_malware_scanner": {"no_backend": True}}, None),
			("unreadable-verdict", {"upload_malware_scanner": FAKE_SCANNER_NAME}, "no"),
		)
		for label, conf, failure in cases:
			with self.subTest(case=label), CCP240TrialArea(f"b-{label}", ("txt",), conf) as area:
				FakeMalwareScanner.fail_with = failure if isinstance(failure, Exception) else None
				FakeMalwareScanner.verdict_clean = failure if isinstance(failure, str) else None
				with self.assertRaises(area.screening.frappe.ValidationError):
					area.upload("sample-notes.txt", b"Made-up clean notes.\n")
				area.assert_nothing_stored(self)

	def test_cc_p240_c_normal_xlsx_is_stored(self):
		"""CC-P240-C: a normal xlsx passes the archive check and a clean scan, then is stored."""
		workbook = sample_xlsx()
		with CCP240TrialArea("c-scanned", ("xlsx",), {"upload_malware_scanner": FAKE_SCANNER_NAME}) as area:
			stored = area.upload("sample-book.xlsx", workbook)
			self.assertEqual(stored.file_type, "XLSX")
			self.assertEqual(len(area.stored_rows), 1)
			self.assertEqual(len(area.published_files()), 1)
			# The scan runs once per upload, before the bytes are written.
			self.assertEqual(FakeMalwareScanner.calls, [("sample-book.xlsx", len(workbook))])

		# No scanner selected: the behaviour before CC-P240 continues and the file is stored.
		with CCP240TrialArea("c-no-scanner", ("xlsx",)) as area:
			stored = area.upload("sample-book.xlsx", workbook, is_private=1)
			self.assertEqual(stored.file_type, "XLSX")
			self.assertEqual(len(area.stored_private_files()), 1)
			self.assertEqual(FakeMalwareScanner.calls, [])

	def test_screening_takes_its_sources_from_the_constructor(self):
		with CCP240TrialArea("oop-contract", ("zip",)) as area:
			screening = area.screening
			with self.assertRaises(TypeError):
				screening.UploadScreening(None, SimpleNamespace(scanner=lambda: None))
			with self.assertRaises(TypeError):
				screening.UploadScreening(SimpleNamespace(limits=screening.ArchiveLimits), object())
			tight = SimpleNamespace(limits=lambda: screening.ArchiveLimits(max_entries=1))
			service = screening.UploadScreening(tight, SimpleNamespace(scanner=lambda: None))
			with self.assertRaises(screening.ArchiveLimitError) as caught:
				service.screen("two.zip", zip_bytes({"a.txt": b"a", "b.txt": b"b"}))
			self.assertEqual(caught.exception.reason, "entries")
			# Invalid setting values fall back to the product defaults.
			reader = screening.SiteArchiveLimits(
				lambda: {"upload_archive_limits": {"max_entries": -1, "max_ratio": "high"}}
			)
			self.assertEqual(reader.limits(), screening.ArchiveLimits())


if __name__ == "__main__":
	unittest.main()
