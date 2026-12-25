# SPDX-License-Identifier: MIT
"""Living Markdown documents must not use the old repository prefix on internal paths (AJA-4163).

The old frappesetup repository kept this code under a subfolder. In this repository the code sits
at the root, so internal file paths in living documents must start from the root. Historical
records, external links and bare mentions of the old folder itself keep their original wording.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The old folder name. test_repo_layout.py rejects the name with a slash in code files.
OLD_FOLDER = "backend"
OLD_PREFIX = f"{OLD_FOLDER}/"
HISTORICAL_PREFIXES = ("docs/decisions/", "docs/evidence/")
HISTORICAL_FILES = frozenset({"docs/standards/KARARLAR.md", "e2e/keycloak-delivery-result.md"})
RECORD_FILE = "PROJECT-RECORD.md"
RECORD_HISTORY_HEADING = "## Proje sahibinin kararları"
SKIPPED_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".pytest_cache"}
)
EXTERNAL_LINK = re.compile(r"https?://[^\s)\"`>]+")
INTERNAL_OLD_PATH = re.compile(
    rf"(?:\$PWD/|/path/to/repo/|(?<![A-Za-z0-9_./-])){OLD_FOLDER}/[A-Za-z0-9_./*-]+"
)


def markdown_documents():
    paths = []
    for candidate in sorted(ROOT.rglob("*.md")):
        relative = candidate.relative_to(ROOT)
        if SKIPPED_DIRS.isdisjoint(relative.parts):
            paths.append(relative.as_posix())
    return paths


def living_lines(relative, text):
    if relative.startswith(HISTORICAL_PREFIXES) or relative in HISTORICAL_FILES:
        return []
    selected = []
    for number, line in enumerate(text.splitlines(), 1):
        if relative == RECORD_FILE and line.startswith(RECORD_HISTORY_HEADING):
            break
        selected.append((number, line))
    return selected


def old_internal_paths(line):
    without_links = EXTERNAL_LINK.sub("", line)
    return [match.group(0) for match in INTERNAL_OLD_PATH.finditer(without_links)]


class DocumentBackendPathTests(unittest.TestCase):
    def test_living_documents_do_not_use_the_old_prefix(self):
        problems = []
        for relative in markdown_documents():
            text = (ROOT / relative).read_text(encoding="utf-8")
            for number, line in living_lines(relative, text):
                for found in old_internal_paths(line):
                    problems.append(f"{relative}:{number}: {found}")
        self.assertEqual(problems, [])

    def test_detector_catches_internal_paths_and_skips_allowed_mentions(self):
        for sample in (
            f"Run `{OLD_PREFIX}dev/bin/start` from the root.",
            f'export PRESS_ENV_FILE="$PWD/{OLD_PREFIX}dev/press/.env.example"',
            f"sh /path/to/repo/{OLD_PREFIX}dev/press/check_unpatched_runtime.sh",
            f"shellcheck -x -P {OLD_PREFIX}deploy/bin:{OLD_PREFIX}deploy/remote",
        ):
            with self.subTest(sample=sample):
                self.assertTrue(old_internal_paths(sample))

        for allowed in (
            f"https://example.test/repo/blob/{OLD_FOLDER}/docs/mobile.md",
            f"https://example.test/repo/blob/main/{OLD_PREFIX}docs/0021.md",
            f"Repository name: example/{OLD_FOLDER}.",
            f"Credential path: deploy/{OLD_PREFIX}secret.",
            f"This scan is not limited to `{OLD_PREFIX}`.",
        ):
            with self.subTest(allowed=allowed):
                self.assertEqual(old_internal_paths(allowed), [])

    def test_project_record_checks_only_living_sections(self):
        sample = "\n".join(
            [
                "## Denetim komutları",
                f"| Lint | `{OLD_PREFIX}dev/bin/ruff` | Root |",
                RECORD_HISTORY_HEADING,
                f"- **D-2.** Code sat in `{OLD_PREFIX}apps/`.",
            ]
        )
        checked = living_lines(RECORD_FILE, sample)
        self.assertEqual([number for number, _ in checked], [1, 2])


if __name__ == "__main__":
    unittest.main()
