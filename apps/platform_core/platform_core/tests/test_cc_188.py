# SPDX-License-Identifier: MIT
"""CC-188: verify the file type from its content before accepting or publishing a file.

Expected behaviour comes from task CC-188:

- Each case opens its own isolated "cc-188" trial area. The valid sample image case and the
  spoofed-extension case share no directory, no database row and no file name.
- The content bytes are compared against the permitted types through a constructor-injected
  service object.
- The file is accepted and written only after the content check passes.
- CC-188-A: running the upload flow with a valid sample image records the detected content type
  (`file_type` and `content_type`).
- CC-188-B: a file with a spoofed extension is refused and never published to `/files/` or stored.
"""

from __future__ import annotations

import ast
import binascii
import importlib
import importlib.util
import mimetypes
import os
import struct
import sys
import tempfile
import types
import unittest
import zlib
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
HOOKS_PATH = PACKAGE / "hooks.py"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


class _StandInValidationError(Exception):
	pass


class _StandInFileTypeError(_StandInValidationError):
	pass


def _png_chunk(tag: bytes, body: bytes) -> bytes:
	checksum = binascii.crc32(tag + body) & 0xFFFFFFFF
	return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", checksum)


def sample_png_image() -> bytes:
	"""Build a valid 1x1 RGB PNG image in memory."""
	signature = b"\x89PNG\r\n\x1a\n"
	ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
	scanline = zlib.compress(b"\x00\x12\xab\x34")
	return signature + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", scanline) + _png_chunk(b"IEND", b"")


def sample_gif_image() -> bytes:
	"""Build a valid 1x1 GIF89a image in memory."""
	return (
		b"GIF89a"
		b"\x01\x00\x01\x00\x80\x00\x00"
		b"\xff\xff\xff\x00\x00\x00"
		b",\x00\x00\x00\x00\x01\x00\x01\x00\x00"
		b"\x02\x02D\x01\x00;"
	)


SPOOFED_HTML_PAGE = b"<!DOCTYPE html><html><body><script>alert(1)</script></body></html>"
SPOOFED_SVG_DOCUMENT = (
	b'<?xml version="1.0" encoding="UTF-8"?>'
	b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect width="1" height="1"/></svg>'
)


