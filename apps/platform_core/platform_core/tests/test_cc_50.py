# SPDX-License-Identifier: MIT
"""CC-50: the module manifest rejects a conflicting screen or help topic id."""

from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

from platform_core.api.app_modules import get_manifest


def _manifest(hooks_by_app: dict) -> dict:
	"""Call the HTTP entry point with one installed app and the given hook declarations."""
	with (
		patch("platform_core.api.app_modules.require_session"),
		patch("platform_core.api.app_modules.app_tool_references", return_value={}),
		patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=["sample"]),
		patch(
			"platform_core.shell.app_modules.frappe.get_hooks",
			side_effect=lambda hook, **kwargs: hooks_by_app.get((hook, kwargs["app_name"]), []),
		),
	):
		return unwrap(get_manifest)()


class TestConflictingModuleName(TestCase):
	def test_cc_50_a_distinct_names_stay_separate(self):
		"""CC-50-A: "etiket" and "belge" are two separate entries."""
		manifest = _manifest(
			{
				("app_module_screens", "sample"): [
					{"id": "etiket", "title": "Etiket"},
					{"id": "belge", "title": "Belge"},
				],
				("app_module_help_topics", "sample"): [{"id": "etiket", "title": "Etiket rehberi"}],
			}
		)
		app = manifest["apps"][0]
		self.assertEqual(
			app["screens"], [{"id": "etiket", "title": "Etiket"}, {"id": "belge", "title": "Belge"}]
		)
		self.assertEqual(app["help_topics"], [{"id": "etiket", "title": "Etiket rehberi"}])

	def test_cc_50_b_second_definition_does_not_overwrite_first(self):
		"""CC-50-B: a second "Etiket" with another spelling is rejected; the first one stays."""
		manifest = _manifest(
			{
				("app_module_screens", "sample"): [
					{"id": "etiket", "title": "Etiket"},
					{"id": " Etiket ", "title": "İkinci etiket"},
					{"id": "ETİKET", "title": "Üçüncü etiket"},
					{"id": "etiket", "title": "Tekrar"},
				],
			}
		)
		self.assertEqual(manifest["apps"][0]["screens"], [{"id": "etiket", "title": "Etiket"}])

	def test_cc_50_names_use_one_form(self):
		"""Ids are trimmed and lower-cased; an id that is empty after trimming is skipped."""
		manifest = _manifest(
			{
				("app_module_screens", "sample"): [
					{"id": " Belge ", "title": "Belge"},
					{"id": "  ", "title": "Boş"},
				]
			}
		)
		self.assertEqual(manifest["apps"][0]["screens"], [{"id": "belge", "title": "Belge"}])
