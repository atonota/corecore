"""The seed job keeps its rules (AJA-7351, plan AJA-6767 sections 6 and 14).

deploy/jenkins/seed.py reads the command list of one main commit, publishes it as JSON and plans
the Jenkins jobs under corecore-ops/. deploy/jenkins/ops/jobs.groovy creates exactly the planned
jobs. deploy/jenkins/ops/seed.Jenkinsfile is the seed job. The tests build broken lists and read
the job files as text. No test reaches Jenkins or GitHub.

    python3.14 -B -m unittest discover -s deploy/jenkins/tests -v
"""

import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

JENKINS = Path(__file__).resolve().parents[1]
OPS = JENKINS / "ops"
sys.path.insert(0, str(JENKINS))

import command_list  # noqa: E402
import seed  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"
JOB_FILES = {"deploy/jenkins/ops/promote.Jenkinsfile", "deploy/jenkins/ops/rollback.Jenkinsfile"}
HELLO = {
    "id": "hello",
    "job": "corecore-ops/hello",
    "risk": "read",
    "fixed": "/merhaba",
    "examples": ["merhaba de"],
    "params": {},
    "confirm": "never",
    "say": {
        "understood": "Anladığım: deneme işi koşacak.",
        "started": "Deneme işi başladı.",
        "done": "Deneme işi bitti.",
        "failed": "Deneme işi bitmedi. Neden: {reason}.",
    },
}


def load_commands():
    return yaml.safe_load((JENKINS / "commands.yaml").read_text(encoding="utf-8"))


def without_comments(text):
    """Drop // comments, so a rule is checked against the code of a job file."""
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in text.splitlines())


def job_files():
    return sorted(OPS.glob("*.Jenkinsfile")) + sorted(OPS.glob("*.groovy"))


