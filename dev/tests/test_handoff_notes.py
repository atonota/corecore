"""The operations handoff notes must exist and point only at files that exist.

The notes moved from the old frappesetup branch pc/handoff-ops-release (AJA-2454). The old
repository kept the code under a "backend/" folder; this repository keeps it at the root. The
test checks that:

- every operations note is in docs/handoff,
- every Markdown link in a handoff note opens an existing file (a task tracker link is not a file),
- every repository path in backticks in an operations note exists,
- no operations note uses the old "backend/" prefix,
- no operations note names a commit code, because the code may not be on main.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HANDOFF = ROOT / "docs" / "handoff"
OPERATIONS_NOTES = (
    "capacity-monitoring.md",
    "data-assurance-gate.md",
    "release-and-deploy.md",
    "security-advisories.md",
    "staging-e2e.md",
)

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
CODE = re.compile(r"`([^`\n]+)`")
SHELL_BLOCK = re.compile(r"```sh\n(.*?)```", re.S)
TOP_FOLDERS = ("apps/", "contracts/", "deploy/", "dev/", "docs/", "e2e/", "identity/", "libs/")
COMMIT = re.compile(r"\b[0-9a-f]{7,40}\b")
OLD_PREFIX = re.compile(r"(?<![\w/.-])backend/[\w./-]*")
# A task tracker link such as /AJA/issues/AJA-3656 names a task, not a file.
TRACKER_LINK = re.compile(r"^/[A-Z]+/issues/[A-Z]+-\d+$")


def relative_links(text):
    for target in LINK.findall(text):
        if "://" in target or target.startswith(("#", "mailto:")):
            continue
        yield target.split("#", 1)[0]


def link_files(note, text):
    """Files the links of a note open. A link that starts with / opens from the repository root."""
    for target in relative_links(text):
        if not target or TRACKER_LINK.match(target):
            continue
        if target.startswith("/"):
            yield ROOT / target.lstrip("/")
        else:
            yield note.parent / target


def code_paths(text):
    """Repository paths in backticks and in shell blocks, also inside commands."""
    spans = CODE.findall(text) + SHELL_BLOCK.findall(text)
    for word in " ".join(spans).split():
        if word.startswith(TOP_FOLDERS) and "<" not in word:
            yield word


class HandoffNotes(unittest.TestCase):
    def test_operations_notes_exist(self):
        for name in OPERATIONS_NOTES:
            with self.subTest(note=name):
                self.assertTrue((HANDOFF / name).is_file())

    def test_link_targets_resolve_from_the_note_or_the_root(self):
        """A root link opens from the repository root. A task tracker link is not a file."""
        note = HANDOFF / "sample.md"
        text = "[a](capacity-monitoring.md#x) [b](/docs/handoff/staging-e2e.md) [c](/AJA/issues/AJA-3656)"
        self.assertEqual(
            list(link_files(note, text)),
            [HANDOFF / "capacity-monitoring.md", ROOT / "docs/handoff/staging-e2e.md"],
        )
        self.assertEqual(list(link_files(note, "[d](/docs/missing.md)")), [ROOT / "docs/missing.md"])

    def test_relative_links_open_existing_files(self):
        problems = []
        for note in sorted(HANDOFF.glob("*.md")):
            for path in link_files(note, note.read_text()):
                if not path.exists():
                    problems.append(f"{note.name}: {path.relative_to(ROOT)}")
        self.assertEqual(problems, [])

    def test_code_paths_exist_without_the_old_prefix(self):
        problems = []
        for name in OPERATIONS_NOTES:
            path = HANDOFF / name
            if not path.is_file():
                continue
            text = path.read_text()
            problems += [f"{name}: {word}" for word in OLD_PREFIX.findall(text)]
            for word in code_paths(text):
                if not (ROOT / word).exists():
                    problems.append(f"{name}: {word}")
        self.assertEqual(problems, [])

    def test_no_commit_codes(self):
        problems = []
        for name in OPERATIONS_NOTES:
            path = HANDOFF / name
            if path.is_file():
                problems += [f"{name}: {code}" for code in COMMIT.findall(path.read_text())]
        self.assertEqual(problems, [])


def rollback_section():
    text = (HANDOFF / "release-and-deploy.md").read_text()
    start = text.index("## Geri alma adımları")
    end = text.index("\n## ", start + 1)
    return text[start:end]


class RollbackSteps(unittest.TestCase):
    """The rollback steps must match deploy/remote/rollback and deploy/remote/apply (PR #95 review)."""

    def test_restore_is_decided_before_the_first_rollback(self):
        # A plain rollback clears backend-pending and moves backend-current. A later
        # rollback-restore then aims at the wrong release, so the choice comes first.
        section = rollback_section()
        decision = section.index("`rollback-restore`")
        first_action = section.index("`ACTION`")
        self.assertLess(decision, first_action)

    def test_an_early_phase_still_clears_the_pending_release(self):
        # apply refuses another release while backend-pending exists.
        section = rollback_section()
        self.assertIn("`backend-pending`", section)
        self.assertIn("--failed", section)

    def test_resume_from_migrating_runs_the_migration_again(self):
        # apply runs bench migrate for every site when resume starts in phase migrating.
        section = rollback_section()
        self.assertNotIn("yeniden taşınmaz", section)
        self.assertIn("`bench migrate`", section)


if __name__ == "__main__":
    unittest.main()
