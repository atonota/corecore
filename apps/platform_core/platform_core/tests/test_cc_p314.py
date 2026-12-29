# SPDX-License-Identifier: MIT
"""CC-P314: the signed-in user reads the latest release notes in their language.

The endpoint is `platform_core.api.help.get_release_notes`. The contract is
`contracts/platform_core-help.openapi.yaml`. Expected results come from task CC-P314:

- CC-P314-A: a Turkish user asks for the latest notes. The endpoint returns the Turkish notes.
- CC-P314-B: one version has no Turkish note. The endpoint returns the `en-GB` note of that version.

The tests resolve the endpoint from its path in the OpenAPI contract and call it the way Frappe's
`/api/method/` handler does: the query becomes `frappe.form_dict`, and only the parameters of the
function signature are passed. Frappe is a local stand-in, so the "PLT Release Note" rows live in
memory. Each test builds its own cc-p314 arena with made-up notes. No bench and no network are used.
"""

from __future__ import annotations

# ruff: noqa: RUF001 (Turkish sample notes use the dotless i)
import importlib
import inspect
import re
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
BACKEND = PACKAGE.parents[2]
CONTRACT = BACKEND / "contracts" / "platform_core-help.openapi.yaml"
NOTE_DOCTYPE = "PLT Release Note"
TURKISH_USER = "cc-p314.kullanici@example.test"


class _PermissionError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class _ValidationError(Exception):
	"""Stands in for `frappe.ValidationError`. Frappe answers it with HTTP 417."""

	http_status_code = 417


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _Query:
	"""Stands in for the pydantic query model: unknown parameters are refused."""

	@classmethod
	def model_validate(cls, query: dict) -> None:
		allowed = set()
		for klass in cls.__mro__:
			allowed |= set(getattr(klass, "__annotations__", {}))
		if set(query) - allowed:
			raise ValueError("extra parameter")


class CcP314Arena:
	"""Isolated cc-p314 trial site. It keeps release notes in memory and has no network."""

	def __init__(self, user: str | None, language: str):
		self.notes: list[dict] = []
		self.user = user
		self.language = language
		self.form_dict: dict = {}
		self.reads: list[dict] = []
		self.frappe = self._build_frappe()

	def _build_frappe(self) -> types.ModuleType:
		arena = self
		frappe = _module("frappe", PermissionError=_PermissionError, ValidationError=_ValidationError)
		frappe._ = lambda text, *args, **kwargs: text
		frappe._dict = dict
		frappe.local = SimpleNamespace(lang=self.language, site="cc-p314.localhost", response={})
		frappe.response = frappe.local.response
		frappe.session = SimpleNamespace(user=self.user or "Guest")
		frappe.form_dict = self.form_dict

		def whitelist(*args, **kwargs):
			def decorate(function):
				function.whitelisted_methods = kwargs.get("methods")
				return function

			return decorate

		def throw(message, exception=_ValidationError):
			raise exception(message)

		def get_all(doctype, filters=None, fields=None, order_by=None, **kwargs):
			if doctype != NOTE_DOCTYPE:
				raise AssertionError(f"unexpected doctype {doctype}")
			arena.reads.append({"filters": filters, "fields": fields})
			return [{field: note.get(field) for field in fields} for note in arena.notes]

		frappe.whitelist = whitelist
		frappe.throw = throw
		frappe.get_all = get_all
		return frappe

	def require_session(self) -> str:
		if not self.user:
			raise _PermissionError("A browser session is required.")
		return self.user

	def validate_query(self, schema) -> None:
		try:
			schema.model_validate(dict(self.form_dict))
		except ValueError:
			raise _ValidationError("The request has invalid parameters.") from None

	def add(self, name: str, version: str, language: str, content: str, modified: str = "2026-12-20"):
		self.notes.append(
			{"name": name, "version": version, "language": language, "content": content, "modified": modified}
		)

	def endpoint(self):
		"""Resolve the endpoint from its contract path, as `/api/method/<dotted path>` does."""
		text = CONTRACT.read_text(encoding="utf-8")
		match = re.search(r"^  /(platform_core\.api\.help\.get_release_notes):\n    get:", text, re.M)
		if match is None:
			raise AssertionError("The contract has no GET path for get_release_notes.")
		module_path, _dot, function_name = match.group(1).rpartition(".")
		stand_ins = {
			"frappe": self.frappe,
			"frappe.model": _module("frappe.model", NO_VALUE_FIELDS=()),
			"frappe.rate_limiter": _module(
				"frappe.rate_limiter", rate_limit=lambda *args, **kwargs: lambda function: function
			),
			# The package `__init__` imports the sign-out stack. Only the folder is needed here.
			"platform_core.api": _module("platform_core.api", __path__=[str(PACKAGE / "api")]),
			"platform_core.shell.http": _module(
				"platform_core.shell.http", require_session=self.require_session
			),
			"platform_core.shell.metadata": _module("platform_core.shell.metadata", get_doctype=None),
			"platform_core.shell.request_policy": _module(
				"platform_core.shell.request_policy",
				BootstrapQuery=_Query,
				validate_query=self.validate_query,
			),
		}
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		reloaded = ("platform_core.api.help", "platform_core.shell.help", "platform_core.shell.help_content")
		with patch.dict(sys.modules, stand_ins):
			for name in reloaded:
				sys.modules.pop(name, None)
			function = getattr(importlib.import_module(module_path), function_name)
			for name in reloaded:
				sys.modules.pop(name, None)
		if getattr(function, "whitelisted_methods", None) != ["GET"]:
			raise AssertionError("The endpoint is not a whitelisted GET method.")
		return function

	def call(self, **query):
		"""Call the endpoint as Frappe's RPC path does, with the query as `form_dict`."""
		function = self.endpoint()
		self.form_dict.clear()
		self.form_dict.update(query)
		accepted = inspect.signature(function).parameters
		return function(**{name: query[name] for name in query if name in accepted})


