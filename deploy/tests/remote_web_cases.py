# SPDX-License-Identifier: MIT
"""Release and rollback of the web panel bundle.

The tests run as part of test_remote.RemoteScripts with the harness of remote_harness.py.
"""

import os


class WebCases:
    """Release and rollback of the web panel bundle."""

    def test_web_release_switches_links_and_rolls_back(self):
        first, first_bundle = self.web(1)
        second, second_bundle = self.web(2)
        self.assertEqual(self.apply("alpha", first, first_bundle).returncode, 0)
        outcome = self.apply("alpha", second, second_bundle)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        web = self.root / "web" / "alpha"
        self.assertEqual(os.readlink(web / "current"), f"releases/{second['release_id']}")
        self.assertEqual(os.readlink(web / "previous"), f"releases/{first['release_id']}")
        asset = self.run_remote("alpha", "status", "web-asset")
        self.assertEqual(asset.stdout.strip(), "index-2.js")
        rolled = self.run_remote("alpha", "rollback", "web")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(os.readlink(web / "current"), f"releases/{first['release_id']}")
        self.assertEqual(self.calls(), [])

    def test_web_release_needs_a_manifest_that_names_a_bundled_entry(self):
        for name, (manifest, bundle) in {
            "no manifest": self.web(1, vite_manifest=False),
            "entry not in the bundle": self.web(1, entry="assets/missing.js"),
            "entry outside assets": self.web(1, entry="../index-1.js"),
        }.items():
            with self.subTest(name):
                outcome = self.apply("alpha", manifest, bundle)
                self.assertNotEqual(outcome.returncode, 0)
                self.assertIn("manifest", outcome.stderr)
                self.assertFalse((self.root / "web" / "alpha" / "current").exists())
                self.assertFalse((self.root / "web" / "alpha" / "releases" / manifest["release_id"]).exists())

    def test_web_release_checks_styles_and_imports_like_the_panel_page(self):
        # platform_core/shell/panel_assets.py refuses these names, so /panel would show the
        # placeholder after the release (review 1, K-1). The release is refused instead.
        css = ("assets/index-1.css", b"a{}")
        vendor = ("assets/vendor-1.js", b"2")
        for name, (manifest, bundle) in {
            "style in a sub folder": self.web(1, chunk={"css": ["assets/sub/a.css"]}, files=[("assets/sub/a.css", b"")]),
            "style is not css": self.web(1, chunk={"css": ["assets/index-1.js"]}),
            "style not in the bundle": self.web(1, chunk={"css": ["assets/missing.css"]}),
            "css is not a list": self.web(1, chunk={"css": "assets/index-1.css"}, files=[css]),
            "import has no chunk": self.web(1, chunk={"imports": ["_vendor.js"]}),
            "import outside assets": self.web(
                1, chunk={"imports": ["_vendor.js"]}, extra={"_vendor.js": {"file": "../vendor-1.js"}}
            ),
            "style of an import in a sub folder": self.web(
                1,
                chunk={"imports": ["_vendor.js"]},
                extra={"_vendor.js": {"file": "assets/vendor-1.js", "css": ["assets/x/b.css"]}},
                files=[vendor],
            ),
            "entry flag missing": self.web(1, chunk={"isEntry": False}),
        }.items():
            with self.subTest(name):
                outcome = self.apply("alpha", manifest, bundle)
                self.assertNotEqual(outcome.returncode, 0)
                self.assertIn("manifest", outcome.stderr)
                self.assertNotIn("Traceback", outcome.stderr)
                self.assertFalse((self.root / "web" / "alpha" / "current").exists())
        manifest, bundle = self.web(
            1,
            chunk={"css": ["assets/index-1.css"], "imports": ["_vendor.js"]},
            extra={"_vendor.js": {"file": "assets/vendor-1.js", "imports": ["index.html"]}},
            files=[css, vendor],
        )
        outcome = self.apply("alpha", manifest, bundle)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertEqual(self.run_remote("alpha", "status", "web-asset").stdout.strip(), "index-1.js")

    def test_web_release_keeps_the_backend_scripts_of_the_server(self):
        # Scripts come from each release's own commit (review 2, finding O8). An older web release
        # must not put its older rollback where the backend rollback runs from.
        self.first_install()
        backend_rollback = self.root / "alpha" / "bin" / "rollback"
        backend_rollback.write_text(backend_rollback.read_text() + "# backend copy\n")
        manifest, bundle = self.web(1)
        self.assertEqual(self.apply("alpha", manifest, bundle).returncode, 0)
        self.assertTrue(backend_rollback.read_text().endswith("# backend copy\n"))
        self.assertTrue((self.root / "web" / "alpha" / "bin" / "rollback").is_file())

    def test_web_release_with_a_wrong_checksum_is_refused(self):
        manifest, (name, _) = self.web(1)
        outcome = self.apply("alpha", manifest, (name, b"changed"))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("checksum", outcome.stderr)
        self.assertFalse((self.root / "web" / "alpha" / "current").is_symlink())
