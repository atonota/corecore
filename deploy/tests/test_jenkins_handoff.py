"""The Jenkins handoff note names the environment approver by role, never by person.

Decision of 26 November 2026: one person approves every change on a remote server. The repository
does not hold that person's name. The note docs/handoff/jenkins-credentials.md calls the
person "ortam onaylayıcısı", asks for that approval before steps that reach a remote server, does
not use the older wording "ortamın sorumlusundan" and does not list the server fee as an open item:
the fee is approved.

Person names are checked with the release residue scanner (dev/tests/test_release_residue.py),
so the list of names stays in one place and only as digests.
"""

import importlib.util
import re
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
BACKEND = DEPLOY.parent
NOTE = BACKEND / "docs" / "handoff" / "jenkins-credentials.md"
RESIDUE = BACKEND / "dev" / "tests" / "test_release_residue.py"

APPROVER = "ortam onaylayıcısı"
OLD_WORDING = "ortamın sorumlusundan"
# A line that names the fee and calls it undecided, waiting or open.
OPEN_FEE = re.compile(
    r"(?i)ücret\w*\b.*\b(?:açık|bekl\w*|onaylanmadı|netleş\w*|karar\w*)"
    r"|(?i:açık|bekl\w*|karar\w*)\b.*\bücret"
)
# Steps that reach the rc or prod server must ask the approver first.
REMOTE_STEP = re.compile(r"`(?:rc|prod)`|\b(?:rc|prod)\b ortam")
APPROVAL = "ortam onaylayıcısından onay alın"


def residue_scanner():
    spec = importlib.util.spec_from_file_location("release_residue", RESIDUE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.scan_text


def open_fee_lines(text):
    """Return the lines that list the server fee as an open item."""
    return [line.strip() for line in text.splitlines() if OPEN_FEE.search(line)]


def person_name_lines(text):
    return [line for kind, line in residue_scanner()(NOTE.name, text) if kind == "person-name"]


class EnvironmentApprover(unittest.TestCase):
    def setUp(self):
        self.text = NOTE.read_text()

    def test_note_names_the_environment_approver(self):
        self.assertIn(APPROVER, self.text)

    def test_note_does_not_use_the_old_wording(self):
        self.assertNotIn(OLD_WORDING, self.text)

    def test_note_holds_no_person_name(self):
        self.assertEqual(person_name_lines(self.text), [])

    def test_note_does_not_list_the_fee_as_open(self):
        self.assertEqual(open_fee_lines(self.text), [])

    def test_every_rc_and_prod_step_asks_the_approver(self):
        steps = [line for line in self.text.splitlines()
                 if re.match(r"\d+\. ", line) and REMOTE_STEP.search(line)]
        self.assertTrue(steps, "the note has no numbered step for rc or prod")
        for step in steps:
            self.assertIn(APPROVAL, step)


class JenkinsJobSources(unittest.TestCase):
    def test_each_jenkinsfile_has_a_source_row(self):
        self.assert_jenkins_job_sources(NOTE.read_text(encoding="utf-8"))

    def test_conflicting_source_row_is_rejected_with_or_without_leading_pipe(self):
        text = NOTE.read_text(encoding="utf-8")
        last_row = (
            "| `atonota-delivery/atonota-web` | `atonota/corecore` | "
            "`deploy/jenkins/web.Jenkinsfile` |"
        )
        conflict = (
            "`atonota-delivery/atonota-backend` | `atonota/corecore-web` | "
            "`deploy/jenkins/backend.Jenkinsfile` |"
        )
        self.assertIn(last_row, text)
        for prefix in ("| ", ""):
            with self.subTest(leading_pipe=bool(prefix)):
                modified = text.replace(last_row, f"{last_row}\n{prefix}{conflict}", 1)
                with self.assertRaisesRegex(AssertionError, "atonota/corecore-web"):
                    self.assert_jenkins_job_sources(modified)

    def test_source_row_with_extra_edge_pipe_is_rejected(self):
        text = NOTE.read_text(encoding="utf-8")
        row = (
            "| `atonota-delivery/atonota-backend` | `atonota/corecore` | "
            "`deploy/jenkins/backend.Jenkinsfile` |"
        )
        self.assertIn(row, text)
        for shifted in ("|" + row, row + "|"):
            with self.subTest(row=shifted):
                modified = text.replace(row, shifted, 1)
                with self.assertRaisesRegex(AssertionError, "4 != 3"):
                    self.assert_jenkins_job_sources(modified)

    def assert_jenkins_job_sources(self, text):
        jenkinsfiles = sorted(DEPLOY.glob("jenkins/*Jenkinsfile"))
        self.assertTrue(jenkinsfiles, "no Jenkinsfiles found under deploy/jenkins")
        lines = iter(text.splitlines())
        header = "| Jenkins işi | Kaynak depo | Jenkinsfile yolu |"
        self.assertIn(header, lines)
        self.assertEqual(next(lines, None), "| --- | --- | --- |")

        rows = []
        for line in lines:
            line = line.strip()
            if not line:
                break
            row = line.removeprefix("|").removesuffix("|")
            cells = tuple(cell.strip().strip("`") for cell in row.split("|"))
            self.assertEqual(len(cells), 3, line)
            rows.append(cells)

        self.assertSetEqual(
            {path for _, _, path in rows},
            {path.relative_to(BACKEND).as_posix() for path in jenkinsfiles},
        )
        self.assertCountEqual(
            rows,
            [
                ("atonota-delivery/atonota-backend", "atonota/corecore",
                 "deploy/jenkins/backend.Jenkinsfile"),
                ("atonota-delivery/atonota-promote", "atonota/corecore",
                 "deploy/jenkins/promote.Jenkinsfile"),
                ("atonota-release/atonota-promote", "atonota/corecore",
                 "deploy/jenkins/promote.Jenkinsfile"),
                ("atonota-delivery/atonota-web", "atonota/corecore",
                 "deploy/jenkins/web.Jenkinsfile"),
            ],
        )

    def test_note_does_not_point_to_frappesetup(self):
        self.assertNotRegex(NOTE.read_text(encoding="utf-8"), r"(?i)\bfrappesetup\b")

    def test_jenkinsfiles_do_not_point_to_frappesetup(self):
        for path in sorted(DEPLOY.glob("jenkins/*Jenkinsfile")):
            with self.subTest(path=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)\bfrappesetup\b")


class ChecksFire(unittest.TestCase):
    """Synthetic samples prove each check finds what it looks for."""

    def test_open_fee_check(self):
        self.assertEqual(len(open_fee_lines("Sunucu ücreti henüz açık konu.")), 1)
        self.assertEqual(len(open_fee_lines("Ücret kararı bekleniyor.")), 1)
        self.assertEqual(open_fee_lines("Bir anahtar yalnız kendi ortamını açar."), [])

    def test_remote_step_check(self):
        self.assertTrue(REMOTE_STEP.search("3. `prod` ortamına geçin."))
        self.assertIsNone(REMOTE_STEP.search("3. Ajanı hazırlayın."))


if __name__ == "__main__":
    unittest.main()
