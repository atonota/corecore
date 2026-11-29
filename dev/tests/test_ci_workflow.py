"""Check that the GitHub CI runs the eight backend gates and that build-and-test waits for them."""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

try:
    import yaml
except ModuleNotFoundError as error:  # The dev tests job installs PyYAML. A skip there is a failure.
    raise unittest.SkipTest("Install dev/requirements-contract-tests.txt for the CI workflow test") from error


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci.yml"

# Each gate: job id -> commands that must appear as whole lines of `run` steps.
GATES = {
    "module-boundaries": ("dev/bin/module-boundaries",),
    "security": (
        "dev/bin/security-audit",
        "python3.12 -B -m unittest discover -s dev/security",
    ),
    "ai-readiness": (
        "dev/bin/ai-readiness --self-test",
        "dev/bin/ai-readiness",
    ),
    "dev-tests": ("python3.14 -B -m unittest discover -s dev/tests",),
    "naming": (
        "python3.14 -B -m unittest discover -s dev/naming/tests",
        'python3.14 -B dev/naming/check_new_names.py --base-ref "$BASE_SHA"',
    ),
    "deploy-tests": ("python3.14 -I -m unittest discover -s deploy/tests",),
    "press-ai": ("python3.14 -I -m unittest discover -s tools/press-ai/tests",),
    "contract": (
        "python3.14 -I tools/press-ai/server.py check-contract",
        "python3.14 -B -m unittest discover -s dev/tests -p test_gateway_openapi.py",
        "python3.14 -B -m unittest discover -s dev/press -p test_openapi_contract.py",
        "python3.14 -B -m unittest discover -s dev/mobile_test_app/tests -p test_contract_examples.py",
    ),
}
MANDATORY_JOBS = ("module-boundaries", "ai-readiness", "naming")
MANDATORY_CONTRACT_COMMANDS = (
    "python3.14 -B -m unittest discover -s dev/tests -p test_gateway_openapi.py",
    "python3.14 -B -m unittest discover -s dev/press -p test_openapi_contract.py",
    "python3.14 -B -m unittest discover -s dev/mobile_test_app/tests -p test_contract_examples.py",
)
AGGREGATE = "build-and-test"