def seed(arena: CcP314Arena) -> None:
	"""Three made-up versions. Version 1.2.0 has no Turkish note."""
	arena.add("RN-1", "1.1.0", "tr", "Yardım paneli yenilendi.")
	arena.add("RN-2", "1.1.0", "en-GB", "The help panel was renewed.")
	arena.add("RN-3", "1.2.0", "en-GB", "Saved list views were added.")
	arena.add("RN-4", "1.2.0", "de", "Gespeicherte Listenansichten wurden hinzugefügt.")
	arena.add("RN-5", "1.10.0", "tr", "Sürüm notları dile göre okunur.")
	arena.add("RN-6", "1.10.0", "en-GB", "Release notes are read by language.")


class TestCCP314ATurkishUserReadsTurkishNotes(unittest.TestCase):
	"""CC-P314-A: a Turkish user asks for the latest notes. The endpoint returns the Turkish notes."""

	def setUp(self):
		self.arena = CcP314Arena(user=TURKISH_USER, language="tr")
		seed(self.arena)

	def test_cc_p314_a_endpoint_returns_turkish_notes_newest_first(self):
		reply = self.arena.call()

		self.assertEqual(reply["language"], "tr")
		by_version = {note["version"]: note for note in reply["notes"]}
		self.assertEqual([note["version"] for note in reply["notes"]], ["1.10.0", "1.2.0", "1.1.0"])
		self.assertEqual(
			(by_version["1.10.0"]["language"], by_version["1.10.0"]["content"]),
			("tr", "Sürüm notları dile göre okunur."),
		)
		self.assertEqual(
			(by_version["1.1.0"]["language"], by_version["1.1.0"]["content"]),
			("tr", "Yardım paneli yenilendi."),
		)
		self.assertFalse(by_version["1.10.0"]["fallback"])

	def test_regional_language_uses_the_base_language_note(self):
		reply = self.arena.call(language="tr-TR")

		self.assertEqual(reply["notes"][0]["language"], "tr")
		self.assertFalse(reply["notes"][0]["fallback"])

	def test_limit_keeps_only_the_latest_versions(self):
		reply = self.arena.call(limit="1")

		self.assertEqual([note["version"] for note in reply["notes"]], ["1.10.0"])

	def test_guest_is_refused_with_403(self):
		guest = CcP314Arena(user=None, language="tr")
		seed(guest)

		with self.assertRaises(_PermissionError) as raised:
			guest.call()

		self.assertEqual(raised.exception.http_status_code, 403)
		self.assertEqual(guest.reads, [])

	def test_unknown_parameter_and_bad_limit_are_refused(self):
		for query in (
			{"user": "someone@example.test"},
			{"language": ""},
			{"language": "   "},
			{"language": "x" * 21},
			{"limit": "0"},
			{"limit": "51"},
			{"limit": "x"},
		):
			with self.subTest(query=query), self.assertRaises(_ValidationError):
				self.arena.call(**query)


class TestCCP314BMissingTurkishNoteFallsBackToBritishEnglish(unittest.TestCase):
	"""CC-P314-B: one version has no Turkish note. The endpoint returns its `en-GB` note."""

	def setUp(self):
		self.arena = CcP314Arena(user=TURKISH_USER, language="tr")
		seed(self.arena)

	def test_cc_p314_b_version_without_turkish_note_returns_en_gb_note(self):
		reply = self.arena.call()

		note = next(note for note in reply["notes"] if note["version"] == "1.2.0")
		self.assertEqual(
			(note["language"], note["content"], note["fallback"]),
			("en-GB", "Saved list views were added.", True),
		)

	def test_version_without_own_or_en_gb_note_is_left_out(self):
		self.arena.notes = [note for note in self.arena.notes if note["name"] != "RN-3"]

		reply = self.arena.call()

		self.assertNotIn("1.2.0", [note["version"] for note in reply["notes"]])

	def test_note_without_language_falls_back_to_en_gb(self):
		self.arena.add("RN-7", "1.2.0", "", "Unlabelled note.")

		reply = self.arena.call()

		note = next(note for note in reply["notes"] if note["version"] == "1.2.0")
		self.assertEqual((note["language"], note["fallback"]), ("en-GB", True))

	def test_service_receives_its_store_through_the_constructor(self):
		stand_ins = {
			"frappe": self.arena.frappe,
			"frappe.model": _module("frappe.model", NO_VALUE_FIELDS=()),
			"platform_core.shell.metadata": _module("platform_core.shell.metadata", get_doctype=None),
		}
		with patch.dict(sys.modules, stand_ins):
			sys.modules.pop("platform_core.shell.help", None)
			help_module = importlib.import_module("platform_core.shell.help")
			service_class = help_module.ReleaseNoteService
			sys.modules.pop("platform_core.shell.help", None)

		with self.assertRaises(TypeError):
			service_class(None)

		injected_store = SimpleNamespace(list_notes=lambda: list(self.arena.notes))
		service = service_class(injected_store)
		reply = service.read(user=TURKISH_USER, language="tr", limit=2)
		self.assertEqual([note["version"] for note in reply["notes"]], ["1.10.0", "1.2.0"])


if __name__ == "__main__":
	unittest.main()