def _stand_in_base_file(frappe_module, exception_class):
	"""Reproduce Frappe 16 File's insert and save_file order when running without a bench."""

	class StandInFile:
		def __init__(self, initial: dict | None = None, **fields):
			merged = dict(initial or {}, **fields)
			self.doctype = "File"
			self.name = merged.get("name")
			self.file_name = merged.get("file_name", "")
			self.file_url = merged.get("file_url", "")
			self.file_type = merged.get("file_type")
			self.content_type = merged.get("content_type")
			self.file_size = merged.get("file_size", 0)
			self.is_private = int(bool(merged.get("is_private", 0)))
			self.is_folder = int(bool(merged.get("is_folder", 0)))
			self.attached_to_doctype = merged.get("attached_to_doctype")
			self.attached_to_name = merged.get("attached_to_name")
			self.content = merged.get("content") or b""
			self.decode = bool(merged.get("decode", False))
			self._content = b""
			self.flags = SimpleNamespace(new_file=False)
			self._is_new_record = True

		def get(self, key: str, default=None):
			return getattr(self, key, default)

		def is_new(self) -> bool:
			return self._is_new_record

		@property
		def is_remote_file(self) -> bool:
			if self.file_url:
				return self.file_url.startswith(("http://", "https://", "/api/method/"))
			return not self.content

		def set_file_type(self):
			if self.is_folder:
				return
			guessed_mime = mimetypes.guess_type(self.file_name)[0]
			if not guessed_mime:
				return
			guessed_ext = mimetypes.guess_extension(guessed_mime)
			self.file_type = guessed_ext.lstrip(".").upper() if guessed_ext else None

		def validate_file_extension(self):
			if self.is_folder or not frappe_module.request:
				return
			allowed_extensions = frappe_module.get_system_settings("allowed_file_extensions")
			if not allowed_extensions:
				return
			extension = os.path.splitext(self.file_name)[1].lstrip(".").upper()
			if extension not in allowed_extensions.splitlines():
				frappe_module.throw(
					f"File type of {extension} is not allowed",
					exc=exception_class,
				)

		def get_content(self) -> bytes:
			raw = self.content
			if isinstance(raw, str):
				raw = raw.encode("utf-8")
			self._content = raw
			return self._content

		def get_full_path(self) -> str:
			target = self.file_url or self.file_name
			if target.startswith("/private/files/"):
				relative = target.removeprefix("/private/files/")
				return os.path.join(frappe_module.local.site_path, "private", "files", relative)
			if target.startswith("/files/"):
				relative = target.removeprefix("/files/")
				return os.path.join(frappe_module.local.site_path, "public", "files", relative)
			bucket = "private" if self.is_private else "public"
			return os.path.join(frappe_module.local.site_path, bucket, "files", target)

		def write_file(self) -> str:
			destination = self.get_full_path()
			payload = self._content.encode("utf-8") if isinstance(self._content, str) else self._content
			with open(destination, "wb") as handle:
				handle.write(payload)
			return destination

		def save_file_on_filesystem(self) -> dict:
			safe_name = os.path.basename(self.file_name)
			prefix = "/private/files/" if self.is_private else "/files/"
			self.file_url = f"{prefix}{safe_name}"
			written = self.write_file()
			return {"file_name": os.path.basename(written), "file_url": self.file_url}

		def save_file(
			self,
			content: bytes | str | None = None,
			decode: bool = False,
			ignore_existing_file_check: bool = False,
			overwrite: bool = False,
		):
			if self.is_remote_file:
				return None
			if content is not None:
				self.content = content
				self.decode = decode
				self.get_content()
			elif not self._content:
				self.get_content()
			if not self._content:
				return None
			# Frappe 16 overwrites content_type from file_name right before writing to disk.
			self.content_type = mimetypes.guess_type(self.file_name)[0]
			self.file_size = len(self._content)
			return self.save_file_on_filesystem()

		def before_insert(self):
			self.set_file_type()
			self.validate_file_extension()
			if not self.is_folder and not self.is_remote_file:
				self.save_file(content=self.get_content())
				self.flags.new_file = True

		def validate(self):
			return None

		def insert(self, ignore_permissions: bool = False):
			self.name = self.name or f"FILE-{len(frappe_module._stored_rows) + 1:04d}"
			self.before_insert()
			self.validate()
			self._is_new_record = False
			frappe_module._stored_rows.append(
				{
					"name": self.name,
					"file_name": self.file_name,
					"file_url": self.file_url,
					"file_type": self.file_type,
					"content_type": self.content_type,
					"is_private": self.is_private,
				}
			)
			return self

		def save(self, ignore_permissions: bool = False):
			if self.is_new():
				return self.insert(ignore_permissions=ignore_permissions)
			self.validate()
			return self

	return StandInFile


def _file_extensions_in_hooks() -> list[str]:
	tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "extend_doctype_class" for target in node.targets
		):
			declared = ast.literal_eval(node.value)
			return list(declared["File"])
	raise AssertionError("extend_doctype_class['File'] is missing from hooks.py")


class RecordingAllowedTypes:
	"""Constructor-injected allowed-types service that records when verification queries it."""

	def __init__(self, permitted: tuple[str, ...], events: list[str] | None = None):
		self._permitted = frozenset(entry.strip().lstrip(".").lower() for entry in permitted if entry.strip())
		self.events = events if events is not None else []

	def allowed_types(self) -> frozenset[str]:
		self.events.append("checked_allowed_types")
		return self._permitted


