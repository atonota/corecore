# SPDX-License-Identifier: MIT
"""CC-P404: a module introduces its panel screen with a versioned declaration.

The tests call the HTTP entry point `get_manifest`. A fake module "demo_screens" with one screen is
installed on a trial site. Its public folder is a temporary directory, so the server reads a real file.

CC-P464: old and versioned declarations stay compatible for a client without a version and a client
that asks for manifest version 1. The request goes through `frappe.call`, so its fields are filtered
the way an HTTP request is filtered.
"""

import hashlib
import frappe
import tempfile
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from platform_core.api.app_modules import get_manifest
from platform_core.shell.manifest_version import UnsupportedManifestVersion

APP = "demo_screens"
SCRIPT = b"export default function overview() { return 'Overview'; }\n"
DIGEST = hashlib.sha256(SCRIPT).hexdigest()


def _screen(**changes) -> dict:
	declaration = {
		"id": "overview",
		"title": "Overview",
		"route": "/panel/demo-screens/overview",
		"file": f"/assets/{APP}/screens/overview.js",
		"version": "1.2.0",
		"sha256": DIGEST,
		"permission": "read",
	}
	declaration.update(changes)
	return {key: field for key, field in declaration.items() if field is not None}


class ManifestCase(TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.app_root = Path(folder.name) / APP
		screens = self.app_root / "public" / "screens"
		screens.mkdir(parents=True)
		(screens / "overview.js").write_bytes(SCRIPT)
		other = Path(folder.name) / "other_app" / "public" / "screens"
		other.mkdir(parents=True)
		(other / "overview.js").write_bytes(SCRIPT)
		self.roots = {APP: self.app_root, "other_app": other.parents[1]}

	def _app_path(self, app, *parts):
		return str(self.roots[app].joinpath(*parts))

	def manifest(self, screens, roles=("demo_screens.read",), installed=(APP,), closed=(), request=None):
		with (
			patch("platform_core.api.app_modules.require_session"),
			patch("platform_core.api.app_modules.app_tool_references", return_value={}),
			patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=list(installed)),
			patch(
				"platform_core.shell.app_modules.frappe.get_hooks",
				side_effect=lambda hook, **kwargs: (
					list(screens) if (hook, kwargs.get("app_name")) == ("app_module_screens", APP) else []
				),
			),
			patch("platform_core.shell.app_modules.frappe.get_app_path", side_effect=self._app_path),
			patch("platform_core.shell.app_modules.frappe.get_roles", return_value=list(roles)),
			patch("platform_core.shell.app_modules.closed_modules", return_value=set(closed)),
		):
			return frappe.call(unwrap(get_manifest), **(request or {}))

	def app(self, manifest) -> dict:
		return next(entry for entry in manifest["apps"] if entry["name"] == APP)


class TestVersionedScreenDeclaration(ManifestCase):
	def test_cc_p404_a_installed_module_declares_a_screen(self):
		"""CC-P404-A: the response shows the route, file, version, digest and permission."""
		app = self.app(self.manifest([_screen()]))
		self.assertEqual(
			app["screens"],
			[
				{
					"id": "overview",
					"title": "Overview",
					"route": "/panel/demo-screens/overview",
					"file": "/assets/demo_screens/screens/overview.js",
					"version": "1.2.0",
					"sha256": DIGEST,
					"permission": "demo_screens.read",
				}
			],
		)
		self.assertNotIn("rejected_screens", app)

	def test_cc_p404_b_file_of_another_site_is_rejected_with_reason(self):
		"""CC-P404-B: a screen file on another site's address is refused and the reason is written."""
		external = [
			"https://tenant-b.example.com/assets/demo_screens/screens/overview.js",
			"//tenant-b.example.com/assets/demo_screens/screens/overview.js",
			"http://localhost/assets/demo_screens/screens/overview.js",
		]
		for file in external:
			with self.subTest(file=file):
				app = self.app(self.manifest([_screen(file=file)]))
				self.assertEqual(app["screens"], [])
				self.assertEqual(app["rejected_screens"], [{"id": "overview", "reason": "external_file"}])

	def test_cc_p404_c_screen_needs_the_user_permission(self):
		"""CC-P404-C: a user without the screen's permission does not see the screen."""
		app = self.app(self.manifest([_screen()], roles=("demo_screens.write", "other_app.read")))
		self.assertEqual(app["screens"], [])
		self.assertNotIn("rejected_screens", app)


