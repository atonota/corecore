# SPDX-License-Identifier: MIT
"""New source files carry an SPDX license header (G-118).

Every rule of dev/licenses/check_spdx.py has a test here. Each test builds a small repository in a
temporary folder and calls the check as a function.
"""

import errno
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "dev" / "licenses" / "check_spdx.py"
TABLE = ROOT / "dev" / "tests" / "test_license_files.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


spdx = _load("check_spdx", CHECK)
license_files = _load("license_files_table", TABLE)

MIT_HEADER = "# SPDX-License-Identifier: MIT\n"


class SpdxCheck(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name)

    def tearDown(self):
        self._folder.cleanup()

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def baseline(self, *paths):
        self.write(spdx.BASELINE_NAME, "".join(f"{path}\n" for path in paths))

    def problems(self):
        return spdx.check(self.root)

    # Rule 2: the header sits in the first five lines.
    def test_header_in_the_first_five_lines_passes(self):
        self.baseline()
        self.write("tool.py", "#!/usr/bin/env python3\n\n\n\n" + MIT_HEADER)
        self.assertEqual(self.problems(), [])

    def test_header_after_line_five_fails(self):
        self.baseline()
        self.write("tool.py", "\n\n\n\n\n" + MIT_HEADER)
        self.assertEqual(len(self.problems()), 1)
        self.assertIn("tool.py", self.problems()[0])

    def test_header_works_in_every_comment_style(self):
        self.baseline()
        self.write("a.js", "// SPDX-License-Identifier: MIT\n")
        self.write("b.ts", "/* SPDX-License-Identifier: MIT */\n")
        self.write("c.sh", "#!/bin/sh\n# SPDX-License-Identifier: MIT\n")
        self.assertEqual(self.problems(), [])

    def test_bom_before_first_line_header(self):
        self.baseline()
        for suffix in spdx.SUFFIXES:
            prefix = "#" if suffix in (".py", ".sh") else "//"
            self.write("bom" + suffix, f"\ufeff{prefix} SPDX-License-Identifier: MIT\n")
        self.assertEqual(self.problems(), [])

    def test_inline_mention_is_not_a_header(self):
        self.baseline()
        self.write("tool.py", "pass  # SPDX-License-Identifier: MIT\n")
        self.assertEqual(len(self.problems()), 1)

    def test_marker_in_the_middle_of_a_comment_is_not_a_header(self):
        self.baseline()
        self.write("tool.py", "# see SPDX-License-Identifier: MIT\n")
        self.write("tool.js", "// note: SPDX-License-Identifier: MIT\n")
        self.write("tool.ts", "/* license SPDX-License-Identifier: MIT */\n")
        found = self.problems()
        self.assertEqual(len(found), 3)
        for line in found:
            self.assertIn("no SPDX-License-Identifier header", line)

    def test_wrong_second_header_fails(self):
        self.baseline()
        self.write("tool.py", MIT_HEADER + "# SPDX-License-Identifier: Apache-2.0\n")
        self.assertEqual(len(self.problems()), 1)

    def test_block_comment_header_reads_the_name_only(self):
        self.baseline()
        self.write("a.ts", "/*\n * SPDX-License-Identifier: MIT\n */\n")
        self.write("b.ts", "/* SPDX-License-Identifier: Apache-2.0 */\n")
        self.assertEqual(self.problems(), ["b.ts: SPDX header says Apache-2.0, expected MIT"])

    def test_block_end_after_a_hash_comment_is_part_of_the_name(self):
        self.baseline()
        self.write("tool.py", "# SPDX-License-Identifier: MIT */\n")
        self.assertEqual(self.problems(), ["tool.py: SPDX header says MIT */, expected MIT"])

    def test_block_end_after_a_slash_comment_is_part_of_the_name(self):
        self.baseline()
        self.write("tool.js", "// SPDX-License-Identifier: MIT */\n")
        self.assertEqual(self.problems(), ["tool.js: SPDX header says MIT */, expected MIT"])

    def test_unreadable_file_is_reported_and_the_scan_goes_on(self):
        self.baseline()
        (self.root / "broken.py").symlink_to(self.root / "missing-target.py")
        self.write("new.py", "pass\n")
        found = self.problems()
        self.assertEqual(len(found), 2)
        self.assertTrue(found[0].startswith("broken.py: could not read the file"))
        self.assertIn("new.py", found[1])

    def test_special_file_is_skipped_without_opening(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("named pipes are not available")
        self.baseline()
        os.mkfifo(self.root / "pipe.py")
        with patch.object(spdx, "header_licenses") as read_headers:
            self.assertEqual(self.problems(), [])
            read_headers.assert_not_called()

    def test_unreadable_folder_is_reported_and_the_scan_goes_on(self):
        self.baseline("locked/hidden.py", "locked/deeper/old.sh", "gone/old.py")
        self.write("locked/hidden.py", "pass\n")
        self.write("open/new.py", "pass\n")
        locked = self.root / "locked"
        scandir = os.scandir

        def scan_folder(path):
            if Path(path) == locked:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return scandir(path)

        with patch.object(os, "scandir", side_effect=scan_folder):
            found = self.problems()
        self.assertEqual(len(found), 3)
        self.assertEqual(
            found[0], f"gone/old.py: listed in {spdx.BASELINE_NAME} but not a checked source file"
        )
        self.assertTrue(found[1].startswith("locked: could not read the folder"))
        self.assertIn("open/new.py", found[2])

    def test_vendor_directory_is_skipped(self):
        self.baseline()
        self.write("web/vendor/library.js", "// upstream code\n")
        self.assertEqual(self.problems(), [])

    def test_unreadable_baseline_stops_the_scan(self):
        self.write("new.py", "pass\n")
        baseline_path = self.root / spdx.BASELINE_NAME
        self.write(spdx.BASELINE_NAME, "")
        baseline_path.write_bytes(b"old.py\n\xff\xfe\n")
        self.assertEqual(
            self.problems(),
            [f"{spdx.BASELINE_NAME}: could not read the baseline file (invalid start byte)"],
        )
        denied = PermissionError(errno.EACCES, "Permission denied", str(baseline_path))
        with patch.object(Path, "read_text", side_effect=denied):
            self.assertEqual(
                self.problems(),
                [f"{spdx.BASELINE_NAME}: could not read the baseline file (Permission denied)"],
            )

    # Rule 3: the expected license comes from the PARTS table.
    def test_parts_table_is_imported_not_copied(self):
        self.assertIs(spdx.load_parts(), spdx.load_parts())
        self.assertEqual(
            {part: spec[1] for part, spec in license_files.PARTS.items()},
            spdx.part_licenses(),
        )

    def test_every_part_expects_its_own_license(self):
        for part, spec in license_files.PARTS.items():
            with self.subTest(part=part):
                self.assertEqual(spdx.expected_license(f"{part}/module/file.py"), spec[1])

    def test_nested_part_wins_over_its_parent(self):
        self.assertEqual(
            spdx.expected_license("identity/keycloak/event-listener/hook.sh"),
            license_files.PARTS["identity/keycloak/event-listener"][1],
        )
        self.assertEqual(
            spdx.expected_license("identity/keycloak/bin/kc.sh"),
            license_files.PARTS["identity/keycloak"][1],
        )

    def test_file_outside_every_part_expects_the_root_license(self):
        self.assertEqual(spdx.expected_license("dev/tool.py"), "MIT")
        self.assertEqual(spdx.expected_license("apps/press_tr_extra/x.py"), "MIT")

    def test_file_in_a_part_carries_that_license(self):
        self.baseline()
        self.write("apps/press_tr/press_tr/api.py", "# SPDX-License-Identifier: AGPL-3.0\n")
        self.assertEqual(self.problems(), [])

    # Rule 4: baseline files pass without a header.
    def test_baseline_file_without_header_passes(self):
        self.baseline("old.py")
        self.write("old.py", "print('old')\n")
        self.assertEqual(self.problems(), [])

    def test_baseline_ignores_comments_and_blank_lines(self):
        self.write(spdx.BASELINE_NAME, "# header\n\nold.py\n")
        self.write("old.py", "print('old')\n")
        self.assertEqual(self.problems(), [])

    # Rule 5: a new file without a header fails, a wrong license fails.
    def test_new_file_without_header_fails(self):
        self.baseline()
        self.write("new.py", "print('new')\n")
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("new.py", found[0])

    def test_wrong_license_fails(self):
        self.baseline()
        self.write("apps/press_tr/press_tr/api.py", MIT_HEADER)
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("AGPL-3.0", found[0])

    def test_wrong_license_fails_even_for_a_baseline_file(self):
        self.baseline("apps/press_tr/press_tr/api.py")
        self.write("apps/press_tr/press_tr/api.py", MIT_HEADER)
        self.assertEqual(len(self.problems()), 1)

    # Rule 6: a stale baseline line fails.
    def test_baseline_path_missing_from_disk_fails(self):
        self.baseline("gone.py")
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("gone.py", found[0])

    def test_baseline_path_that_gained_a_header_fails(self):
        self.baseline("fixed.py")
        self.write("fixed.py", MIT_HEADER)
        found = self.problems()
        self.assertEqual(len(found), 1)
        self.assertIn("fixed.py", found[0])

    def test_missing_baseline_file_fails(self):
        self.write("tool.py", MIT_HEADER)
        self.assertEqual(len(self.problems()), 1)

    # Rule 7: only the listed suffixes are checked, skipped folders are one list.
    def test_only_listed_suffixes_are_checked(self):
        self.assertEqual(spdx.SUFFIXES, (".py", ".js", ".ts", ".tsx", ".sh"))
        self.baseline()
        self.write("notes.md", "text\n")
        self.write("page.html", "<p>text</p>\n")
        self.write("config.json", "{}\n")
        for suffix in spdx.SUFFIXES:
            self.write(f"src/file{suffix}", "nothing\n")
        self.assertEqual(len(self.problems()), len(spdx.SUFFIXES))

    def test_skipped_folders_are_not_checked(self):
        self.assertIsInstance(spdx.SKIP_DIRS, frozenset)
        self.baseline()
        for name in spdx.SKIP_DIRS:
            self.write(f"part/{name}/copied.js", "nothing\n")
        self.assertEqual(self.problems(), [])

    # Rule 8 is this file. The real repository must also pass.
    def test_repository_passes(self):
        self.assertEqual(spdx.check(ROOT), [])


if __name__ == "__main__":
    unittest.main()