class CC188TrialArea:
	"""One isolated cc-188 trial area with its own folders, allowed types and record table."""

	def __init__(self, label: str, allowed_extensions: tuple[str, ...]):
		self._directory = tempfile.TemporaryDirectory(prefix=f"cc-188-{label}-")
		self.root = Path(self._directory.name)
		self.public_files = self.root / "public" / "files"
		self.private_files = self.root / "private" / "files"
		self.public_files.mkdir(parents=True)
		self.private_files.mkdir(parents=True)
		self.allowed_extensions = allowed_extensions
		self.events: list[str] = []
		self.allowed_service = RecordingAllowedTypes(allowed_extensions, self.events)
		self.stored_rows: list[dict] = []
		self._stack = ExitStack()

	def __enter__(self) -> CC188TrialArea:
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		if REAL_FRAPPE:
			self._enter_real_frappe()
		else:
			self._enter_stand_in_frappe()
		return self

	def __exit__(self, *exc_details):
		try:
			return self._stack.__exit__(*exc_details)
		finally:
			self._directory.cleanup()

	def _allowed_lines(self) -> str:
		return "\n".join(ext.upper() for ext in self.allowed_extensions)

	def _enter_stand_in_frappe(self) -> None:
		def throw(message, exc=_StandInValidationError, **kwargs):
			raise exc(message)

		frappe_mod = types.ModuleType("frappe")
		frappe_mod._ = lambda text, *args, **kwargs: text
		frappe_mod.throw = throw
		frappe_mod.request = SimpleNamespace(method="POST", path="/api/method/upload_file")
		frappe_mod.ValidationError = _StandInValidationError
		frappe_mod.PermissionError = PermissionError
		frappe_mod.local = SimpleNamespace(site_path=str(self.root))
		frappe_mod.session = SimpleNamespace(user="cc188.uploader@example.test")
		frappe_mod._stored_rows = self.stored_rows
		frappe_mod.get_system_settings = (
			lambda key: (self.events.append("checked_allowed_types") or self._allowed_lines())
			if key == "allowed_file_extensions"
			else 0
		)

		exceptions_mod = types.ModuleType("frappe.core.doctype.file.exceptions")
		exceptions_mod.FileTypeNotAllowed = _StandInFileTypeError
		utils_mod = types.ModuleType("frappe.core.doctype.file.utils")
		utils_mod.decode_file_content = lambda raw: raw.encode("utf-8") if isinstance(raw, str) else raw

		stand_ins = {
			"frappe": frappe_mod,
			"frappe.core": types.ModuleType("frappe.core"),
			"frappe.core.doctype": types.ModuleType("frappe.core.doctype"),
			"frappe.core.doctype.file": types.ModuleType("frappe.core.doctype.file"),
			"frappe.core.doctype.file.exceptions": exceptions_mod,
			"frappe.core.doctype.file.utils": utils_mod,
		}
		self._stack.enter_context(patch.dict(sys.modules, stand_ins))
		sys.modules.pop("platform_core.upload_guard", None)
		self.upload_guard = importlib.import_module("platform_core.upload_guard")
		self.file_type_error = _StandInFileTypeError

		base_cls = _stand_in_base_file(frappe_mod, _StandInFileTypeError)
		trial = self

		class RecordingBaseFile(base_cls):
			def write_file(self) -> str:
				trial.events.append("wrote_file")
				return super().write_file()

		hook_paths = _file_extensions_in_hooks()
		if "platform_core.upload_guard.UploadContentGuard" not in hook_paths:
			raise AssertionError("UploadContentGuard is not registered on File in hooks.py")
		self.file_class = type(
			"CC188SiteFile",
			(self.upload_guard.UploadContentGuard, RecordingBaseFile),
			{},
		)

	def _enter_real_frappe(self) -> None:
		import frappe
		from frappe.core.doctype.file.exceptions import FileTypeNotAllowed
		from frappe.core.doctype.file.file import File

		self.upload_guard = importlib.import_module("platform_core.upload_guard")
		self.file_type_error = FileTypeNotAllowed

		hook_paths = _file_extensions_in_hooks()
		if "platform_core.upload_guard.UploadContentGuard" not in hook_paths:
			raise AssertionError("UploadContentGuard is not registered on File in hooks.py")
		mixins = []
		for dotted_path in hook_paths:
			module_path, _separator, class_name = dotted_path.rpartition(".")
			mixins.append(getattr(importlib.import_module(module_path), class_name))

		trial = self

		class IsolatedBenchFile(*mixins, File):
			_table_fieldnames = ()
			_non_computed_table_fieldnames = ()

			def get_valid_columns(self):
				return [
					"name",
					"owner",
					"file_name",
					"file_url",
					"file_type",
					"file_size",
					"content_hash",
					"folder",
					"is_private",
					"is_folder",
					"attached_to_doctype",
					"attached_to_name",
					"attached_to_field",
				]

			def set_folder_name(self):
				self.folder = self.folder or "Home"

			def validate_attachment_limit(self):
				return None

			def validate_private_file_access(self):
				return None

			def validate_duplicate_entry(self):
				return None

			def get_full_path(self):
				target = self.file_url or self.file_name
				if target.startswith("/private/files/"):
					relative = target.removeprefix("/private/files/")
					return str(trial.private_files / relative)
				if target.startswith("/files/"):
					relative = target.removeprefix("/files/")
					return str(trial.public_files / relative)
				folder = trial.private_files if self.is_private else trial.public_files
				return str(folder / target)

			def write_file(self):
				trial.events.append("wrote_file")
				destination = self.get_full_path()
				payload = self._content.encode("utf-8") if isinstance(self._content, str) else self._content
				with open(destination, "wb") as handle:
					handle.write(payload)
				return destination

			def upload_and_store(self):
				self.name = self.name or f"FILE-{len(trial.stored_rows) + 1:04d}"
				self.before_insert()
				trial.stored_rows.append(
					{
						"name": self.name,
						"file_name": self.file_name,
						"file_url": self.file_url,
						"file_type": self.file_type,
						"content_type": getattr(self, "content_type", None),
						"is_private": int(bool(self.is_private)),
					}
				)
				return self

		def fake_system_settings(key):
			if key == "allowed_file_extensions":
				self.events.append("checked_allowed_types")
				return self._allowed_lines()
			if key == "max_file_size":
				return 25
			return 0

		fake_db = SimpleNamespace(
			exists=lambda *_args, **_kwargs: None,
			get_value=lambda *_args, **_kwargs: None,
			after_rollback=SimpleNamespace(add=lambda *_args, **_kwargs: None),
		)
		local_bindings = {
			"request": SimpleNamespace(method="POST", path="/api/method/upload_file", headers={}),
			"site_path": str(self.root),
			"db": fake_db,
			"conf": frappe._dict(),
			"flags": frappe._dict(),
			"form_dict": frappe._dict(),
			"message_log": [],
			"session": frappe._dict(user="cc188.uploader@example.test"),
		}
		for attr_name, stand_in in local_bindings.items():
			self._stack.enter_context(patch.object(frappe.local, attr_name, stand_in, create=True))
		if not getattr(frappe.local, "site", None):

			def identity_translate(text, *_a, **_kw):
				return text

			def empty_hooks(hook=None, *_a, **_kw):
				return {} if hook is None else []

			self._stack.enter_context(patch("frappe.translate.get_all_translations", return_value={}))
			self._stack.enter_context(patch("frappe._", side_effect=identity_translate))
			self._stack.enter_context(
				patch("frappe.core.doctype.file.file._", side_effect=identity_translate)
			)
			self._stack.enter_context(patch.object(self.upload_guard, "_", side_effect=identity_translate))
			self._stack.enter_context(patch("frappe.get_hooks", side_effect=empty_hooks))
		self._stack.enter_context(patch("frappe.get_system_settings", side_effect=fake_system_settings))
		self._stack.enter_context(patch("frappe.get_value", return_value=None))
		self.file_class = IsolatedBenchFile

	def upload(self, file_name: str, content: bytes, *, is_private: int = 0):
		doc = self.file_class(
			{
				"doctype": "File",
				"file_name": file_name,
				"content": content,
				"is_private": is_private,
				"is_folder": 0,
			}
		)
		if hasattr(doc, "upload_and_store"):
			return doc.upload_and_store()
		return doc.save()

	def published_files(self) -> list[str]:
		return sorted(entry.name for entry in self.public_files.iterdir())

	def stored_private_files(self) -> list[str]:
		return sorted(entry.name for entry in self.private_files.iterdir())