class TestScreenFileComesFromTheSameApp(ManifestCase):
	def test_rejects_other_app_and_unsafe_files(self):
		cases = {
			"/assets/other_app/screens/overview.js": "foreign_app_file",
			"/assets/demo_screens/../other_app/screens/overview.js": "invalid_file",
			"/assets/demo_screens/screens/overview.txt": "invalid_file",
			"/assets/demo_screens/screens/missing.js": "missing_file",
			"javascript:alert(1)": "external_file",
		}
		for file, reason in cases.items():
			with self.subTest(file=file):
				app = self.app(self.manifest([_screen(file=file)], installed=(APP, "other_app")))
				self.assertEqual(app["screens"], [])
				self.assertEqual(app["rejected_screens"], [{"id": "overview", "reason": reason}])

	def test_rejects_a_changed_file(self):
		app = self.app(self.manifest([_screen(sha256="0" * 64)]))
		self.assertEqual(app["rejected_screens"], [{"id": "overview", "reason": "digest_mismatch"}])

	def test_rejects_a_link_that_leaves_the_app_folder(self):
		link = self.app_root / "public" / "screens" / "linked.js"
		link.symlink_to(self.roots["other_app"] / "public" / "screens" / "overview.js")
		app = self.app(self.manifest([_screen(file=f"/assets/{APP}/screens/linked.js")]))
		self.assertEqual(app["rejected_screens"], [{"id": "overview", "reason": "file_outside_app"}])

	def test_rejects_invalid_fields(self):
		cases = [
			({"route": "https://tenant-b.example.com/panel"}, "invalid_route"),
			({"route": None}, "invalid_route"),
			({"version": "latest"}, "invalid_version"),
			({"sha256": "abc"}, "invalid_digest"),
			({"permission": "other_app.read"}, "invalid_permission"),
		]
		for changes, reason in cases:
			with self.subTest(changes=changes):
				app = self.app(self.manifest([_screen(**changes)]))
				self.assertEqual(app["screens"], [])
				self.assertEqual(app["rejected_screens"], [{"id": "overview", "reason": reason}])

	def test_screen_without_permission_is_open_to_every_user(self):
		app = self.app(self.manifest([_screen(permission=None)], roles=()))
		self.assertEqual(app["screens"][0]["permission"], None)


class TestOldDeclarationAndClosedModule(ManifestCase):
	def test_old_id_and_title_declaration_still_works(self):
		app = self.app(self.manifest([{"id": "legacy", "title": "Legacy", "internal": "dropped"}], roles=()))
		self.assertEqual(app["screens"], [{"id": "legacy", "title": "Legacy"}])
		self.assertNotIn("rejected_screens", app)

	def test_closed_module_screen_is_not_listed(self):
		manifest = self.manifest([_screen()], installed=(APP, "frappe"), closed=(APP,))
		self.assertEqual([entry["name"] for entry in manifest["apps"]], ["frappe"])
		self.assertEqual(manifest["closed_apps"], [{"name": APP, "reason": "closed_by_site"}])


LEGACY = {"id": "legacy", "title": "Legacy", "internal": "dropped"}
LEGACY_FIELDS = {"id": "legacy", "title": "Legacy"}
VERSIONED_FIELDS = {
	"id": "overview",
	"title": "Overview",
	"route": "/panel/demo-screens/overview",
	"file": f"/assets/{APP}/screens/overview.js",
	"version": "1.2.0",
	"sha256": DIGEST,
	"permission": "demo_screens.read",
}


class TestManifestCompatibility(ManifestCase):
	"""CC-P464: one compatibility table for old and versioned declarations (CC-P463 included)."""

	def test_cc_p464_a_old_client_gets_the_same_fields(self):
		"""CC-P464-A: a client without a version and a version 1 client read the same v1 fields."""
		clients = {"versionless": {}, "v1 text": {"version": "1"}, "v1 number": {"version": 1}}
		declarations = {
			"old id and title": ([LEGACY], [LEGACY_FIELDS]),
			"versioned": ([_screen()], [VERSIONED_FIELDS]),
			"unknown optional field": ([_screen(preview_image="/assets/demo_screens/a.png")], [VERSIONED_FIELDS]),
			"old and versioned": ([LEGACY, _screen()], [LEGACY_FIELDS, VERSIONED_FIELDS]),
		}
		for client, request in clients.items():
			for name, (screens, expected) in declarations.items():
				with self.subTest(client=client, declaration=name):
					manifest = self.manifest(screens, request={**request, "unknown_option": "ignored"})
					self.assertEqual(manifest["version"], 1)
					# CC-P778 adds the slot catalogue. The older v1 fields stay unchanged.
					self.assertEqual(sorted(manifest), ["apps", "closed_apps", "extension_slots", "version"])
					app = self.app(manifest)
					self.assertEqual(sorted(app), ["help_topics", "name", "screens", "tools"])
					self.assertEqual(app["screens"], expected)

	def test_cc_p464_b_unsupported_required_version_is_refused_with_a_clear_error(self):
		"""CC-P464-B: a client that requires a version the server cannot build gets a clear error."""
		for version in ("2", 2, "0", "1.0", "latest", "", True, ["1"]):
			with self.subTest(version=version):
				with self.assertRaises(UnsupportedManifestVersion) as caught:
					self.manifest([LEGACY, _screen()], request={"version": version})
				self.assertEqual(caught.exception.http_status_code, 400)
				message = str(caught.exception)
				self.assertIn("is not supported", message)
				self.assertIn("Supported versions: 1", message)

	def test_cc_p464_b_session_is_checked_before_the_version(self):
		"""CC-P464-B: without a session the server refuses access and does not discuss versions."""
		with (
			patch("platform_core.api.app_modules.require_session", side_effect=frappe.PermissionError),
			patch("platform_core.api.app_modules.manifest_service") as service,
		):
			with self.assertRaises(frappe.PermissionError):
				frappe.call(unwrap(get_manifest), version="2")
		service.assert_not_called()