FAKE_PYTHON_SCRIPT = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "$FAKE_PYTHON_LOG"
exit "${FAKE_PYTHON_EXIT:-0}"
"""


def run_lines(step):
    return [line.strip() for line in step.get("run", "").splitlines() if line.strip()]


def find_step(job, name):
    return next(step for step in job["steps"] if step.get("name") == name)


def make_fake_python_bin(directory):
    bin_dir = directory / "fake-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    executable = bin_dir / "python3.14"
    executable.write_text(FAKE_PYTHON_SCRIPT, encoding="utf-8")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def run_workflow_script(script, cwd, *, extra_env=None):
    env = {key: env_entry for key, env_entry in os.environ.items() if not key.startswith("GIT_")}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def init_temp_git_repo(repo_dir):
    clean_env = {key: env_entry for key, env_entry in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repo_dir,
        env=clean_env,
        check=True,
    )


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.jobs = self.workflow["jobs"]

    def test_runs_on_pull_requests_and_main_pushes(self):
        # PyYAML reads the bare key `on` as True.
        triggers = self.workflow.get("on", self.workflow.get(True))
        self.assertIn("pull_request", triggers)
        self.assertEqual(triggers["push"]["branches"], ["main"])

    def test_every_gate_is_its_own_job_and_has_no_job_level_skip(self):
        for job_id, commands in GATES.items():
            with self.subTest(job=job_id):
                self.assertIn(job_id, self.jobs)
                job = self.jobs[job_id]
                self.assertNotIn("if", job)
                self.assertNotIn("strategy", job)
                self.assertFalse(job.get("continue-on-error"))
                lines = set()
                for step in job["steps"]:
                    self.assertFalse(step.get("continue-on-error"))
                    lines.update(run_lines(step))
                for command in commands:
                    self.assertIn(command, lines)

    def test_always_mandatory_gates_have_no_step_conditions(self):
        for job_id in MANDATORY_JOBS:
            with self.subTest(job=job_id):
                for step in self.jobs[job_id]["steps"]:
                    self.assertNotIn("if", step)
                    self.assertFalse(step.get("continue-on-error"))
        contract_steps = self.jobs["contract"]["steps"]
        openapi_step = find_step(self.jobs["contract"], "OpenAPI tests")
        self.assertNotIn("if", openapi_step)
        self.assertFalse(openapi_step.get("continue-on-error"))
        openapi_lines = run_lines(openapi_step)
        for command in MANDATORY_CONTRACT_COMMANDS:
            self.assertIn(command, openapi_lines)
        for step in contract_steps:
            if step.get("name") != "press-ai contract check":
                self.assertNotIn("if", step)

    def test_only_gates_and_the_aggregate_are_jobs(self):
        self.assertEqual(set(self.jobs), {*GATES, AGGREGATE})

    def test_contract_job_installs_the_validators_before_the_tests(self):
        # Without these packages the OpenAPI tests skip and look green.
        lines = [line for step in self.jobs["contract"]["steps"] for line in run_lines(step)]
        install = next(i for i, line in enumerate(lines) if "pip install" in line)
        self.assertIn("-r dev/requirements-contract-tests.txt", lines[install])
        self.assertIn("openapi-spec-validator==", lines[install])
        first_test = next(i for i, line in enumerate(lines) if "unittest" in line)
        self.assertLess(install, first_test)

    def test_naming_gate_reads_the_target_baseline_from_the_target_commit(self):
        # A pull request must not grow the reviewed baseline (AJA-1721, B1). The target commit comes
        # from the event, never from pull request text, and git needs its history to read it.
        job = self.jobs["naming"]
        checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        step = next(s for s in job["steps"] if "check_new_names.py" in s.get("run", ""))
        self.assertEqual(
            step["env"]["BASE_SHA"],
            "${{ github.event.pull_request.base.sha || github.event.before }}",
        )
        self.assertNotIn("${{", step["run"])

    def test_aggregate_keeps_its_name_and_always_runs(self):
        aggregate = self.jobs[AGGREGATE]
        self.assertEqual(aggregate.get("name", AGGREGATE), AGGREGATE)
        self.assertIn(aggregate["if"], ("always()", "${{ always() }}"))
        self.assertEqual(set(aggregate["needs"]), set(GATES))

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_aggregate_fails_unless_every_gate_succeeded(self):
        aggregate = self.jobs[AGGREGATE]
        step = next(s for s in aggregate["steps"] if "RESULTS" in s.get("env", {}))
        self.assertEqual(step["env"]["RESULTS"], "${{ join(needs.*.result, ' ') }}")
        others = ["success"] * (len(GATES) - 1)
        for gate_result in ("success", "failure", "cancelled", "skipped"):
            for position in (0, len(others)):
                with self.subTest(result=gate_result, position=position):
                    results = list(others)
                    results.insert(position, gate_result)
                    run = subprocess.run(
                        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                        env={**os.environ, "RESULTS": " ".join(results)},
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(run.returncode, 0 if gate_result == "success" else 1)
        with self.subTest(result="empty"):
            run = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                env={**os.environ, "RESULTS": ""},
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(run.returncode, 0)

    def test_actions_use_full_commit_hashes_with_a_version_comment(self):
        uses = re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$", self.text, flags=re.MULTILINE)
        self.assertTrue(uses)
        for action, rest in uses:
            with self.subTest(action=action):
                if action.startswith("./"):
                    continue
                self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$")
                self.assertRegex(rest, r"#\s*v\d")

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_security_gate_skips_with_tracking_id_until_pr9_removes_backend_prefix(self):
        job = self.jobs["security"]
        check_step = find_step(job, "Check security gate prerequisites")
        self.assertEqual(check_step.get("id"), "prerequisites")
        for gated_name in ("Prepare offline security tools", "Security audit", "Security tool tests"):
            gated_step = find_step(job, gated_name)
            self.assertEqual(gated_step.get("if"), "steps.prerequisites.outputs.ready == 'true'")

        with tempfile.TemporaryDirectory() as temp_root:
            repo_dir = Path(temp_root)
            (repo_dir / "dev/bin").mkdir(parents=True)
            (repo_dir / "dev/security").mkdir(parents=True)
            output_file = repo_dir / "github_output.txt"

            # Prerequisite missing: legacy backend/ prefix still present.
            (repo_dir / "dev/bin/security-audit").write_text("rules=backend/dev/security/fixtures\n", encoding="utf-8")
            (repo_dir / "dev/security/scans.py").write_text('SECURITY = Path("backend/dev/security")\n', encoding="utf-8")
            output_file.write_text("", encoding="utf-8")
            missing_run = run_workflow_script(
                check_step["run"],
                repo_dir,
                extra_env={"GITHUB_OUTPUT": str(output_file)},
            )
            self.assertEqual(missing_run.returncode, 0, missing_run.stderr)
            self.assertIn("::notice::", missing_run.stdout)
            self.assertIn("AJA-2619", missing_run.stdout)
            self.assertEqual(output_file.read_text(encoding="utf-8").strip(), "ready=false")

            # Prerequisite present: PR #9 removed legacy backend/ prefix.
            (repo_dir / "dev/bin/security-audit").write_text("rules=dev/security/fixtures\n", encoding="utf-8")
            (repo_dir / "dev/security/scans.py").write_text('SECURITY = Path("dev/security")\n', encoding="utf-8")
            output_file.write_text("", encoding="utf-8")
            ready_run = run_workflow_script(
                check_step["run"],
                repo_dir,
                extra_env={"GITHUB_OUTPUT": str(output_file)},
            )
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            self.assertEqual(output_file.read_text(encoding="utf-8").strip(), "ready=true")

    @unittest.skipIf(shutil.which("bash") is None or shutil.which("git") is None, "bash and git are required")
    def test_dev_tests_runs_passing_tests_when_prerequisites_missing_and_full_suite_when_present(self):
        step = find_step(self.jobs["dev-tests"], "Development tests")
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            fake_bin = make_fake_python_bin(base)
            repo_dir = base / "repo"
            (repo_dir / "dev/tests").mkdir(parents=True)
            (repo_dir / "e2e").mkdir(parents=True)
            init_temp_git_repo(repo_dir)

            (repo_dir / "dev/tests/test_sample.py").write_text("# passing test\n", encoding="utf-8")
            (repo_dir / "dev/tests/test_e2e_stack.py").write_text(
                'STACK = ROOT / "backend/e2e/stack"\n', encoding="utf-8"
            )
            (repo_dir / "e2e/stack").write_text(
                "REPOSITORY = Path(__file__).resolve().parents[2]\n", encoding="utf-8"
            )
            (repo_dir / "dev/tests/test_release_residue.py").write_text(
                "REPO = Path(__file__).resolve().parents[3]\n", encoding="utf-8"
            )

            log_file = base / "calls.log"
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_PYTHON_LOG": str(log_file),
            }

            # Case 1: both prerequisites missing -> skips only blocked files, runs passing tests.
            missing_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(missing_run.returncode, 0, missing_run.stderr)
            self.assertIn("::notice::", missing_run.stdout)
            self.assertIn("AJA-2620", missing_run.stdout)
            calls = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(calls, ["-B -m unittest dev/tests/test_sample.py"])

            # Failure in passing tests must still fail the gate.
            log_file.unlink()
            failing_passing_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_passing_run.returncode, 1)

            # Case 2: PR #9 landed, .gitignore still missing -> test_release_residue.py runs automatically.
            log_file.unlink()
            (repo_dir / "dev/tests/test_e2e_stack.py").write_text(
                'STACK = ROOT / "e2e/stack"\n', encoding="utf-8"
            )
            (repo_dir / "e2e/stack").write_text(
                "REPOSITORY = Path(__file__).resolve().parents[1]\n", encoding="utf-8"
            )
            (repo_dir / "dev/tests/test_release_residue.py").write_text(
                "REPO = Path(__file__).resolve().parents[2]\n", encoding="utf-8"
            )
            partial_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(partial_run.returncode, 0, partial_run.stderr)
            self.assertIn("::notice::", partial_run.stdout)
            self.assertIn("AJA-2620", partial_run.stdout)
            partial_calls = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(
                partial_calls,
                ["-B -m unittest dev/tests/test_release_residue.py dev/tests/test_sample.py"],
            )

            # Case 3: .gitignore also landed -> full discover runs automatically without notice.
            log_file.unlink()
            (repo_dir / ".gitignore").write_text(
                ".env\n"
                ".env.production\n"
                "/e2e/.fs-stack-env.[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]"
                "[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f].tmp\n",
                encoding="utf-8",
            )
            ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            ready_calls = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(ready_calls, ["-B -m unittest discover -s dev/tests"])

            # Failure when ready must fail the gate.
            failing_ready_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_ready_run.returncode, 1)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_deploy_tests_skips_with_tracking_id_until_pr31_lands(self):
        step = find_step(self.jobs["deploy-tests"], "Deploy tests")
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            fake_bin = make_fake_python_bin(base)
            repo_dir = base / "repo"
            (repo_dir / "deploy/tests").mkdir(parents=True)
            log_file = base / "calls.log"
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_PYTHON_LOG": str(log_file),
            }

            # Case 1: both stale markers exist.
            browser_test = repo_dir / "deploy/tests/test_ci_browser_install.py"
            browser_test.write_text("# legacy site test\n", encoding="utf-8")
            exclusions = repo_dir / "brand-exclusions.txt"
            exclusions.write_text(
                "brand.env  # source\ndocs/standartlar/KARARLAR.md  # missing\n",
                encoding="utf-8",
            )
            missing_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(missing_run.returncode, 0, missing_run.stderr)
            self.assertIn("::notice::", missing_run.stdout)
            self.assertIn("AJA-2621", missing_run.stdout)
            self.assertFalse(log_file.exists())

            # Case 2: browser test removed, stale brand exclusion still present -> still skips.
            browser_test.unlink()
            partial_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(partial_run.returncode, 0, partial_run.stderr)
            self.assertIn("AJA-2621", partial_run.stdout)
            self.assertFalse(log_file.exists())

            # Case 3: both fixed (PR #31 landed) -> runs full deploy/tests and propagates failure.
            exclusions.write_text("brand.env  # source\n", encoding="utf-8")
            ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            self.assertEqual(
                log_file.read_text(encoding="utf-8").strip().splitlines(),
                ["-I -m unittest discover -s deploy/tests"],
            )
            failing_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_run.returncode, 1)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_press_ai_gate_skips_with_tracking_id_until_pr28_adds_tests_dir(self):
        step = find_step(self.jobs["press-ai"], "press-ai tests")
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            fake_bin = make_fake_python_bin(base)
            repo_dir = base / "repo"
            repo_dir.mkdir()
            log_file = base / "calls.log"
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_PYTHON_LOG": str(log_file),
            }

            # Prerequisite missing.
            missing_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(missing_run.returncode, 0, missing_run.stderr)
            self.assertIn("::notice::", missing_run.stdout)
            self.assertIn("AJA-2622", missing_run.stdout)
            self.assertFalse(log_file.exists())

            # Prerequisite present.
            (repo_dir / "tools/press-ai/tests").mkdir(parents=True)
            ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            self.assertEqual(
                log_file.read_text(encoding="utf-8").strip().splitlines(),
                ["-I -m unittest discover -s tools/press-ai/tests"],
            )
            failing_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_run.returncode, 1)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_contract_press_ai_step_skips_with_tracking_id_until_pr28_adds_server(self):
        step = find_step(self.jobs["contract"], "press-ai contract check")
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            fake_bin = make_fake_python_bin(base)
            repo_dir = base / "repo"
            repo_dir.mkdir()
            log_file = base / "calls.log"
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_PYTHON_LOG": str(log_file),
            }

            # Prerequisite missing.
            missing_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(missing_run.returncode, 0, missing_run.stderr)
            self.assertIn("::notice::", missing_run.stdout)
            self.assertIn("AJA-2623", missing_run.stdout)
            self.assertFalse(log_file.exists())

            # Prerequisite present.
            (repo_dir / "tools/press-ai").mkdir(parents=True)
            (repo_dir / "tools/press-ai/server.py").write_text("# server\n", encoding="utf-8")
            ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            self.assertEqual(
                log_file.read_text(encoding="utf-8").strip().splitlines(),
                ["-I tools/press-ai/server.py check-contract"],
            )
            failing_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_run.returncode, 1)


if __name__ == "__main__":
    unittest.main()