class TestCC188ContentBasedFileType(unittest.TestCase):
	def test_cc_188_a_valid_sample_image_records_detected_content_type(self):
		"""CC-188-A: a valid sample image passes content inspection and records its true content type."""
		png_bytes = sample_png_image()

		with CC188TrialArea("a-png", ("png", "jpg", "jpeg", "gif", "webp", "pdf")) as png_area:
			accepted = png_area.upload("valid-sample-image.png", png_bytes, is_private=0)

			self.assertEqual(accepted.file_type, "PNG")
			self.assertEqual(accepted.content_type, "image/png")
			self.assertEqual(len(png_area.stored_rows), 1)
			self.assertEqual(png_area.stored_rows[0]["file_type"], "PNG")
			self.assertEqual(png_area.stored_rows[0]["content_type"], "image/png")
			self.assertEqual(len(png_area.published_files()), 1)
			# Content verification against allowed types runs before the file is accepted onto disk.
			self.assertLess(
				png_area.events.index("checked_allowed_types"),
				png_area.events.index("wrote_file"),
			)

		# Even when a browser or phone labels PNG bytes with a .jpg extension, the recorded type
		# comes from the inspected bytes ("PNG" / "image/png"), not from the file name.
		with CC188TrialArea("a-renamed-image", ("png", "jpg", "jpeg", "gif")) as renamed_area:
			renamed = renamed_area.upload("camera-sample.jpg", png_bytes, is_private=1)

			self.assertEqual(renamed.file_type, "PNG")
			self.assertEqual(renamed.content_type, "image/png")
			self.assertEqual(renamed_area.stored_rows[0]["file_type"], "PNG")
			self.assertEqual(renamed_area.stored_rows[0]["content_type"], "image/png")
			self.assertEqual(renamed_area.published_files(), [])
			self.assertEqual(len(renamed_area.stored_private_files()), 1)

	def test_cc_188_b_spoofed_extension_file_is_not_published(self):
		"""CC-188-B: a file with a spoofed extension is refused before anything is published."""
		spoofed_cases = (
			("b-html-as-png", "spoofed-image.png", SPOOFED_HTML_PAGE, ("png", "jpg", "pdf")),
			("b-svg-as-xml", "spoofed-invoice.xml", SPOOFED_SVG_DOCUMENT, ("xml", "pdf", "png")),
			("b-png-as-txt", "spoofed-notes.txt", sample_png_image(), ("txt", "csv", "png")),
			("b-disallowed-png-as-jpg", "hidden-png.jpg", sample_png_image(), ("jpg", "pdf")),
		)
		for label, file_name, payload, allowed in spoofed_cases:
			with self.subTest(case=label), CC188TrialArea(label, allowed) as spoofed_area:
				with self.assertRaises(spoofed_area.file_type_error):
					spoofed_area.upload(file_name, payload, is_private=0)

				self.assertEqual(spoofed_area.published_files(), [])
				self.assertEqual(spoofed_area.stored_private_files(), [])
				self.assertEqual(spoofed_area.stored_rows, [])
				self.assertNotIn("wrote_file", spoofed_area.events)

	def test_direct_save_file_with_spoofed_bytes_does_not_publish(self):
		"""Calling save_file directly during a request also checks the content before writing."""
		for initial_url in ("", "/files/existing-image.png"):
			with (
				self.subTest(initial_url=initial_url),
				CC188TrialArea("b-direct-save", ("png", "jpg", "pdf")) as direct_area,
			):
				doc = direct_area.file_class(
					{
						"doctype": "File",
						"file_name": "direct-spoofed.png",
						"file_url": initial_url,
						"is_private": 0,
						"is_folder": 0,
					}
				)
				with self.assertRaises(direct_area.file_type_error):
					doc.save_file(content=SPOOFED_HTML_PAGE)

				self.assertEqual(direct_area.published_files(), [])
				self.assertNotIn("wrote_file", direct_area.events)

	def test_publishing_private_spoofed_file_is_refused(self):
		"""Flipping is_private to 0 on an existing spoofed file is refused before publishing."""
		with CC188TrialArea("b-publish-flip", ("png", "jpg", "pdf")) as publish_area:
			stored_private = publish_area.private_files / "legacy-spoofed.png"
			stored_private.write_bytes(SPOOFED_HTML_PAGE)
			doc = publish_area.file_class(
				{
					"doctype": "File",
					"name": "FILE-LEGACY-1",
					"file_name": "legacy-spoofed.png",
					"file_url": "/private/files/legacy-spoofed.png",
					"is_private": 0,
					"is_folder": 0,
				}
			)
			doc.is_new = lambda: False
			doc.has_value_changed = lambda field: field == "is_private"

			with self.assertRaises(publish_area.file_type_error):
				doc.validate()

			self.assertEqual(publish_area.published_files(), [])

	def test_verifier_takes_allowed_types_service_from_constructor(self):
		"""The verifier requires its allowed-types collaborator through the constructor."""
		with CC188TrialArea("oop-contract", ("gif",)) as contract_area:
			guard = contract_area.upload_guard
			with self.assertRaises(TypeError):
				guard.FileContentVerifier(None)
			with self.assertRaises(TypeError):
				guard.FileContentVerifier(object())

			gif_only = guard.FileContentVerifier(guard.StaticAllowedFileTypes(("gif",)))
			verified = gif_only.verify("sample.gif", sample_gif_image())
			self.assertEqual(verified.file_type, "GIF")
			self.assertEqual(verified.media_type, "image/gif")

			with self.assertRaises(guard.DisallowedContentTypeError):
				gif_only.verify("sample.png", sample_png_image())


if __name__ == "__main__":
	unittest.main()
