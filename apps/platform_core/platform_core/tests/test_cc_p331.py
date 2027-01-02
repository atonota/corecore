# SPDX-License-Identifier: MIT
"""CC-P331: a table file in an old text encoding is detected and repaired before the preview.

Expected behaviour comes from task CC-P331 and `contracts/platform_core-table-import.openapi.yaml`:

- CC-P331-A: a Turkish file saved as Windows-1254 is sent as bytes. The preview shows `Ş` and `ğ`.
- CC-P331-B: a file holds `Ä°stanbul`. The preview suggests `İstanbul` and lists the change.
- CC-P331-C: the language column holds `iw`. The value `he` is suggested.

The tests call the endpoint `platform_core.api.table_import.preview_table`, as a client does. The
site is a stand-in: the document type, its fields, the permission answer and the database are local
test objects. Each case has its own user, file and database stand-in. The preview never writes.
"""

# Turkish test data holds the dotless i letter on purpose.
# ruff: noqa: RUF001

import base64
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from platform_core.api import table_import as table_import_api
from platform_core.shell import table_import
from platform_core.shell.table_text import (
	LanguageTagRepair,
	MojibakeRepair,
	TextEncodingDetector,
)

DOCTYPE = "CCP331 Contact"
MISSING = object()


class Field(SimpleNamespace):
	def __init__(self, fieldname, label, fieldtype="Data", reqd=0, options=None):
		super().__init__(
			fieldname=fieldname,
			label=label,
			fieldtype=fieldtype,
			reqd=reqd,
			permlevel=0,
			options=options,
			read_only=0,
		)

	def get(self, key, default=None):
		return getattr(self, key, default)


class Meta:
	def __init__(self, fields):
		self.fields = fields

	def writable_fieldnames(self, meta, user):
		"""Stand-in for the shared field source `shell.metadata.user_writable_fieldnames` (CC-P756)."""
		return {field.fieldname for field in meta.fields}


def contact_meta():
	return Meta(
		[
			Field("contact_code", "Code", reqd=1),
			Field("full_name", "Name"),
			Field("city", "City"),
			# Frappe keeps languages in the "Language" document type. Its names are BCP 47 tags.
			Field("language", "Language", fieldtype="Link", options="Language"),
		]
	)


def set_local(test, name, new_state):
	previous = getattr(frappe.local, name, MISSING)
	setattr(frappe.local, name, new_state)
	if previous is MISSING:
		test.addCleanup(delattr, frappe.local, name)
	else:
		test.addCleanup(setattr, frappe.local, name, previous)


class SiteStandIn:
	"""One isolated site for one test: its own user, database, meta and permission answer."""

	def __init__(self, test, user, may_create=True):
		self.meta = contact_meta()
		self.db = MagicMock(name="db")
		self.db.exists.side_effect = lambda doctype, name=None, *args, **kwargs: (
			doctype == "DocType" and name == DOCTYPE
		)
		self.has_permission = MagicMock(return_value=may_create)
		self.get_doc = MagicMock(side_effect=AssertionError("The preview must not build a document."))
		self.new_doc = MagicMock(side_effect=AssertionError("The preview must not build a document."))
		stack = ExitStack()
		test.addCleanup(stack.close)
		set_local(test, "session", frappe._dict(user=user))
		set_local(test, "db", self.db)
		set_local(test, "lang", "tr")
		set_local(test, "flags", frappe._dict())
		set_local(test, "message_log", [])
		stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
		stack.enter_context(patch.object(frappe, "get_meta", return_value=self.meta))
		stack.enter_context(
			patch.object(table_import, "user_writable_fieldnames", self.meta.writable_fieldnames)
		)
		stack.enter_context(patch.object(frappe, "has_permission", self.has_permission))
		stack.enter_context(patch.object(frappe, "get_doc", self.get_doc))
		stack.enter_context(patch.object(frappe, "new_doc", self.new_doc))
		plain = MagicMock(side_effect=lambda text, *args, **kwargs: text)
		stack.enter_context(patch.object(table_import, "_", plain))
		stack.enter_context(patch.object(table_import_api, "_", plain))

	def assert_nothing_written(self, test):
		test.assertEqual(self.get_doc.call_count, 0)
		test.assertEqual(self.new_doc.call_count, 0)
		calls = [name for name, _args, _kwargs in self.db.mock_calls]
		test.assertEqual(set(calls), {"exists"})


