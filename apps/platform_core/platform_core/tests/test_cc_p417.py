# SPDX-License-Identifier: MIT
"""CC-P417: module screen and help topic titles come back in the reader's language.

The endpoint is called the way Frappe calls it. The site has one module, `sample`, that declares
its titles in en-GB. Its translation files are represented by an in-memory catalog. Each request
carries the language that the locale chain chose for its user in `frappe.local.lang`. A Turkish and
a German reader open the same module through one shared service, so a cache that leaked one
reader's language to the other would fail the tests.
"""

from datetime import UTC, datetime
from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import get_manifest, title_service
from platform_core.shell.app_modules import AppManifestService
from platform_core.shell.module_titles import FrappeAppCatalogs, ModuleTitleService

HOOKS = {
	"app_module_screens": [{"id": "notes", "title": "Notes"}],
	"app_module_help_topics": [{"id": "start", "title": "Getting started"}],
}
USERS = {"ayse@example.test": "tr-TR", "jonas@example.test": "de-DE", "lena@example.test": "de-AT"}


class FakeCatalogs:
	"""Stands in for the module's translation files. Counts the reads of each language."""

	def __init__(self, catalogs: dict[tuple[str, str], dict[str, str]]) -> None:
		self.catalogs = catalogs
		self.reads: list[tuple[str, str]] = []

	def messages(self, app: str, language: str) -> dict[str, str]:
		self.reads.append((app, language))
		return self.catalogs.get((app, language), {})


class FixedClock:
	def now(self) -> datetime:
		return datetime(2026, 12, 31, 9, 0, tzinfo=UTC)


def _open_as(titles: ModuleTitleService, user: str) -> dict:
	# German is a closed language in the product (D-19). This test site opens it for its readers.
	with (
		patch.object(frappe.local, "lang", USERS[user], create=True),
		patch("platform_core.api.app_modules.require_session", return_value=user),
		patch("platform_core.api.app_modules.app_tool_references", return_value={}),
		patch(
			"platform_core.api.app_modules.manifest_service", return_value=AppManifestService(FixedClock())
		),
		patch("platform_core.api.app_modules.title_service", return_value=titles),
		patch("platform_core.api.app_modules.frappe"),
		patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=["sample"]),
		patch(
			"platform_core.shell.app_modules.frappe.get_hooks",
			side_effect=lambda hook, app_name=None: list(HOOKS.get(hook, [])),
		),
	):
		(app,) = unwrap(get_manifest)()["apps"]
	return {"screens": app["screens"], "help_topics": app["help_topics"]}


class TestEachReaderSeesOwnLanguage(TestCase):
	"""CC-P417-A: two readers open the same module. Each sees the titles in their own language."""

	def test_cc_p417_a_two_users_get_titles_in_their_own_language(self):
		catalogs = FakeCatalogs(
			{
				("sample", "tr"): {"Notes": "Notlar", "Getting started": "Başlarken"},
				("sample", "de"): {"Notes": "Notizen", "Getting started": "Erste Schritte"},
			}
		)
		service = ModuleTitleService(catalogs)

		turkish = _open_as(service, "ayse@example.test")
		german = _open_as(service, "jonas@example.test")
		turkish_again = _open_as(service, "ayse@example.test")

		self.assertEqual(
			turkish,
			{
				"screens": [{"id": "notes", "title": "Notlar"}],
				"help_topics": [{"id": "start", "title": "Başlarken"}],
			},
		)
		self.assertEqual(
			german,
			{
				"screens": [{"id": "notes", "title": "Notizen"}],
				"help_topics": [{"id": "start", "title": "Erste Schritte"}],
			},
		)
		self.assertEqual(turkish_again, turkish)

	def test_cc_p417_a_production_wiring_reads_the_module_files(self):
		self.assertIsInstance(title_service()._catalogs, FrappeAppCatalogs)
		with patch("frappe.translate.get_translations_from_apps", return_value={"Notes": "Notlar"}) as read:
			catalogs = FrappeAppCatalogs()
			self.assertEqual(catalogs.messages("sample", "tr"), {"Notes": "Notlar"})
			self.assertEqual(catalogs.messages("sample", "tr"), {"Notes": "Notlar"})
			self.assertEqual(catalogs.messages("sample", "de"), {"Notes": "Notlar"})
		self.assertEqual(
			[(*call.args, call.kwargs["apps"]) for call in read.call_args_list],
			[("tr", ["sample"]), ("de", ["sample"])],
		)


class TestMissingGermanTranslation(TestCase):
	"""CC-P417-B: the German translation is missing. The title uses the fallback chain, never empty."""

	def test_cc_p417_b_missing_german_title_falls_back_to_en_gb(self):
		catalogs = FakeCatalogs({("sample", "de"): {"Notes": "", "Getting started": "  "}})

		german = _open_as(ModuleTitleService(catalogs), "jonas@example.test")

		self.assertEqual(
			german,
			{
				"screens": [{"id": "notes", "title": "Notes"}],
				"help_topics": [{"id": "start", "title": "Getting started"}],
			},
		)
		self.assertEqual(catalogs.reads, [("sample", "de-DE"), ("sample", "de")] * 2)

	def test_cc_p417_b_missing_regional_title_uses_the_parent_language(self):
		catalogs = FakeCatalogs(
			{
				("sample", "de-AT"): {"Notes": "Notizen (AT)"},
				("sample", "de"): {"Notes": "Notizen", "Getting started": "Erste Schritte"},
			}
		)

		austrian = _open_as(ModuleTitleService(catalogs), "lena@example.test")

		self.assertEqual(
			austrian,
			{
				"screens": [{"id": "notes", "title": "Notizen (AT)"}],
				"help_topics": [{"id": "start", "title": "Erste Schritte"}],
			},
		)
