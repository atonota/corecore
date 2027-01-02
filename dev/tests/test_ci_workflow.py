"""Check that the GitHub CI runs the fourteen backend gates and that build-and-test waits for them."""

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

THEME_PROJECTS = "--project=chromium-320 --project=chromium-1366 --project=webkit-320 --project=webkit-1366"
THEME_WORKERS = "--workers=${{ runner.environment == 'self-hosted' && 2 || 4 }}"
THEME_TEST_COMMAND = (
    f"npx --no-install playwright test layout accessibility focus {THEME_PROJECTS} {THEME_WORKERS}"
)
LOGIN_SCREENS_COMMAND = "npx --no-install playwright test --project=chromium --project=webkit"
# AJA-4507: the server trace test and the XSS tests gate the new login theme on the real server.
NEW_THEME_GATE_COMMAND = (
    'npx --no-install playwright test server-trace security --grep "XSS|server trace" ' + THEME_PROJECTS
)
# Decision 0021, P10 (AJA-4514): a changed Keycloak or Keycloakify version line runs every theme test.
THEME_SCOPE_COMMAND = 'bash "$GITHUB_WORKSPACE/identity/keycloak/bin/theme_scope.sh" "$BASE_SHA"'
THEME_FULL_COMMAND = "npx --no-install playwright test"
THEME_VERSION_UNIT_COMMAND = (
    "python3.14 -B -m unittest discover -s identity/keycloak/tests -p test_theme_version_change.py"
)

# The Press bench suite does not run in GitHub CI. This file needs only the standard library.
TRANSLATION_CONTRACT_COMMAND = "python3.14 -B -m unittest apps/press_tr/tests/test_translation_contract.py"
# AJA-5859: the account API tests hold its forbidden-field contract test. They need only the standard library.
ACCOUNT_API_COMMAND = "python3.14 -B -m unittest discover -s identity/account_api/tests -t identity/account_api -v"

# CC-P235: the identity sync tests run in a network namespace with only the loopback device.
IDENTITY_SYNC_COMMAND = (
    '"$5" -B -m unittest discover -s identity/identity_sync/tests -t identity/identity_sync -v'
)

# G-38: an existing bench must show the new shared value through `bench show-config`.
# The pinned tenant base image holds the bench. The script runs it with "--pull never".
BENCH_PULL_COMMAND = "docker pull \"$(awk '$1 == \"FROM\" {print $2; exit}' dev/Dockerfile.tenant)\""
BENCH_CONFIG_COMMAND = "dev/bin/verify-config-layers"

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
    "dev-tests": (
        "python3.14 -B -m unittest discover -s dev/tests",
        "python3.14 -B -m unittest discover -s dev/api_ownership",
        # CC-P248: the Turkish tool choice set runs with a fake model and needs no bench.
        "python3.14 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p248.py -v",
        BENCH_PULL_COMMAND,
        BENCH_CONFIG_COMMAND,
    ),
    "naming": (
        "python3.14 -B -m unittest discover -s dev/naming/tests",
        'python3.14 -B dev/naming/check_new_names.py --base-ref "$BASE_SHA"',
    ),
    "deploy-tests": ("python3.14 -I -m unittest discover -s deploy/tests",),
    # AJA-5641: the e2e Python tests use fake docker and curl scripts. They need no Docker daemon.
    "e2e-tests": ("python3.14 -B -m unittest discover -s e2e/tests -v",),
    "press-ai": ("python3.14 -I -m unittest discover -s tools/press-ai/tests",),
    "contract": (
        "python3.14 -I tools/press-ai/server.py check-contract",
        "python3.14 -B -m unittest discover -s dev/tests -p test_gateway_openapi.py",
        "python3.14 -B -m unittest discover -s dev/press -p test_openapi_contract.py",
        "python3.14 -B -m unittest discover -s dev/mobile_test_app/tests -p test_contract_examples.py",
        TRANSLATION_CONTRACT_COMMAND,
        ACCOUNT_API_COMMAND,
    ),
    "press-install": (
        "python3.14 -B -I -m unittest discover -s deploy/press/tests",
        '"$pip" --isolated install "$RUNNER_TEMP/press-trees/$app"',
        '"$pip" --isolated freeze',
    ),
    "theme-tests": (
        "npm ci --ignore-scripts",
        "npx --no-install playwright install --with-deps chromium webkit",
        "bin/theme-dev.sh build",
        "bin/theme-dev.sh up",
        THEME_TEST_COMMAND,
        THEME_SCOPE_COMMAND,
        THEME_FULL_COMMAND,
    ),
    # AJA-4507: the theme tests against the new login theme on the real server.
    "new-theme-tests": (
        "npm ci --ignore-scripts",
        "npx --no-install playwright install --with-deps chromium webkit",
        "bin/theme-dev.sh build",
        "bin/theme-dev.sh up",
        NEW_THEME_GATE_COMMAND,
    ),
    # AJA-6228: the new sign-in screens. Unit tests, the theme archive test and the browser matrix.
    "login-screens": (
        "npm ci --ignore-scripts",
        "npx --no-install playwright install --with-deps chromium webkit",
        "npm run build-keycloak-theme",
        "npm test",
        LOGIN_SCREENS_COMMAND,
    ),
    "identity-sync": (IDENTITY_SYNC_COMMAND,),
    "keycloak-theme": (
        "python3.14 -B -m unittest discover -s identity/keycloak/tests -p test_theme_image.py",
        THEME_VERSION_UNIT_COMMAND,
        "identity/keycloak/bin/check-theme-image.sh",
    ),
}
MANDATORY_JOBS = (
    "module-boundaries", "security", "ai-readiness", "dev-tests", "naming", "deploy-tests", "press-ai",
    "keycloak-theme", "e2e-tests", "press-install", "identity-sync",
)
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