def as_base64(file_bytes: bytes) -> str:
	return base64.b64encode(file_bytes).decode("ascii")


class TestCCP331Acceptance(unittest.TestCase):
	def test_cc_p331_a_windows_1254_file_shows_turkish_letters(self):
		site = SiteStandIn(self, "ccp331.kodlama@example.test")
		text = "Code;Name;City\nK-001;Şule Doğan;Muğla\nK-002;Ağah Şen;Şanlıurfa\n"
		file_bytes = text.encode("cp1254")
		# The bytes are not UTF-8, so a reader that assumes UTF-8 would fail.
		with self.assertRaises(UnicodeDecodeError):
			file_bytes.decode("utf-8")

		preview = table_import_api.preview_table(DOCTYPE, content_base64=as_base64(file_bytes))

		self.assertEqual(preview["errors"], [])
		self.assertTrue(preview["valid"])
		self.assertEqual(preview["encoding"]["name"], "windows-1254")
		self.assertTrue(preview["encoding"]["certain"])
		self.assertEqual(
			[row["values"] for row in preview["rows"]],
			[
				{"contact_code": "K-001", "full_name": "Şule Doğan", "city": "Muğla"},
				{"contact_code": "K-002", "full_name": "Ağah Şen", "city": "Şanlıurfa"},
			],
		)
		self.assertEqual(preview["suggestions"], [])
		self.assertEqual(preview["written"], 0)
		site.has_permission.assert_called_once_with(DOCTYPE, "create", user="ccp331.kodlama@example.test")
		site.assert_nothing_written(self)

	def test_cc_p331_b_double_encoded_city_is_repaired_and_listed(self):
		site = SiteStandIn(self, "ccp331.onarim@example.test")
		file_bytes = "Code,City\nK-101,Ä°stanbul\nK-102,Ankara\n".encode()

		preview = table_import_api.preview_table(DOCTYPE, content_base64=as_base64(file_bytes))

		self.assertTrue(preview["valid"])
		self.assertEqual(preview["rows"][0]["values"]["city"], "İstanbul")
		self.assertEqual(preview["rows"][1]["values"]["city"], "Ankara")
		self.assertEqual(
			preview["suggestions"],
			[
				{
					"row": 1,
					"column": "City",
					"kind": "mojibake",
					"original": "Ä°stanbul",
					"suggested": "İstanbul",
				}
			],
		)
		self.assertEqual(preview["written"], 0)
		site.assert_nothing_written(self)

	def test_cc_p331_c_legacy_language_code_becomes_bcp47(self):
		site = SiteStandIn(self, "ccp331.dil@example.test")
		file_bytes = b"Code,Language\nK-201,iw\nK-202,in\nK-203,tr\n"

		preview = table_import_api.preview_table(DOCTYPE, content_base64=as_base64(file_bytes))

		self.assertTrue(preview["valid"])
		self.assertEqual([row["values"]["language"] for row in preview["rows"]], ["he", "id", "tr"])
		self.assertEqual(
			preview["suggestions"],
			[
				{"row": 1, "column": "Language", "kind": "language_tag", "original": "iw", "suggested": "he"},
				{"row": 2, "column": "Language", "kind": "language_tag", "original": "in", "suggested": "id"},
			],
		)
		site.assert_nothing_written(self)


