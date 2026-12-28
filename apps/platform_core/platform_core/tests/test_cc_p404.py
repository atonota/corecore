# SPDX-License-Identifier: MIT
"""CC-P404: a module introduces its panel screen with a versioned declaration.

The tests call the HTTP entry point `get_manifest`. A fake module "demo_screens" with one screen is
installed on a trial site. Its public folder is a temporary directory, so the server reads a real file.
"""

import hashlib
import tempfile
from inspect import unwrap
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from platform_core.api.app_modules import get_manifest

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

	def manifest(self, screens, roles=("demo_screens.read",), installed=(APP,), closed=()):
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
			return unwrap(get_manifest)()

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