class Plan(unittest.TestCase):
    def plan(self, listing=None, commit=COMMIT, files=None):
        listing = load_commands() if listing is None else listing
        return seed.plan(listing, commit, JOB_FILES if files is None else files)

    def refused(self, listing=None, **options):
        with self.assertRaises(seed.SeedError) as caught:
            self.plan(listing, **options)
        return str(caught.exception)

    def test_one_job_for_each_environment_of_a_command(self):
        paths = [job["path"] for job in self.plan()["jobs"]]
        self.assertEqual(paths, [
            "corecore-ops/beta/promote",
            "corecore-ops/beta/rollback",
            "corecore-ops/prod/promote",
            "corecore-ops/prod/rollback",
            "corecore-ops/rc/promote",
            "corecore-ops/rc/rollback",
        ])

    def test_every_job_reads_its_file_from_the_recorded_commit(self):
        planned = self.plan()
        self.assertEqual(planned["commit"], COMMIT)
        self.assertEqual(planned["repository"], "https://github.com/atonota/corecore.git")
        for job in planned["jobs"]:
            self.assertEqual(job["script"], f"deploy/jenkins/ops/{job['command']}.Jenkinsfile")
        self.assertNotIn("main", json.dumps(planned))

    def test_the_commit_must_be_a_full_commit_id(self):
        for commit in ("main", "origin/main", "HEAD", COMMIT[:12], COMMIT.upper(), COMMIT + "\n",
                       "", None, f"{COMMIT[:-2]}$("):
            self.assertIn("commit", self.refused(commit=commit), repr(commit))

    def test_every_job_takes_the_request_the_mode_and_the_listed_parameters(self):
        job = next(job for job in self.plan()["jobs"] if job["path"] == "corecore-ops/prod/promote")
        self.assertEqual([entry["name"] for entry in job["parameters"]],
                         ["REQUEST", "MODE", "SOURCE", "TARGET", "SCOPE"])
        by_name = {entry["name"]: entry for entry in job["parameters"]}
        self.assertEqual(by_name["MODE"], {"name": "MODE", "kind": "choice",
                                           "values": ["preview", "run"]})
        self.assertEqual(by_name["REQUEST"], {"name": "REQUEST", "kind": "text", "default": ""})
        # The folder fixes the target: the prod job offers no other target.
        self.assertEqual(by_name["TARGET"]["values"], ["prod"])
        self.assertEqual(by_name["SCOPE"]["values"], ["all", "canary"])
        rollback = next(job for job in self.plan()["jobs"]
                        if job["path"] == "corecore-ops/rc/rollback")
        to = {entry["name"]: entry for entry in rollback["parameters"]}["TO"]
        self.assertEqual(to, {"name": "TO", "kind": "text", "default": "previous"})

    def test_a_new_command_needs_only_a_new_list_entry(self):
        listing = load_commands()
        listing["commands"].append(copy.deepcopy(HELLO))
        files = JOB_FILES | {"deploy/jenkins/ops/hello.Jenkinsfile"}
        planned = self.plan(listing, files=files)
        hello = next(job for job in planned["jobs"] if job["command"] == "hello")
        self.assertEqual(hello["path"], "corecore-ops/hello")
        self.assertEqual(hello["script"], "deploy/jenkins/ops/hello.Jenkinsfile")
        source = (JENKINS / "seed.py").read_text(encoding="utf-8")
        self.assertNotIn("hello", source)
        for name in ("promote", "rollback"):
            self.assertNotRegex(source, rf"['\"]{name}['\"]")

    def test_a_job_outside_the_folder_is_refused(self):
        for path in (
            "corecore-ops/../other/promote",
            "../corecore-ops/promote",
            "corecore-ops/beta/../../atonota-release/atonota-promote",
            "atonota-release/atonota-promote",
            "/corecore-ops/promote",
            "corecore-ops",
            "corecore-ops/",
            "corecore-ops//promote",
            "corecore-ops/./promote",
            "corecore-ops/beta/",
            "corecore-ops-other/promote",
            "corecore-ops/Beta/promote",
            "corecore-ops/be ta/promote",
            "corecore-ops/beta/promote\n",
            "corecore-ops\\..\\other",
            "corecore-ops/%2e%2e/other",
            "",
            None,
            7,
        ):
            self.assertIsNotNone(seed.job_path_problem(path), repr(path))
            listing = load_commands()
            listing["commands"][0]["job"] = path
            self.refused(listing)

    def test_a_job_inside_the_folder_passes(self):
        for path in ("corecore-ops/status", "corecore-ops/beta/promote", "corecore-ops/a-1/b/c"):
            self.assertIsNone(seed.job_path_problem(path), path)

    def test_a_listed_job_cannot_replace_the_seed_job(self):
        self.assertIsNotNone(seed.job_path_problem("corecore-ops/seed"))
        listing = load_commands()
        listing["commands"].append(dict(copy.deepcopy(HELLO), job="corecore-ops/seed"))
        self.refused(listing, files=JOB_FILES | {"deploy/jenkins/ops/hello.Jenkinsfile"})

    def test_a_value_cannot_lead_out_of_the_folder(self):
        listing = load_commands()
        listing["commands"][0]["params"]["TARGET"]["values"] = ["beta", ".."]
        self.refused(listing)

    def test_a_broken_list_is_not_planned(self):
        listing = load_commands()
        listing["commands"][1]["confirm"] = "never"
        self.assertIn("rollback-confirm", self.refused(listing))
        self.refused({"version": 1, "commands": []})
        self.refused("not a list")

    def test_a_list_that_tries_to_switch_the_second_factor_off_is_not_planned(self):
        listing = load_commands()
        listing["commands"][0]["second_factor"] = False
        self.assertIn("shape", self.refused(listing))

    def test_a_job_without_its_job_file_is_refused(self):
        self.assertIn("promote", self.refused(files={"deploy/jenkins/ops/rollback.Jenkinsfile"}))

    def test_two_commands_cannot_share_one_job(self):
        listing = load_commands()
        twin = dict(copy.deepcopy(HELLO), job="corecore-ops/beta/promote")
        listing["commands"].append(twin)
        self.refused(listing, files=JOB_FILES | {"deploy/jenkins/ops/hello.Jenkinsfile"})

    def test_a_parameter_cannot_take_the_name_of_a_variable_the_job_trusts(self):
        for name in ("REQUEST", "MODE", "PATH", "HOME", "JOB_NAME", "OPS_STATE_DIR",
                     "OPS_REQUEST_KEY_FILE", "LD_PRELOAD", "PYTHONPATH", "GIT_SSH_COMMAND",
                     "JENKINS_URL", "BUILD_NUMBER", "WORKSPACE", "BASH_ENV", "IFS"):
            listing = load_commands()
            listing["commands"][0]["params"][name] = {
                "type": "enum", "values": ["a"], "default": "a",
            }
            self.assertEqual(command_list.check_command_list(listing), [], name)
            self.assertIn(name, self.refused(listing), name)

    def test_the_published_list_carries_the_commit(self):
        listing = load_commands()
        published = seed.published(listing, COMMIT)
        self.assertEqual(published, {"version": 1, "commit": COMMIT, "list": listing})
        self.assertEqual(json.loads(json.dumps(published)), published)


