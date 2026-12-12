# SPDX-License-Identifier: MIT
"""New source files carry an SPDX license header (G-118).

Every rule of dev/licenses/check_spdx.py has a test here. Each test builds a small repository in a
temporary folder and calls the check as a function.
"""

import importlib.util
import json
import os
import subprocess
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
        allowed = spdx.read_baseline(self.root) or set()
        with patch.object(spdx, "reviewed_paths", return_value=allowed):
            return spdx.check(self.root, base_ref="HEAD")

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

    def test_python_docstring_example_is_ignored(self):
        self.baseline()
        for header, example, count in [(MIT_HEADER, "Apache-2.0", 0), ("", "MIT", 1)]:
            with self.subTest(header=header):
                docstring = f'"""Examples\n# SPDX-License-Identifier: {example}\n"""\n'
                self.write("tool.py", header + docstring)
                self.assertEqual(len(self.problems()), count)

    def test_shell_header_requires_a_shell_comment(self):
        self.baseline()
        for source in (
            "// SPDX-License-Identifier: MIT\n",
            "printf '%s' 'text\n" + MIT_HEADER + "'\n",
            "printf $'it\\'s an example\n" + MIT_HEADER + "'\n",
            "cat <<-'END'\n" + MIT_HEADER + "\tEND\n",
            "printf word\\\n" + MIT_HEADER,
        ):
            with self.subTest(source=source):
                self.write("script.sh", source)
                self.assertEqual(len(self.problems()), 1)

    def test_shell_arithmetic_shift_is_not_a_heredoc(self):
        self.baseline()
        conflict = "# SPDX-License-Identifier: Apache-2.0\n"
        for source, count in (
            ("mask=$((1 << 3))\n" + MIT_HEADER, 0),
            ("mask=$((1<<3))\n" + MIT_HEADER, 0),
            (MIT_HEADER + "mask=$((1 << 3))\n" + conflict, 1),
            ("((mask = 1 << 3))\n" + MIT_HEADER, 0),
            (MIT_HEADER + "((mask <<= 2))\n" + conflict, 1),
            ("for ((i = 1 << 2; i < 9; i++)); do :; done\n" + MIT_HEADER, 0),
            ("mask=$[1 << 3]\n" + MIT_HEADER, 0),
            ("x=$((a[1] << (2 + 1)))\n" + MIT_HEADER, 0),
            ("x=$((1 << 3)); cat <<EOF\n# SPDX-License-Identifier: BAD\nEOF\n" + MIT_HEADER, 0),
        ):
            with self.subTest(source=source):
                self.write("script.sh", source)
                self.assertEqual(len(self.problems()), count)

    def test_shell_comment_after_heredoc_passes(self):
        self.baseline()
        self.write("script.sh", "cat <<EOF\n# SPDX-License-Identifier: BAD\nEOF\n" + MIT_HEADER)
        self.assertEqual(self.problems(), [])

    def test_web_headers_follow_comment_context(self):
        marker = "SPDX-License-Identifier: MIT"
        cases = (
            (".js", f"const s = `text\n// {marker}\n`;", []),
            (".ts", f"const s = 'text\\\n// {marker}';", []),
            (".tsx", f"const el = <div>\n// {marker}\n</div>;", []),
            (".js", f"const a = 1\n * {marker}", []),
            (".js", f"/**\n * {marker}\n */", ["MIT"]),
            (".ts", f"/*\n{marker}\n*/", ["MIT"]),
            (".ts", f"const n = 1;\n// {marker}", ["MIT"]),
            (".tsx", f"const el = <div/>;\n// {marker}", ["MIT"]),
            (".tsx", f"const id = <T,>(x: T) => x;\n// {marker}", ["MIT"]),
            (
                ".tsx",
                f"// {marker}\nconst id = <T,>(x: T) => x;\n// SPDX-License-Identifier: Apache-2.0",
                ["MIT", "Apache-2.0"],
            ),
            (".tsx", f"const id = <T extends object>(x: T) => x;\n// {marker}", ["MIT"]),
            (".tsx", f"const id = <const T, U = T>(x: T) => x;\n// {marker}", ["MIT"]),
            (".tsx", f"const el = <T extends=\"a\">\n// {marker}\n</T>;", []),
            (".tsx", f"const id = <T\n,>(x: T) => x;\n// {marker}", ["MIT"]),
            (".tsx", f"const el = <T extends disabled>\n// {marker}\n</T>;", []),
            (".tsx", f"const el = <T>\n// {marker}\n</T>;", []),
        )
        for suffix, source, expected in cases:
            with self.subTest(source=source):
                path = self.write("source" + suffix, source)
                self.assertEqual(list(spdx.header_licenses(path)), expected)

    def test_inline_mention_is_not_a_header(self):
        self.baseline()
        self.write("tool.py", "pass  # SPDX-License-Identifier: MIT\n")
        self.assertEqual(len(self.problems()), 1)

    def test_wrong_second_header_fails(self):
        self.baseline()
        self.write("tool.py", MIT_HEADER + "# SPDX-License-Identifier: Apache-2.0\n")
        self.assertEqual(len(self.problems()), 1)

    def test_vendor_directory_is_skipped(self):
        self.baseline()
        self.write("web/vendor/library.js", "// upstream code\n")
        self.assertEqual(self.problems(), [])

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

    def test_default_check_reads_review_base_for_any_repository(self):
        self.baseline("new.py")
        self.write("new.py", "pass\n")
        with patch.object(spdx, "review_base", return_value="HEAD"), patch.object(
            spdx, "reviewed_paths", return_value=set()
        ):
            self.assertTrue(any("new.py" in problem for problem in spdx.check(self.root)))

    def test_baseline_can_only_shrink_from_review_base(self):
        self.baseline("old.py", "fixed.py")
        self.write("old.py", "pass\n")
        self.write("fixed.py", "pass\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", "test base"], cwd=self.root, check=True,
        )
        self.write("fixed.py", MIT_HEADER)
        self.baseline("old.py")
        self.assertEqual(spdx.check(self.root, base_ref="HEAD"), [])
        self.write("new.py", "pass\n")
        self.baseline("old.py", "new.py")
        problems = spdx.check(self.root, base_ref="HEAD")
        self.assertEqual(len(problems), 1)
        self.assertIn("new.py", problems[0])
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.root, check=True, capture_output=True, text=True,
        ).stdout.strip()
        # The default entry point, without a remote, compares against the committed baseline.
        events = (None, {}, {"ref": "refs/heads/main"}, {"before": "0" * 40}, {"before": head})
        for event in events:
            with self.subTest(event=event), tempfile.TemporaryDirectory() as folder:
                environment = {key: value for key, value in os.environ.items()
                               if key != "GITHUB_EVENT_PATH"}
                if event is not None:
                    event_path = Path(folder) / "event.json"
                    event_path.write_text(json.dumps(event), encoding="utf-8")
                    environment["GITHUB_EVENT_PATH"] = str(event_path)
                with patch.dict(os.environ, environment, clear=True):
                    expected = head if event and event.get("before") == head else "HEAD"
                    self.assertEqual(spdx.review_base(self.root), expected)
                    self.assertEqual(spdx.check(self.root), problems)

        # Once the target ref exists, a newer local commit cannot enlarge the allowance.
        subprocess.run(["git", "update-ref", "refs/remotes/origin/main", head],
                       cwd=self.root, check=True)
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "commit", "-qm", "expanded baseline"], cwd=self.root, check=True,
        )
        event_path = self.root / "event.json"
        for event in ({}, {"before": "0" * 40}, {"pull_request": {"base": {"sha": head}}}):
            with self.subTest(target_event=event):
                event_path.write_text(json.dumps(event), encoding="utf-8")
                with patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event_path)}):
                    self.assertEqual(spdx.check(self.root), problems)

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
        self.baseline("apps/hrms_tr/hrms_tr/api.py")
        self.write("apps/hrms_tr/hrms_tr/api.py", MIT_HEADER)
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