class TestCCP331Endpoint(unittest.TestCase):
	def test_uncertain_encoding_shows_candidates_and_is_not_valid(self):
		site = SiteStandIn(self, "ccp331.belirsiz@example.test")
		file_bytes = "Code,Name\nK-301,山田太郎\n".encode("shift_jis")

		preview = table_import_api.preview_table(DOCTYPE, content_base64=as_base64(file_bytes))

		self.assertFalse(preview["encoding"]["certain"])
		names = [candidate["encoding"] for candidate in preview["encoding"]["candidates"]]
		self.assertIn("shift_jis", names)
		self.assertIn("gb18030", names)
		self.assertTrue(all(candidate["sample"] for candidate in preview["encoding"]["candidates"]))
		self.assertFalse(preview["valid"])
		self.assertEqual([(error["row"], error["column"]) for error in preview["errors"]], [(0, None)])
		site.assert_nothing_written(self)

	def test_chosen_encoding_is_used(self):
		SiteStandIn(self, "ccp331.secim@example.test")
		file_bytes = "Code,Name\nK-302,山田太郎\n".encode("shift_jis")

		preview = table_import_api.preview_table(
			DOCTYPE, content_base64=as_base64(file_bytes), encoding="Shift_JIS"
		)

		self.assertTrue(preview["valid"])
		self.assertEqual(preview["encoding"]["name"], "shift_jis")
		self.assertTrue(preview["encoding"]["certain"])
		self.assertEqual(preview["rows"][0]["values"]["full_name"], "山田太郎")

	def test_ebcdic_file_with_mainframe_line_ends(self):
		SiteStandIn(self, "ccp331.ebcdic@example.test")
		file_bytes = "Code;City\x85K-401;Iğdır\x85".encode("cp1026")

		preview = table_import_api.preview_table(DOCTYPE, content_base64=as_base64(file_bytes))

		self.assertEqual(preview["encoding"]["name"], "cp1026")
		self.assertEqual(preview["rows"][0]["values"], {"contact_code": "K-401", "city": "Iğdır"})

	def test_text_content_is_repaired_too(self):
		SiteStandIn(self, "ccp331.metin@example.test")

		preview = table_import_api.preview_table(DOCTYPE, "Code,City\nK-501,KadÄ±kÃ¶y\n")

		self.assertEqual(preview["rows"][0]["values"]["city"], "Kadıköy")
		self.assertIsNone(preview["encoding"])
		self.assertEqual(preview["suggestions"][0]["original"], "KadÄ±kÃ¶y")

	def test_bad_requests_are_refused(self):
		SiteStandIn(self, "ccp331.hatali@example.test")
		cases = {
			"both inputs": {"content": "Code\nK-1\n", "content_base64": as_base64(b"Code\nK-1\n")},
			"no input": {},
			"not base64": {"content_base64": "%%%"},
			"unknown encoding": {"content_base64": as_base64(b"Code\nK-1\n"), "encoding": "utf-16"},
			"wrong encoding": {"content_base64": as_base64("Ş".encode("cp1254")), "encoding": "utf-8"},
			"program": {"content_base64": as_base64(b"\x7fELF\x02\x01\x01" + b"\x00" * 60)},
			"markup": {"content_base64": as_base64(b"<html><script>x</script></html>")},
		}
		for name, kwargs in cases.items():
			with self.subTest(name), self.assertRaises(frappe.ValidationError):
				table_import_api.preview_table(DOCTYPE, **kwargs)

	def test_user_without_create_permission_is_refused_before_decoding(self):
		site = SiteStandIn(self, "ccp331.izinsiz@example.test", may_create=False)

		with self.assertRaises(frappe.PermissionError):
			table_import_api.preview_table(DOCTYPE, content_base64=as_base64("Ş".encode("cp1254")))

		site.assert_nothing_written(self)


class TestCCP331TextRules(unittest.TestCase):
	def test_iso_8859_9_and_windows_1254_give_the_same_text(self):
		detected = TextEncodingDetector().decode("Kod;Şehir\nA;Iğdır\n".encode("iso-8859-9"))

		self.assertEqual(detected.text, "Kod;Şehir\nA;Iğdır\n")
		self.assertTrue(detected.certain)

	def test_gb18030_file(self):
		detected = TextEncodingDetector().decode("代码,城市\nA1,北京市\n".encode("gb18030"))

		self.assertEqual(detected.encoding, "gb18030")
		self.assertEqual(detected.text, "代码,城市\nA1,北京市\n")

	def test_mojibake_repair_leaves_correct_text_alone(self):
		repair = MojibakeRepair()

		self.assertEqual(repair.repair("ÅžiÅŸli"), "Şişli")
		self.assertEqual(repair.repair("ÃƒÂ¼"), "ü")
		for text in ("İstanbul", "Çankaya", "Ã", "Fiyat 5 €"):
			self.assertEqual(repair.repair(text), text)

	def test_language_tags(self):
		repair = LanguageTagRepair()

		self.assertEqual(repair.repair("iw_IL"), "he-IL")
		self.assertEqual(repair.repair("ji"), "yi")
		self.assertEqual(repair.repair("i-klingon"), "tlh")
		self.assertEqual(repair.repair("tr_tr"), "tr-TR")
		self.assertEqual(repair.repair("zh-hant-tw"), "zh-Hant-TW")
		self.assertEqual(repair.repair("Türkçe"), "Türkçe")


if __name__ == "__main__":
	unittest.main()