class Checks(unittest.TestCase):
    def runs(self, *entries, total=None):
        runs = [{"name": name, "status": status, "conclusion": conclusion}
                for name, status, conclusion in entries]
        return {"total_count": len(runs) if total is None else total, "check_runs": runs}

    def test_green_checks_pass(self):
        listing = self.runs(("build-and-test", "completed", "success"),
                            ("deploy-tests", "completed", "success"),
                            ("optional", "completed", "skipped"))
        self.assertIsNone(seed.checks_problem(listing))

    def test_a_commit_whose_checks_are_not_green_is_refused(self):
        broken = (
            self.runs(("build-and-test", "completed", "failure")),
            self.runs(("build-and-test", "in_progress", None)),
            self.runs(("build-and-test", "completed", "success"),
                      ("deploy-tests", "completed", "cancelled")),
            self.runs(("deploy-tests", "completed", "success")),
            self.runs(("build-and-test", "completed", "skipped")),
            self.runs(),
            self.runs(("build-and-test", "completed", "success"), total=150),
            {"message": "API rate limit exceeded"},
            [],
            None,
        )
        for listing in broken:
            self.assertIsNotNone(seed.checks_problem(listing), listing)


class CommandLine(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "seed-out"

    def run_plan(self, list_file, commit=COMMIT, root=None):
        return subprocess.run(
            [sys.executable, "-I", str(JENKINS / "seed.py"), "plan"],
            env={"PATH": "", "OPS_LIST_FILE": str(list_file), "OPS_COMMIT": commit,
                 "OPS_OUT": str(self.out), "OPS_REPOSITORY_ROOT": str(root or self.folder),
                 "PYTHONPATH": ""},
            capture_output=True, text=True, timeout=60, check=False,
        )

    def repository(self, *names):
        for name in names:
            path = self.folder / "deploy/jenkins/ops" / f"{name}.Jenkinsfile"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("// job file\n", encoding="utf-8")

    def test_the_plan_the_list_and_the_commit_are_written(self):
        self.repository("promote", "rollback")
        done = self.run_plan(JENKINS / "commands.yaml")
        if "PyYAML" in done.stderr:
            self.skipTest("this interpreter has no PyYAML without site packages")
        self.assertEqual(done.returncode, 0, done.stderr)
        planned = json.loads((self.out / "seed-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(planned["commit"], COMMIT)
        self.assertEqual(len(planned["jobs"]), 6)
        published = json.loads((self.out / "commands.json").read_text(encoding="utf-8"))
        self.assertEqual(published["commit"], COMMIT)
        self.assertEqual(published["list"], load_commands())
        record = json.loads((self.out / "seed.json").read_text(encoding="utf-8"))
        self.assertEqual(record["commit"], COMMIT)
        self.assertEqual(record["jobs"], [job["path"] for job in planned["jobs"]])

    def test_nothing_is_written_when_a_job_file_is_missing(self):
        self.repository("promote")
        done = self.run_plan(JENKINS / "commands.yaml")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.out / "seed-plan.json").exists())
        self.assertFalse((self.out / "commands.json").exists())

    def test_a_list_with_the_same_key_twice_is_refused(self):
        self.repository("promote", "rollback")
        text = (JENKINS / "commands.yaml").read_text(encoding="utf-8")
        doubled = self.folder / "commands.yaml"
        doubled.write_text(text.replace("    confirm: always\n",
                                        "    confirm: always\n    confirm: never\n"),
                           encoding="utf-8")
        done = self.run_plan(doubled)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.out / "seed-plan.json").exists())