PIP_INSTALL = re.compile(r"\bpip3?(?:\.\d+)? install\b|\b-m pip install\b")
HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}\b")


def pip_install_problems(lines):
    """Return the pip install lines that do not install only from hashed lock files.

    A good line uses --require-hashes and names only lock files with -r. It names no package.
    """
    problems = []
    for line in lines:
        if not PIP_INSTALL.search(line):
            continue
        words = line.split()
        tail = words[words.index("install") + 1:]
        files, extra, i = [], [], 0
        while i < len(tail):
            word = tail[i]
            if word in ("-r", "--requirement") and i + 1 < len(tail):
                files.append(tail[i + 1])
                i += 2
                continue
            if word != "--require-hashes":
                extra.append(word)
            i += 1
        if "--require-hashes" not in tail or not files or extra:
            problems.append(line)
    return problems


def lock_problems(text):
    """Return the requirements in a lock file that have no exact version or no sha256 hash."""
    problems = []
    entries = re.split(r"\n(?=\S)", "\n".join(
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ))
    for entry in entries:
        name = entry.split("\n", 1)[0].strip()
        if not entry.strip():
            continue
        if not re.match(r"^[A-Za-z0-9._-]+(\[[^]]+\])?==[^\s;\\]+", name) or not HASH.search(entry):
            problems.append(name)
    return problems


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
            self.assertNotIn("if", step)
            self.assertFalse(step.get("continue-on-error"))

    def test_contract_job_always_runs_the_press_translation_contract(self):
        step = find_step(self.jobs["contract"], "Press translation contract")
        self.assertEqual(run_lines(step), [TRANSLATION_CONTRACT_COMMAND])
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertTrue((ROOT / "apps/press_tr/tests/test_translation_contract.py").is_file())

    def test_only_gates_and_the_aggregate_are_jobs(self):
        self.assertEqual(set(self.jobs), {*GATES, AGGREGATE})

    def test_contract_job_installs_the_validators_before_the_tests(self):
        # Without these packages the OpenAPI tests skip and look green.
        lines = [line for step in self.jobs["contract"]["steps"] for line in run_lines(step)]
        install = next(i for i, line in enumerate(lines) if "pip install" in line)
        self.assertIn("-r dev/requirements-openapi-tests.txt", lines[install])
        lock = (ROOT / "dev/requirements-openapi-tests.txt").read_text(encoding="utf-8")
        for package in ("jsonschema==", "pyyaml==", "openapi-spec-validator==", "referencing==", "rpds-py=="):
            self.assertRegex(lock, rf"(?m)^{re.escape(package)}")
        first_test = next(i for i, line in enumerate(lines) if "unittest" in line)
        self.assertLess(install, first_test)

    def test_every_pip_install_uses_a_hashed_lock_file(self):
        # SecOps finding B3: each package and each dependency is pinned with a sha256 hash.
        lines = [line for job in self.jobs.values() for step in job["steps"] for line in run_lines(step)]
        installs = [line for line in lines if PIP_INSTALL.search(line)]
        self.assertTrue(installs)
        self.assertEqual(pip_install_problems(lines), [])
        for line in installs:
            words = line.split()
            for lock in (words[i + 1] for i, word in enumerate(words) if word in ("-r", "--requirement")):
                with self.subTest(lock=lock):
                    text = (ROOT / lock).read_text(encoding="utf-8")
                    # The header names the command that regenerates the lock.
                    header = [line for line in text.splitlines()[:3] if line.startswith("#")]
                    self.assertTrue(any("uv pip compile" in line and f"-o {lock}" in line for line in header))
                    self.assertEqual(lock_problems(text), [])

    def test_the_pip_install_check_rejects_hashless_lines(self):
        bad = (
            "python3.14 -m pip install -r dev/requirements-contract-tests.txt",
            "python3.14 -m pip install uv==0.13.9",
            "pip install --require-hashes -r dev/a.txt openapi-spec-validator==0.7.2",
            "python3 -m pip install --require-hashes requests==2.0",
        )
        for line in bad:
            with self.subTest(line=line):
                self.assertEqual(pip_install_problems([line]), [line])
        good = "python3.14 -m pip install --require-hashes -r dev/a.txt -r dev/b.txt"
        self.assertEqual(pip_install_problems([good, "echo pip"]), [])
        hashed = "a==1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"
        self.assertEqual(lock_problems(hashed), [])
        self.assertEqual(lock_problems("a==1.0\n"), ["a==1.0"])
        self.assertEqual(lock_problems("a>=1.0 --hash=sha256:" + "0" * 64 + "\n"), ["a>=1.0 --hash=sha256:" + "0" * 64])

    def test_press_install_packs_the_commit_under_test(self):
        # A pinned commit kept this gate green after an app that the packer still named was removed.
        self.assertEqual(self.jobs["press-install"]["env"]["CORE_SOURCE"], "${{ github.sha }}")

    def test_theme_gate_runs_chromium_and_webkit_at_320_and_1366(self):
        # AJA-4363: overflow, axe and keyboard checks of the login theme. Firefox never runs.
        job = self.jobs["theme-tests"]
        text = yaml.safe_dump(job)
        self.assertNotIn("firefox", text.lower())
        config = (ROOT / "identity/keycloak/themes/identity/test/playwright.config.ts").read_text(encoding="utf-8")
        self.assertIn("'1366': { width: 1366, height: 768 }", config)
        self.assertIn("'320': { width: 320, height: 568 }", config)
        self.assertRegex(config, r"fullRun = new Set\(\[[^]]*'320'[^]]*'1366'[^]]*\]\)")
        self.assertIn("(['chromium', 'webkit'] as const)", config)
        for spec in ("layout", "accessibility", "focus"):
            self.assertTrue((ROOT / f"identity/keycloak/themes/identity/test/tests/{spec}.spec.ts").is_file())
        test_step = find_step(job, "Theme tests")
        self.assertNotIn("if", test_step)
        self.assertFalse(test_step.get("continue-on-error"))
        lock = ROOT / "identity/keycloak/themes/identity/test/package-lock.json"
        self.assertTrue(lock.is_file(), "npm ci needs the lock file")

    def test_new_theme_gate_selects_the_new_theme_and_gates_the_trace_and_xss_tests(self):
        # AJA-4507: step P3 of decision note 0021. Firefox never runs.
        job = self.jobs["new-theme-tests"]
        self.assertNotIn("firefox", yaml.safe_dump(job).lower())
        self.assertEqual(job["defaults"]["run"]["working-directory"], "identity/keycloak/themes/identity/test")
        self.assertEqual(job["env"]["DOCKER_CONTEXT"], "default")
        start = find_step(job, "Start theme test environment with the new theme")
        self.assertEqual(start["env"]["IDENTITY_LOGIN_THEME"], "atonota")
        gate = find_step(job, "Server trace and XSS tests")
        self.assertNotIn("if", gate)
        self.assertFalse(gate.get("continue-on-error"))
        for spec in ("server-trace", "security"):
            self.assertTrue((ROOT / f"identity/keycloak/themes/identity/test/tests/{spec}.spec.ts").is_file())
        compose = (ROOT / "identity/keycloak/themes/identity/test/compose.yaml").read_text(encoding="utf-8")
        self.assertIn("keycloakify: ../../../keycloakify", compose)
        script = (ROOT / "identity/keycloak/themes/identity/test/bin/theme-dev.sh").read_text(encoding="utf-8")
        self.assertIn("select_login_theme", script)

    def test_theme_gate_reads_the_version_scope_from_the_base_commit(self):
        job = self.jobs["theme-tests"]
        checkout = job["steps"][0]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        # The base commit must be in the clone, or every pull request would run the full suite.
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        step = find_step(job, "Theme test scope")
        self.assertEqual(
            step["env"]["BASE_SHA"], "${{ github.event.pull_request.base.sha || github.event.before }}"
        )
        names = [s.get("name") for s in job["steps"]]
        self.assertLess(names.index("Theme test scope"), names.index("All theme tests after a version change"))
        self.assertLess(names.index("Theme tests"), names.index("All theme tests after a version change"))
        self.assertLess(
            names.index("All theme tests after a version change"), names.index("Stop theme test environment")
        )

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_version_change_runs_every_theme_test_and_propagates_failure(self):
        step = find_step(self.jobs["theme-tests"], "All theme tests after a version change")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            bin_dir = base / "bin"
            bin_dir.mkdir()
            npx = bin_dir / "npx"
            npx.write_text(FAKE_PYTHON_SCRIPT, encoding="utf-8")
            npx.chmod(npx.stat().st_mode | stat.S_IXUSR)
            log_file = base / "calls.log"
            env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_PYTHON_LOG": str(log_file)}
            # Example change: the scope step printed "full" for a changed version line.
            full = run_workflow_script(step["run"], base, extra_env={**env, "THEME_SCOPE": "full"})
            self.assertEqual(full.returncode, 0, full.stderr)
            self.assertEqual(log_file.read_text(encoding="utf-8").split(), ["--no-install", "playwright", "test"])
            log_file.unlink()
            failing = run_workflow_script(
                step["run"], base, extra_env={**env, "THEME_SCOPE": "full", "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing.returncode, 1)
            log_file.unlink()
            standard = run_workflow_script(step["run"], base, extra_env={**env, "THEME_SCOPE": "standard"})
            self.assertEqual(standard.returncode, 0, standard.stderr)
            self.assertFalse(log_file.exists())
            # A missing or unknown scope must not look like a pass.
            for scope_word in ("", "fulll"):
                with self.subTest(scope=scope_word):
                    broken = run_workflow_script(step["run"], base, extra_env={**env, "THEME_SCOPE": scope_word})
                    self.assertNotEqual(broken.returncode, 0)

    def test_login_screens_gate_builds_the_archive_and_runs_chromium_and_webkit(self):
        # AJA-6228: the sign-in screens are tested in their own folder. Firefox never runs.
        job = self.jobs["login-screens"]
        self.assertNotIn("firefox", yaml.safe_dump(job).lower())
        self.assertEqual(job["defaults"]["run"]["working-directory"], "identity/keycloak/keycloakify")
        build = find_step(job, "Build the theme archive")
        self.assertIn('export JAVA_HOME="$JAVA_HOME_21_X64"', run_lines(build))
        for name in ("Build the theme archive", "Unit tests", "Screen tests"):
            step = find_step(job, name)
            self.assertNotIn("if", step)
            self.assertFalse(step.get("continue-on-error"))
        config = (ROOT / "identity/keycloak/keycloakify/playwright.config.ts").read_text(encoding="utf-8")
        self.assertIn('name: "chromium"', config)
        self.assertIn('name: "webkit"', config)
        self.assertNotIn("firefox", config.lower())
        self.assertTrue((ROOT / "identity/keycloak/keycloakify/package-lock.json").is_file())

    def test_login_screens_gate_keeps_maven_packages_and_retries_rate_limits(self):
        # Maven Central answers 429 to busy GitHub runners. The theme build then fails with no code error.
        job = self.jobs["login-screens"]
        args = job["env"]["MAVEN_ARGS"]
        self.assertIn("-Daether.connector.http.retryHandler.count=10", args)
        self.assertIn("-Daether.connector.http.retryHandler.serviceUnavailable=429,503", args)
        self.assertIn("--settings ${{ github.workspace }}/identity/keycloak/keycloakify/maven-settings.xml -C ", args)
        settings = (ROOT / "identity/keycloak/keycloakify/maven-settings.xml").read_text(encoding="utf-8")
        self.assertIn("<mirrorOf>central</mirrorOf>", settings)
        self.assertIn("<url>https://maven-central.storage-download.googleapis.com/maven2/</url>", settings)
        cache = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/cache@"))
        self.assertEqual(cache["with"]["path"], "identity/keycloak/keycloakify/node_modules/.cache/keycloakify/.m2")
        self.assertEqual(cache["with"]["key"], "${{ steps.m2.outputs.name }}")
        naming = find_step(job, "Name the Maven cache")
        self.assertIn("hashFiles('identity/keycloak/keycloakify/package-lock.json')", naming["run"])
        names = [s.get("name") for s in job["steps"]]
        self.assertLess(names.index(cache["name"]), names.index("Build the theme archive"))

    def test_theme_image_build_retries_maven_rate_limits(self):
        dockerfile = (ROOT / "identity/keycloak/Dockerfile").read_text(encoding="utf-8")
        stage = dockerfile.split("AS theme-build", 1)[1].split("\nFROM ", 1)[0]
        self.assertIn("ENV MAVEN_ARGS=", stage)
        self.assertIn("retryHandler.count=10", stage)
        self.assertIn('ENV MAVEN_ARGS="--settings /theme/maven-settings.xml -C ', stage)

    def test_theme_gate_keeps_both_html_reports_in_separate_folders(self):
        # AJA-4648: the screenshot run must not overwrite the report of the first run.
        job = self.jobs["theme-tests"]
        tests = find_step(job, "Theme tests")
        shots = find_step(job, "Theme screenshots")
        folder_a = tests.get("env", {}).get("PLAYWRIGHT_HTML_REPORT")
        folder_b = shots.get("env", {}).get("PLAYWRIGHT_HTML_REPORT")
        self.assertTrue(folder_a and folder_b)
        self.assertNotEqual(folder_a, folder_b)
        upload = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
        paths = upload["with"]["path"]
        for folder in (folder_a, folder_b):
            self.assertIn(f"identity/keycloak/themes/identity/test/{folder}/", paths)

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

    def test_security_gate_has_no_skip_path(self):
        # PR #9 moved the code to the repository root, so the gate no longer checks a prerequisite.
        job = self.jobs["security"]
        self.assertNotIn("Check security gate prerequisites", [step.get("name") for step in job["steps"]])
        for step in job["steps"]:
            self.assertNotIn("id", step)
            self.assertNotIn("if", step)
            self.assertNotIn("::notice::", step.get("run", ""))
            self.assertNotIn("ready=false", step.get("run", ""))
        self.assertEqual(run_lines(find_step(job, "Security audit")), ["dev/bin/security-audit"])
        self.assertEqual(
            run_lines(find_step(job, "Security tool tests")),
            ["python3.12 -B -m unittest discover -s dev/security"],
        )
        self.assertNotIn("steps.prerequisites", self.text)
        self.assertNotIn("AJA-2619", self.text)

    def test_dev_tests_gate_has_no_skip_path(self):
        step = find_step(self.jobs["dev-tests"], "Development tests")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(
            run_lines(step), ["python3.14 -B -m unittest discover -s dev/tests"]
        )
        self.assertNotIn("::notice::", step["run"])
        self.assertNotIn("AJA-2620", step["run"])
        dev_tests_text = self.text.split("\n  dev-tests:\n", 1)[1].split("\n  naming:\n", 1)[0]
        for marker in ("e2e_ready", "residue_ready", "Skipping prerequisite-blocked dev-tests"):
            self.assertNotIn(marker, dev_tests_text)

    def test_dev_tests_gate_runs_the_bench_config_check_after_its_preparation(self):
        steps = self.jobs["dev-tests"]["steps"]
        names = [step.get("name") for step in steps]
        step = find_step(self.jobs["dev-tests"], "Bench config layers (G-38)")
        self.assertEqual(run_lines(step), [BENCH_PULL_COMMAND, BENCH_CONFIG_COMMAND])
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        # dev/bin/verify-config-layers uses the colima-factory Docker context.
        self.assertLess(
            names.index("Prepare Docker context for Compose tests"),
            names.index("Bench config layers (G-38)"),
        )
        image = next(
            line.split()[1]
            for line in (ROOT / "dev/Dockerfile.tenant").read_text(encoding="utf-8").splitlines()
            if line.startswith("FROM ")
        )
        self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_dev_tests_always_runs_and_propagates_failure(self):
        step = find_step(self.jobs["dev-tests"], "Development tests")
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            fake_bin = make_fake_python_bin(base)
            repo_dir = base / "repo"
            (repo_dir / "dev/tests").mkdir(parents=True)
            (repo_dir / "e2e").mkdir(parents=True)
            log_file = base / "calls.log"
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_PYTHON_LOG": str(log_file),
            }
            # The old skip markers must no longer turn any test file off. There is no .gitignore.
            (repo_dir / "dev/tests/test_e2e_stack.py").write_text(
                'STACK = ROOT / "old-folder/e2e/stack"\n', encoding="utf-8"
            )
            (repo_dir / "e2e/stack").write_text(
                "REPOSITORY = Path(__file__).resolve().parents[2]\n", encoding="utf-8"
            )
            (repo_dir / "dev/tests/test_release_residue.py").write_text(
                "REPO = Path(__file__).resolve().parents[3]\n", encoding="utf-8"
            )
            ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
            self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
            self.assertNotIn("::notice::", ready_run.stdout)
            self.assertEqual(
                log_file.read_text(encoding="utf-8").strip().splitlines(),
                ["-B -m unittest discover -s dev/tests"],
            )
            failing_run = run_workflow_script(
                step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
            )
            self.assertEqual(failing_run.returncode, 1)

    def test_api_ownership_tests_run_in_dev_tests_without_skip_path(self):
        # dev/tests only runs the registry check itself. These tests guard the check (AJA-6753).
        step = find_step(self.jobs["dev-tests"], "API ownership tests")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(
            run_lines(step), ["python3.14 -B -m unittest discover -s dev/api_ownership"]
        )

    def test_deploy_tests_gate_has_no_skip_path(self):
        step = find_step(self.jobs["deploy-tests"], "Deploy tests")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(
            run_lines(step), ["python3.14 -I -m unittest discover -s deploy/tests"]
        )
        self.assertNotIn("::notice::", step["run"])
        self.assertNotIn("AJA-2621", step["run"])

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_deploy_tests_always_runs_and_propagates_failure(self):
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
            # The old skip markers must no longer turn the gate off.
            (repo_dir / "deploy/tests/test_ci_browser_install.py").write_text(
                "# legacy site test\n", encoding="utf-8"
            )
            (repo_dir / "brand-exclusions.txt").write_text(
                "docs/" "standartlar/KARARLAR.md  # missing\n", encoding="utf-8"
            )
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

    def test_press_ai_gate_has_no_skip_path(self):
        # PR #28 added tools/press-ai, so the gate no longer checks a prerequisite.
        step = find_step(self.jobs["press-ai"], "press-ai tests")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(
            run_lines(step), ["python3.14 -I -m unittest discover -s tools/press-ai/tests"]
        )
        self.assertNotIn("AJA-2622", step["run"])

    def test_contract_press_ai_step_has_no_skip_path(self):
        step = find_step(self.jobs["contract"], "press-ai contract check")
        self.assertNotIn("if", step)
        self.assertFalse(step.get("continue-on-error"))
        self.assertEqual(
            run_lines(step), ["python3.14 -I tools/press-ai/server.py check-contract"]
        )
        self.assertNotIn("AJA-2623", step["run"])

    def test_no_gate_announces_a_skip(self):
        # Every prerequisite is on main. No step may print a notice and pass without running.
        self.assertNotIn("::notice::", self.text)
        self.assertNotIn("Skipping", self.text)
        for path in ("tools/press-ai/tests", "tools/press-ai/server.py"):
            self.assertTrue((ROOT / path).exists(), path)

    @unittest.skipIf(shutil.which("bash") is None, "bash is not installed")
    def test_press_ai_steps_always_run_and_propagate_failure(self):
        cases = (
            ("press-ai", "press-ai tests", "-I -m unittest discover -s tools/press-ai/tests"),
            ("contract", "press-ai contract check", "-I tools/press-ai/server.py check-contract"),
        )
        for job_id, step_name, call in cases:
            with self.subTest(step=step_name), tempfile.TemporaryDirectory() as temp_root:
                step = find_step(self.jobs[job_id], step_name)
                base = Path(temp_root)
                fake_bin = make_fake_python_bin(base)
                # The folder is empty on purpose. The old skip must not turn the step off.
                repo_dir = base / "repo"
                repo_dir.mkdir()
                log_file = base / "calls.log"
                env = {
                    "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_PYTHON_LOG": str(log_file),
                }
                ready_run = run_workflow_script(step["run"], repo_dir, extra_env=env)
                self.assertEqual(ready_run.returncode, 0, ready_run.stderr)
                self.assertEqual(
                    log_file.read_text(encoding="utf-8").strip().splitlines(), [call]
                )
                failing_run = run_workflow_script(
                    step["run"], repo_dir, extra_env={**env, "FAKE_PYTHON_EXIT": "1"}
                )
                self.assertEqual(failing_run.returncode, 1)


if __name__ == "__main__":
    unittest.main()
