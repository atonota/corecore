"""Tests for the PR text name guard (white label, owner's order of 1 December 2026).

The guard reads the pull request title and the messages of the pull request's own commits.
It fails when a word, a hyphen part or a short phrase matches a SHA-256 hash in hashes.json.
The repository is public, so these tests never write a listed name in clear text.
They build a throwaway hash list from made-up words instead.
"""

import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SCRIPT = HERE / "check_pr_text.py"
HASHES = HERE / "hashes.json"
REPO = HERE.parents[1]
WORKFLOW = REPO / ".github/workflows/name-guard.yml"

# Optional local list of the clear terms. It lives outside the repository and never in CI.
CLEAR_TERMS = Path(os.environ.get("NAME_GUARD_TERMS", "/nonexistent/name-guard-terms.json"))


def load_guard():
    spec = importlib.util.spec_from_file_location("check_pr_text", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Made-up words that stand in for the real names.
FAKE = {
    "F1 çatı adı": ["zorbaframe", "zorba-cloud"],
    "F5 kimlik ürünü": ["kilitpro"],
    "F3 kiracı aracı": ["over zorbaq"],
}


def fake_list(path: Path) -> None:
    families = {}
    for label, terms in FAKE.items():
        families[label] = {"hashes": sorted({sha(v) for t in terms for v in guard.variants(t)})}
    path.write_text(json.dumps({"families": families}), encoding="utf-8")


class PrRepo:
    """A throwaway Git repository with a base commit and pull request commits."""

    def __init__(self, test: unittest.TestCase):
        workspace = tempfile.TemporaryDirectory()
        test.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "guard-test")
        self.git("config", "user.email", "guard-test@example.invalid")
        self.git("config", "core.hooksPath", "/dev/null")

    def git(self, *args: str) -> str:
        command = ["git", "-C", str(self.root), *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


guard = load_guard()


class GuardTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.list_path = Path(workspace.name) / "hashes.json"
        fake_list(self.list_path)
        self.families = guard.load_families(self.list_path)

    def labels(self, text: str) -> list:
        return guard.scan_text(text, self.families)

    def run_main(self, *args: str, env: dict | None = None) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        old = dict(os.environ)
        os.environ.update(env or {})
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = guard.main(["--hashes", str(self.list_path), *args])
        finally:
            os.environ.clear()
            os.environ.update(old)
        return code, out.getvalue(), err.getvalue()

    # Acceptance 1: a listed name in the title fails.
    def test_title_with_name_fails(self):
        code, _, err = self.run_main("--title-env", "T", env={"T": "Add the Zorbaframe login page"})
        self.assertEqual(code, 1)
        self.assertIn("F1 çatı adı bulundu.", err)

    # Acceptance 2: a listed name in a commit message of the pull request fails.
    def test_commit_message_with_name_fails(self):
        repo = PrRepo(self)
        base = repo.commit("Start")
        repo.commit("Clean change")
        head = repo.commit("Fix the token\n\nThe kilitpro realm needs a new client.")
        code, _, err = self.run_main("--repo", str(repo.root), "--base", base, "--head", head)
        self.assertEqual(code, 1)
        self.assertIn("F5 kimlik ürünü bulundu.", err)
        self.assertIn(head[:12], err)

    # Acceptance 3: a clean title and clean messages pass.
    def test_clean_title_and_messages_pass(self):
        repo = PrRepo(self)
        base = repo.commit("Start")
        head = repo.commit("Add the tenant settings page (AJA-1)")
        code, out, err = self.run_main(
            "--repo", str(repo.root), "--base", base, "--head", head, "--title-env", "T",
            env={"T": "Tenant settings page"},
        )
        self.assertEqual(code, 0, err)
        self.assertIn("1 commit", out)

    # Only the pull request's own commits count. The history before the base stays as it is.
    def test_history_before_base_is_not_scanned(self):
        repo = PrRepo(self)
        repo.commit("Old work on zorbaframe")
        base = repo.commit("Later clean work")
        head = repo.commit("New clean work")
        code, _, err = self.run_main("--repo", str(repo.root), "--base", base, "--head", head)
        self.assertEqual(code, 0, err)

    # Acceptance 5: the error names the family, never the word.
    def test_error_hides_the_name(self):
        code, _, err = self.run_main("--title-env", "T", env={"T": "zorbaframe and kilitpro"})
        self.assertEqual(code, 1)
        self.assertNotIn("zorbaframe", err.lower())
        self.assertNotIn("kilitpro", err.lower())
        self.assertIn("F1 çatı adı bulundu.", err)
        self.assertIn("F5 kimlik ürünü bulundu.", err)

    def test_hyphen_parts_and_joined_forms_are_found(self):
        self.assertEqual(self.labels("pc/aja1-kilitpro-theme"), ["F5 kimlik ürünü"])
        self.assertEqual(self.labels("Zorba Cloud"), ["F1 çatı adı"])
        self.assertEqual(self.labels("zorbacloud"), ["F1 çatı adı"])
        self.assertEqual(self.labels("zorba_cloud"), ["F1 çatı adı"])
        self.assertEqual(self.labels("Zorba-Cloud'a taşındı"), ["F1 çatı adı"])

    def test_phrases_are_found(self):
        self.assertEqual(self.labels("Sites run over Zorbaq now"), ["F3 kiracı aracı"])
        self.assertEqual(self.labels("zorbaq alone is a plain word"), [])

    def test_similar_words_pass(self):
        self.assertEqual(self.labels("zorbaframes kilitprox zorbacloudy"), [])

    def test_variants_cover_joined_hyphen_and_underscore(self):
        forms = set(guard.variants("Zorba-Cloud"))
        self.assertTrue({"zorba-cloud", "zorbacloud", "zorba_cloud", "zorba cloud", "zorba.cloud"} <= forms)

    def test_hash_command_prints_the_hash(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = guard.main(["hash", "Zorbaframe"])
        self.assertEqual(code, 0)
        self.assertIn(sha("zorbaframe"), out.getvalue())

    def test_build_command_writes_only_hashes(self):
        with tempfile.TemporaryDirectory() as workdir:
            terms = Path(workdir) / "terms.json"
            target = Path(workdir) / "out.json"
            terms.write_text(json.dumps({"F1": ["zorbaframe"], "_phrases": {"F3": ["over zorbaq"]}}), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                code = guard.main(["build", "--terms", str(terms), "--out", str(target)])
            self.assertEqual(code, 0)
            text = target.read_text(encoding="utf-8")
            self.assertNotIn("zorba", text)
            families = guard.load_families(target)
            self.assertEqual(guard.scan_text("zorbaframe", families), ["F1 çatı adı"])
            self.assertEqual(guard.scan_text("over zorbaq", families), ["F3 kiracı aracı"])


class HashListTest(unittest.TestCase):
    """Acceptance 4: the committed list holds only labels and SHA-256 hashes."""

    def test_list_holds_only_hashes(self):
        hash_list = json.loads(HASHES.read_text(encoding="utf-8"))
        families = hash_list["families"]
        self.assertEqual(
            sorted(families),
            ["F1 çatı adı", "F2 ERP ürünü", "F3 kiracı aracı", "F4 barındırma sağlayıcısı",
             "F5 kimlik ürünü", "F6 diğer altyapı adı", "F6 yapay zekâ sağlayıcısı"],
        )
        for label, family in families.items():
            self.assertEqual(set(family), {"hashes"}, label)
            self.assertGreater(len(family["hashes"]), 0, label)
            for digest in family["hashes"]:
                self.assertRegex(digest, r"^[0-9a-f]{64}$", label)
            self.assertEqual(family["hashes"], sorted(set(family["hashes"])), label)

    def test_guard_files_hold_no_listed_name(self):
        families = guard.load_families(HASHES)
        for path in [SCRIPT, HASHES, Path(__file__), WORKFLOW]:
            with self.subTest(path=path.name):
                self.assertEqual(guard.scan_text(path.read_text(encoding="utf-8"), families), [])

    @unittest.skipUnless(CLEAR_TERMS.is_file(), "the clear term list exists only on the owner's machine")
    def test_every_clear_term_is_found(self):
        families = guard.load_families(HASHES)
        terms = json.loads(CLEAR_TERMS.read_text(encoding="utf-8"))
        for key, values in terms.items():
            if key == "_phrases":
                values = [v for group in values.values() for v in group]
            for term in values:
                for form in guard.variants(term):
                    with self.subTest(form=sha(form)[:12]):
                        self.assertNotEqual(guard.scan_text(f"Update {form} setup", families), [])


class WorkflowTest(unittest.TestCase):
    def test_workflow_runs_the_guard_safely(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertRegex(text, r"types:\s*\[opened, edited, synchronize, reopened\]")
        self.assertIn("python -I -m unittest discover -s dev/name_guard/tests", text)
        self.assertIn("PR_TITLE: ${{ github.event.pull_request.title }}", text)
        self.assertIn('--title-env PR_TITLE', text)
        self.assertIn("fetch-depth: 0", text)
        # The title is untrusted text. It must reach the script through an environment variable only.
        for line in text.splitlines():
            if "github.event.pull_request.title" in line:
                self.assertRegex(line.strip(), r"^PR_TITLE: ")
        for ref in re.findall(r"uses: (\S+)", text):
            self.assertRegex(ref, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