class JobFiles(unittest.TestCase):
    """Rules of every job file under deploy/jenkins/ops/, read as text."""

    def test_the_seed_job_and_the_job_script_exist(self):
        names = [path.name for path in job_files()]
        self.assertIn("seed.Jenkinsfile", names)
        self.assertIn("jobs.groovy", names)

    def test_no_job_has_a_trigger(self):
        words = ("triggers", "cron", "pollSCM", "parameterizedCron", "githubPush", "upstream",
                 "pipelineTriggers", "timerTrigger", "scm(", "bitbucketPush", "gitlab(",
                 "periodicFolderTrigger", "genericTrigger", "issueCommentTrigger",
                 "authenticationToken", "build job", "build(job")
        for path in job_files():
            code = without_comments(path.read_text(encoding="utf-8"))
            for word in words:
                self.assertNotIn(word, code, f"{path.name}: {word}")

    def test_the_trigger_check_finds_a_trigger(self):
        code = without_comments("triggers { cron('H 2 * * *') } // no trigger\n")
        self.assertIn("triggers", code)
        self.assertNotIn("no trigger", code)

    def test_no_shell_step_is_built_from_a_parameter(self):
        for path in job_files():
            code = without_comments(path.read_text(encoding="utf-8"))
            # A shell step is one single quoted text, so Groovy fills nothing into it.
            self.assertNotRegex(code, r'\bsh\s*\(?\s*"', path.name)
            self.assertNotRegex(code, r'\bscript\s*:\s*"', path.name)
            self.assertNotRegex(code, r"\bsh\s*\(?\s*[A-Za-z_]", path.name)
            for step in re.findall(r"\bsh\s*\(?\s*'''(.*?)'''", code, re.S) + re.findall(
                r"\bsh\s*\(?\s*'((?:[^'\\\n]|\\.)*)'", code
            ):
                self.assertNotIn("params.", step, path.name)
                self.assertNotIn("${REQUEST", step, path.name)
                self.assertNotIn("$REQUEST", step, path.name)
            self.assertNotIn("evaluate(", code, path.name)
            self.assertNotIn(".execute(", code, path.name)

    def test_the_seed_job_checks_the_request_before_anything_else(self):
        code = without_comments((OPS / "seed.Jenkinsfile").read_text(encoding="utf-8"))
        first_stage = code.index("stage(")
        check = code.index("seed.py request")
        self.assertLess(first_stage, check)
        for later in ("check-runs", "seed.py plan", "jobDsl"):
            self.assertLess(check, code.index(later), later)
        self.assertEqual(code.count("stage("), len(re.findall(r"stage\('[^']+'\)", code)))
        self.assertLess(code.index("stage("), code.index("withCredentials"))

    def test_the_seed_job_runs_the_job_script_in_the_sandbox(self):
        code = without_comments((OPS / "seed.Jenkinsfile").read_text(encoding="utf-8"))
        self.assertIn("jobDsl(", code)
        self.assertRegex(code, r"sandbox:\s*true")
        self.assertNotRegex(code, r"sandbox:\s*false")
        self.assertIn("targets: 'deploy/jenkins/ops/jobs.groovy'", code)
        self.assertNotIn("scriptText", code)
        self.assertNotIn("additionalClasspath", code)
        self.assertRegex(code, r"removedJobAction:\s*'DISABLE'")
        self.assertRegex(code, r"when\s*\{\s*expression\s*\{\s*params\.MODE == 'run'\s*\}\s*\}")

    def test_the_seed_job_reads_only_main_and_records_the_commit(self):
        code = without_comments((OPS / "seed.Jenkinsfile").read_text(encoding="utf-8"))
        self.assertIn("git rev-parse HEAD", code)
        self.assertIn("refs/remotes/origin/main", code)
        self.assertIn("archiveArtifacts", code)
        for name in ("seed-out/commands.json", "seed-out/seed.json"):
            self.assertIn(name, code)

    def test_the_job_script_creates_only_planned_jobs_under_the_folder(self):
        code = without_comments((OPS / "jobs.groovy").read_text(encoding="utf-8"))
        self.assertIn("readFileFromWorkspace('seed-out/seed-plan.json')", code)
        self.assertEqual(code.count("pipelineJob("), 1)
        self.assertIn("pipelineJob(job.path)", code)
        self.assertIn("startsWith('corecore-ops/')", code)
        self.assertIn("contains('..')", code)
        self.assertIn("'corecore-ops/seed'", code)
        for word in ("folder(", "freeStyleJob(", "job(", "multibranchPipelineJob(",
                     "organizationFolder(", "credentials", "configure", "queue(", "listView(",
                     "userContent(", "configFiles"):
            self.assertNotIn(word, code, word)

    def test_the_job_script_pins_every_job_to_the_recorded_commit(self):
        code = without_comments((OPS / "jobs.groovy").read_text(encoding="utf-8"))
        self.assertIn("branch(plan.commit)", code)
        self.assertIn("scriptPath(job.script)", code)
        self.assertIn("url(plan.repository)", code)
        self.assertNotIn("main", code)
        self.assertNotIn("master", code)
        self.assertRegex(code, r"lightweight\(false\)")

    def test_the_seed_job_never_prints_the_request(self):
        code = without_comments((OPS / "seed.Jenkinsfile").read_text(encoding="utf-8"))
        self.assertNotRegex(code, r"echo[^\n]*REQUEST")
        self.assertNotIn("printenv", code)
        self.assertNotIn("set -x", code)
        self.assertNotRegex(code, r"(?m)^\s*env\s*$")


if __name__ == "__main__":
    unittest.main()
