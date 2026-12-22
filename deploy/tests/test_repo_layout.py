"""The code sits at the root of the atonota/corecore repository (AJA-1524, AJA-1587, AJA-4605).

The old frappesetup repository kept this code under a backend/ folder. Paths that still start with
backend/ point to a folder that no longer exists. These tests run with the standard library only:

    python3 -I -m unittest discover -s deploy/tests
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JENKINS = ROOT / "deploy" / "jenkins"
JENKINSFILES = ("backend.Jenkinsfile", "promote.Jenkinsfile", "web.Jenkinsfile")
# The repositories moved to a new organisation and got new names (AJA-4582).
BACKEND_REPOSITORY = "atonota/corecore"
FRONTEND_REPOSITORY = "atonota/corecore-web"
# The names before the move. Jenkins matches the repository address, so they must be gone.
MOVED_NAMES = ("metafrappe/backend", "metafrappe/frontend")
# A path that starts with backend/. Words such as atonota-backend/ or deploy/backend/ do not count.
OLD_PREFIX = re.compile(r"(^|[^a-z_/.-])backend/")
# The acceptance command of AJA-1587, without the paths it excludes itself.
GREP_EXCLUDES = (":!*.md", ":!*.patch", ":!brand-exclusions.txt")
# Lines that keep the old prefix on purpose: (path, text on the line or None for every line, reason).
KEPT = (
    # Gitleaks fingerprints name a commit and the path inside that commit. The commits belong to
    # the old frappesetup history, where the files were under the old folder. Changing the path
    # would break the fingerprint.
    ("dev/security/.gitleaksignore", None, "old commit fingerprints"),
    # The AJA-4563 ledger quotes the commit subjects of the old frappesetup backend branch as written.
    ("docs/evidence/frappesetup-backend-mapping.json", None, "quoted old commit subjects"),
    # This test names the prefix it looks for.
    ("deploy/tests/test_repo_layout.py", None, "the test itself"),
    # The G-128 Press evidence link is pinned to an old frappesetup commit, where the file sat
    # under the old folder (AJA-1673).
    ("dev/bin/check-source-ledger", 'PRESS_EVIDENCE_PATH = "backend/', "pinned old-repository evidence"),
    # This test checks that the Semgrep review lists no file under the old prefix (AJA-1673).
    (
        "deploy/tests/test_moved_config_secrets.py",
        'name.startswith("backend/")',
        "checks the review has no old paths",
    ),
    # This test checks that the review template no longer names the old record path (AJA-3040).
    (
        "deploy/tests/test_review_template.py",
        'assertNotIn("backend/PROJECT-RECORD.md"',
        "checks the template has no old record path",
    ),
    # Decision 0009 records the naming fix that ran in the old frappesetup repository, where the
    # code sat under the old folder. Its commands and dev/naming/docs-rename.patch use the old
    # paths. This test checks the decision text word for word, so it repeats those paths.
    (
        "dev/naming/tests/test_apply_to_branch.py",
        "backend/dev/",
        "quotes the commands of decision 0009",
    ),
    # This test checks that no operations handoff note uses the old prefix (AJA-2454).
    ("dev/tests/test_handoff_notes.py", None, "checks the handoff notes have no old prefix"),
)
# The old folder in the middle of a path, as in $worktree/backend/dev or /suite/backend/e2e.
# The first search skips these, because a slash stands before the folder name (AJA-2827).
OLD_FOLDER_INSIDE = re.compile(r"/backend/")
# The repository address and the Jenkins credential folder are not paths in this checkout.
OTHER_BACKEND_NAMES = ("metafrappe/backend/", "deploy/backend/")
# Links into the old frappesetup repository point to its own history, not to this checkout.
# The G-128 ledger pins such links, and the old repository kept the code under backend/ (AJA-1673).
OLD_REPOSITORY_LINK = re.compile(r"https://github\.com/karacaismail/frappesetup/[^\s\"')]*")
# The old folder as one part of a joined path: worktree / "backend" / "e2e" or join(x, 'backend').
OLD_FOLDER_PART = r"""/ *["']backend["'] */|join\([^)]*["']backend["']"""
# Jenkins writes these folders into the root of its workspace, which is the checkout (AJA-2827).
# Each entry: (folder, Jenkinsfile, text of the step that writes the folder).
JENKINS_OUTPUT = (
    ("release", "backend.Jenkinsfile", "deploy/bin/build-release release/release.json"),
    ("release", "web.Jenkinsfile", "deploy/bin/build-web web release"),
    ("source", "backend.Jenkinsfile", "backend source"),
    ("source", "web.Jenkinsfile", "web source"),
    ("web", "web.Jenkinsfile", "dir('web')"),
    ("alpha-web", "web.Jenkinsfile", "fetch-current alpha web alpha-web"),
    ("server", "promote.Jenkinsfile", "${params.KIND} server"),
    ("archive", "promote.Jenkinsfile", "target: 'archive'"),
    ("resumed", "promote.Jenkinsfile", "resumed/release.json"),
)
# The Semgrep rule ID prefix from the time when the rules sat under the old folder.
OLD_RULE_ID = "backend.dev.security.fixtures."


def old_prefix_lines(text):
    return [line for line in text.splitlines() if OLD_PREFIX.search(line)]


class JenkinsfilePathTests(unittest.TestCase):
    def test_jenkinsfiles_use_root_paths(self):
        for name in JENKINSFILES:
            with self.subTest(name=name):
                text = (JENKINS / name).read_text(encoding="utf-8")
                self.assertEqual(old_prefix_lines(text), [])

    def test_jenkinsfiles_call_the_deploy_scripts_from_the_root(self):
        for name in JENKINSFILES:
            with self.subTest(name=name):
                text = (JENKINS / name).read_text(encoding="utf-8")
                self.assertIn("deploy/bin/deploy ", text)
                self.assertIn("python3 -I deploy/release.py ", text)
                self.assertIn("includes: 'deploy/**,brand.env'", text)

    def test_web_job_fetches_the_frontend_repository(self):
        text = (JENKINS / "web.Jenkinsfile").read_text(encoding="utf-8")
        self.assertIn(f"git url: 'https://github.com/{FRONTEND_REPOSITORY}.git'", text)
        self.assertNotIn("atonota-web.git", text)

    def test_jenkins_setup_notes_name_the_new_repositories(self):
        for name in JENKINSFILES:
            with self.subTest(name=name):
                text = (JENKINS / name).read_text(encoding="utf-8")
                self.assertNotIn("karacaismail/frappesetup", text)
                self.assertNotIn("karacaismail/atonota-web", text)
                for old_name in MOVED_NAMES:
                    self.assertNotIn(old_name, text)
                # The name ends here: atonota/corecore-web does not count as atonota/corecore.
                self.assertRegex(text, re.escape(BACKEND_REPOSITORY) + r"(?![\w-])")

    def test_web_job_notes_name_the_frontend_repository(self):
        text = (JENKINS / "web.Jenkinsfile").read_text(encoding="utf-8")
        self.assertIn(f"Web delivery line of {FRONTEND_REPOSITORY}.", text)
        self.assertIn(f"a push to {FRONTEND_REPOSITORY} main", text)
        self.assertIn(f"checks out {FRONTEND_REPOSITORY} itself", text)


class ReleaseLabelTests(unittest.TestCase):
    def test_image_source_label_names_the_backend_repository(self):
        text = (ROOT / "deploy" / "bin" / "build-release").read_text(encoding="utf-8")
        # The closing quote ends the name, so a longer repository name does not pass.
        self.assertIn(f'org.opencontainers.image.source=https://github.com/{BACKEND_REPOSITORY}")', text)
        self.assertNotIn("frappesetup", text)


class AdvisorySourceTests(unittest.TestCase):
    def test_frontend_dependency_source_names_the_frontend_repository(self):
        path = ROOT / "dev" / "security" / "advisories" / "sources.json"
        sources = json.loads(path.read_text(encoding="utf-8"))["sources"]
        repositories = {source["component"]: source["repository"] for source in sources}
        self.assertEqual(
            repositories["frontend-dependencies"], f"https://github.com/{FRONTEND_REPOSITORY}"
        )


class SecurityAuditRootTests(unittest.TestCase):
    def test_security_scripts_find_the_root_with_git(self):
        for relative in ("dev/bin/security-audit", "dev/security/history-scan"):
            with self.subTest(script=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                self.assertIn('cd "$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"', text)
                self.assertNotIn("../../..", text)
                self.assertEqual(old_prefix_lines(text), [])


class OldRepositoryLinkTests(unittest.TestCase):
    def test_only_the_old_repository_link_is_removed(self):
        line = 'see "https://github.com/karacaismail/frappesetup/blob/abc/backend/x.py" and x/backend/y.py'
        stripped = OLD_REPOSITORY_LINK.sub("", line)
        self.assertNotIn("frappesetup", stripped)
        self.assertTrue(OLD_FOLDER_INSIDE.search(stripped))


def tracked_files_query(*arguments):
    """Run one read-only Git query over the tracked files of this checkout."""
    command = ["git", "-C", str(ROOT), *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=False)


@unittest.skipUnless(shutil.which("git") and (ROOT / ".git").exists(), "needs a Git checkout")
class RepositoryPathTests(unittest.TestCase):
    def test_no_code_file_uses_the_old_prefix(self):
        grep_run = tracked_files_query("grep", "-nE", r"(^|[^a-z_/.-])backend/", "--", *GREP_EXCLUDES)
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = []
        for line in grep_run.stdout.splitlines():
            path = line.split(":", 1)[0]
            if any(path == kept and (text is None or text in line) for kept, text, _ in KEPT):
                continue
            left.append(line[:160])
        self.assertEqual(left, [], f"{len(left)} lines still use the backend/ prefix")

    def test_no_code_file_has_the_old_folder_inside_a_path(self):
        grep_run = tracked_files_query("grep", "-nE", "/backend/", "--", *GREP_EXCLUDES)
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = []
        for line in grep_run.stdout.splitlines():
            path, _, text = line.partition(":")
            if path == "deploy/tests/test_repo_layout.py":
                continue
            for name in OTHER_BACKEND_NAMES:
                text = text.replace(name, "")
            text = OLD_REPOSITORY_LINK.sub("", text)
            if OLD_FOLDER_INSIDE.search(text):
                left.append(line[:160])
        self.assertEqual(left, [], f"{len(left)} lines still have the backend/ folder inside a path")

    def test_the_preview_builds_no_path_with_the_old_folder(self):
        # The merge preview works in a worktree of this repository, so the code sits at its root.
        grep_run = tracked_files_query("grep", "-nE", OLD_FOLDER_PART, "--", "e2e")
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = [line[:160] for line in grep_run.stdout.splitlines()]
        self.assertEqual(left, [], f"{len(left)} lines join a path with the backend folder")

    def test_the_wider_searches_find_the_preview_lines_of_the_old_layout(self):
        # These are the spellings that the first search missed (AJA-2827).
        for line in (
            'dev_dir="$worktree/backend/dev"',
            'docker_preview cp "$suite_dir/." "$container:/suite/backend/e2e/"',
        ):
            with self.subTest(line=line):
                self.assertEqual(old_prefix_lines(line), [])
                self.assertTrue(OLD_FOLDER_INSIDE.search(line))
        for line in ('workspace = worktree / "backend" / "e2e"', "const dev = join(worktree, 'backend', 'dev');"):
            with self.subTest(line=line):
                self.assertTrue(re.search(OLD_FOLDER_PART, line))

    def test_the_browser_container_copies_the_suite_where_the_runner_reads_it(self):
        # run-tests.mjs starts Playwright in the worktree, which is /suite in the container.
        runner = (ROOT / "e2e" / "preview" / "run-tests.mjs").read_text(encoding="utf-8")
        container = (ROOT / "e2e" / "preview" / "run-container.sh").read_text(encoding="utf-8")
        self.assertIn("'test', '-c', 'e2e/playwright.config.ts'", runner)
        self.assertIn("{ cwd: worktree, env: settings }", runner)
        self.assertIn('docker_preview cp "$suite_dir/." "$container:/suite/e2e/"', container)
        self.assertIn("mkdir -p /suite/e2e ", container)
        self.assertIn("node /suite/e2e/preview/container-entry.mjs /suite", container)

    def test_jenkins_output_folders_are_ignored(self):
        # security-audit lists untracked files of the whole checkout. A folder that an earlier
        # build left in the workspace must not reach the secret scan (AJA-2827).
        for folder, jenkinsfile, step in JENKINS_OUTPUT:
            with self.subTest(folder=folder, jenkinsfile=jenkinsfile):
                self.assertIn(step, (JENKINS / jenkinsfile).read_text(encoding="utf-8"))
                ignored = tracked_files_query("check-ignore", "-q", "--no-index", "--", f"{folder}/release.json")
                self.assertEqual(ignored.returncode, 0, f"{folder}/ is not in .gitignore")
        tracked = tracked_files_query("ls-files", "--", *sorted({folder for folder, _, _ in JENKINS_OUTPUT}))
        self.assertEqual(tracked.stdout.splitlines(), [])

    def test_the_preview_packages_folder_is_ignored(self):
        # merge-preview reads Playwright from e2e/node_modules, never from a folder outside the
        # checkout (AJA-2825). The secret scan lists untracked files, so it must not walk the
        # installed packages (AJA-2827).
        preview = (ROOT / "e2e" / "bin" / "merge-preview").read_text(encoding="utf-8")
        self.assertIn('dependencies = SUITE / "node_modules"', preview)
        self.assertNotIn("SUITE.parent /", preview)
        package = "e2e/node_modules/playwright/package.json"
        ignored = tracked_files_query("check-ignore", "-q", "--no-index", "--", package)
        self.assertEqual(ignored.returncode, 0, "e2e/node_modules/ is not in .gitignore")

    def test_no_suppression_comment_names_a_rule_under_the_old_folder(self):
        # Semgrep builds a rule ID from the path of the rule file. The rules moved from the old
        # folder to dev/security/fixtures. A suppression comment with the old ID matches no rule:
        # the strict scan reports an error and the finding comes back (AJA-2812).
        grep_run = tracked_files_query("grep", "-nF", OLD_RULE_ID, "--", ":!deploy/tests/test_repo_layout.py")
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = [line[:160] for line in grep_run.stdout.splitlines()]
        self.assertEqual(left, [], f"{len(left)} lines still name a rule under the old folder")

    def test_no_compiled_python_file_is_tracked(self):
        # A compiled file repeats the text of its source, so the gates scan stale text (AJA-2812).
        listing = tracked_files_query("ls-files", "--", "*.pyc", "*.pyo", "*/__pycache__/*")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(listing.stdout.splitlines(), [])

    def test_no_test_keeps_its_scratch_folder_above_the_repository(self):
        # Under the old folder the repository root was parents[3] of these test files. The code
        # moved one level up, so parents[3] is now the folder above the checkout (AJA-2823).
        grep_run = tracked_files_query(
            "grep", "-nE", r"parents\[3\] / \"\.pane", "--", ":!deploy/tests/test_repo_layout.py"
        )
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = [line[:160] for line in grep_run.stdout.splitlines()]
        self.assertEqual(left, [], f"{len(left)} lines put the scratch folder above the repository")

    def test_no_file_lists_the_tracked_files_of_the_old_folder(self):
        # git ls-files with the old folder as its path returns nothing, so a check that reads
        # that list fails or checks no file (AJA-2823).
        grep_run = tracked_files_query(
            "grep", "-nE", r"ls-files.*['\"]--['\"], *['\"]backend['\"]", "--", ":!deploy/tests/test_repo_layout.py"
        )
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        left = [line[:160] for line in grep_run.stdout.splitlines()]
        self.assertEqual(left, [], f"{len(left)} lines list the tracked files of the old folder")

    def test_every_kept_line_still_exists(self):
        for path, text, _ in KEPT:
            with self.subTest(path=path, text=text):
                content = (ROOT / path).read_text(encoding="utf-8")
                self.assertTrue(text is None or text in content)


class StandardsFolderTests(unittest.TestCase):
    """The rule files sit in docs/standards/ (AJA-1526)."""

    RULE_FILES = (
        "ACIK-ISLER.md",
        "KARARLAR.md",
        "README.md",
        "SURECLER-VE-SONUCLAR.md",
        "frappe-python-disi-standartlari.md",
        "frappe-python-standartlari.md",
        "headless-frontend-standartlari.md",
        "mobile.md",
    )

    def test_decision_record_is_in_docs_standards(self):
        self.assertTrue((ROOT / "docs" / "standards" / "KARARLAR.md").is_file())

    def test_all_rule_files_are_in_docs_standards(self):
        for name in self.RULE_FILES:
            with self.subTest(name=name):
                self.assertTrue((ROOT / "docs" / "standards" / name).is_file())

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_code_files_do_not_name_the_old_folder(self):
        old = "docs/" + "standartlar"
        grep_run = tracked_files_query(
            "grep", "-n", old, "--", "*.py", "*.ts", "*.mjs", "*.json", "*.txt", "*.sh",
        )
        self.assertIn(grep_run.returncode, (0, 1), grep_run.stderr)
        self.assertEqual(grep_run.stdout, "")


class StandardsGuideTests(unittest.TestCase):
    """The radius, security and GILT scope guides sit in docs/standards/ (AJA-5940)."""

    GUIDES = (
        ("radius.md", "# Radius Uyum Yönergesi", "Karar 46"),
        ("frappe-guvenlik-onlemleri.md", "## **Öneri listesi 1**", None),
        ("gilt-kapsami.md", "# GILT kapsamı: gerçek kapsam, MVP altyapısı ve üst yapı", None),
    )

    @staticmethod
    def read(name):
        return (ROOT / "docs" / "standards" / name).read_text(encoding="utf-8")

    def test_every_guide_is_in_docs_standards_with_its_heading(self):
        for name, heading, _ in self.GUIDES:
            with self.subTest(name=name):
                self.assertTrue((ROOT / "docs" / "standards" / name).is_file())
                self.assertIn(heading, self.read(name).splitlines())

    def test_the_readme_links_every_guide(self):
        readme = self.read("README.md")
        for name, _, _ in self.GUIDES:
            with self.subTest(name=name):
                self.assertIn(f"]({name})", readme)

    def test_no_guide_uses_the_old_brand(self):
        old = "ato" + "nota"
        for name, _, _ in self.GUIDES:
            with self.subTest(name=name):
                self.assertNotIn(old, self.read(name).lower())

    def test_no_guide_names_the_old_folder(self):
        old = "docs/" + "standartlar"
        for name, _, _ in self.GUIDES:
            with self.subTest(name=name):
                self.assertNotIn(old, self.read(name))

    def test_a_guide_names_its_new_decision_number(self):
        for name, _, decision in self.GUIDES:
            if decision is None:
                continue
            with self.subTest(name=name):
                numbers = re.findall(r"Karar \d+", self.read(name))
                self.assertEqual(numbers, [decision])

    def test_the_readme_states_the_manual_scan_limit_beside_the_security_guide(self):
        # The guide suggests nightly security tests; AGENTS.md bans scheduled jobs (AJA-5985).
        lines = [
            line
            for line in self.read("README.md").splitlines()
            if "](frappe-guvenlik-onlemleri.md)" in line
        ]
        self.assertEqual(len(lines), 1)
        self.assertIn("elle başlatır", lines[0])
        self.assertIn("AGENTS.md", lines[0])

    def test_a_guide_does_not_claim_a_decision_record_that_is_missing(self):
        # A guide may say its record is in KARARLAR.md only when the record exists (AJA-5985).
        records = self.read("KARARLAR.md")
        for name, _, decision in self.GUIDES:
            if decision is None or f"### {decision}." in records:
                continue
            with self.subTest(name=name):
                text = self.read(name)
                self.assertNotIn(f"dosyasındaki {decision}", text)
                self.assertIn("henüz yazılmadı", text)


class DecisionRecordTests(unittest.TestCase):
    """Decisions 44 to 48 came from the old guide repository with new numbers (AJA-5941)."""

    # (new heading, old number in the guide repository)
    DECISIONS = (
        ("### Karar 44. GILT kuralları onaylandı", 43),
        ("### Karar 45. Varsayılan dil İngiliz İngilizcesi olacak", 44),
        ("### Karar 46. Köşe yuvarlaklığının tek kuralı radius.md yönergesidir", 45),
        ("### Karar 47. Güvenlik yönergesi depoda korunur", 46),
        ("### Karar 48. Kod GitHub'da PR ile birleşir", 47),
    )

    @staticmethod
    def sections():
        text = (ROOT / "docs" / "standards" / "KARARLAR.md").read_text(encoding="utf-8")
        parts = re.split(r"^(?=#{2,3} )", text, flags=re.MULTILINE)
        return {part.splitlines()[0]: part for part in parts if part.startswith("#")}

    def test_every_decision_has_its_new_heading(self):
        sections = self.sections()
        for heading, _ in self.DECISIONS:
            with self.subTest(heading=heading):
                self.assertIn(heading, sections)

    def test_every_decision_names_its_old_number(self):
        sections = self.sections()
        for heading, old in self.DECISIONS:
            with self.subTest(heading=heading):
                self.assertIn(f"Eski yönerge deposunda Karar {old} idi.", sections.get(heading, ""))

    def test_decision_43_is_still_the_brand_decision(self):
        self.assertIn(
            "### Karar 43. Ürün kodu marka adına ve alan adına bağlı olmayacak", self.sections()
        )

    def test_decision_numbers_are_unique_and_in_order(self):
        numbers = [int(n) for n in re.findall(r"^### Karar (\d+)\.", "\n".join(self.sections()), re.MULTILINE)]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))

    def test_the_radius_and_security_decisions_link_their_guides(self):
        sections = self.sections()
        for heading, guide in (
            (self.DECISIONS[2][0], "radius.md"),
            (self.DECISIONS[3][0], "frappe-guvenlik-onlemleri.md"),
        ):
            with self.subTest(guide=guide):
                self.assertIn(f"]({guide})", sections.get(heading, ""))

    def test_the_new_decisions_do_not_use_the_old_brand(self):
        sections = self.sections()
        old = "ato" + "nota"
        for heading, _ in self.DECISIONS:
            with self.subTest(heading=heading):
                self.assertNotIn(old, sections.get(heading, "").lower())


if __name__ == "__main__":
    unittest.main()
