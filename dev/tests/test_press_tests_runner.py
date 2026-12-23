# SPDX-License-Identifier: MIT
"""dev/bin/press-tests runs the press_tr suite on a disposable Press stack (AJA-1317).

Jenkins runs this script in the stage "Gate: press_tr tests". The test replaces docker and
python3.14 with fake scripts, so it needs no Docker daemon and no Press bench.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev" / "bin" / "press-tests"

FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_LOG"
case " $* " in
	*" exec "*) cat > /dev/null ;;
esac
if [ -n "${FAKE_DOCKER_FAIL:-}" ] && [[ "$*" == *"$FAKE_DOCKER_FAIL"* ]]; then
	exit 1
fi
case " $* " in
	*" ps "*) echo c0ffee ;;
	*" --env-file "*)
		all="$*"
		env_file="${all#*--env-file }"
		env_file="${env_file%% *}"
		cp "$env_file" "$FAKE_ENV_COPY" 2>/dev/null || true
		;;
esac
exit 0
"""

FAKE_PYTHON = """#!/usr/bin/env bash
printf 'python3.14 %s\\n' "$*" >> "$FAKE_LOG"
printf 'python3.14 env COMPOSE_PROJECT_NAME=%s PRESS_ENV_FILE=%s\\n' \\
	"${COMPOSE_PROJECT_NAME:-}" "${PRESS_ENV_FILE:-}" >> "$FAKE_LOG"
"""


class PressTestsRunner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.bin = base / "bin"
        self.bin.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("python3.14", FAKE_PYTHON)):
            path = self.bin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.log = base / "calls.log"
        self.env_copy = base / "env-copy"

    def run_script(self, **extra):
        env = {key: setting for key, setting in os.environ.items() if not key.startswith(("GIT_", "PRESS_"))}
        env.update(
            PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            FAKE_LOG=str(self.log),
            FAKE_ENV_COPY=str(self.env_copy),
            PANE_PORT="4100",
        )
        env.update(extra)
        env = {key: setting for key, setting in env.items() if setting is not None}
        return subprocess.run(
            [str(SCRIPT)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
        )

    def calls(self):
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def test_builds_installs_runs_the_suite_and_removes_the_stack(self):
        run = self.run_script()
        self.assertEqual(run.returncode, 0, run.stderr)
        calls = self.calls()
        self.assertTrue(any(" compose " in call and " up " in call for call in calls), calls)
        self.assertTrue(any("cp " in call and "apps/press_tr" in call for call in calls), calls)
        self.assertTrue(any("exec -T web bash -s" in call for call in calls), calls)
        # run.sh: host tests of dev/press, then the bench suite inside the web container.
        self.assertTrue(any(call.startswith("python3.14 -B -m unittest discover -s dev/press") for call in calls))
        self.assertTrue(any("label=com.docker.compose.project=fs-press-tr-test-4100" in call for call in calls))
        self.assertTrue(any(" exec -i " in call and "PRESS_TEST_PANEL_URL" in call for call in calls), calls)
        self.assertIn("down -v", calls[-1])

    def test_compose_settings_do_not_leak_into_the_host_tests(self):
        # dev/press host tests read the Compose project name. The runner's own name must not reach them.
        run = self.run_script()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("python3.14 env COMPOSE_PROJECT_NAME= PRESS_ENV_FILE=", self.calls())

    def test_the_stack_is_removed_when_the_install_fails(self):
        run = self.run_script(FAKE_DOCKER_FAIL="exec -T web bash -s")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("down -v", self.calls()[-1])
        self.assertFalse(any(" exec -i " in call for call in self.calls()))

    def test_passwords_are_random_and_the_env_file_is_removed(self):
        run = self.run_script()
        self.assertEqual(run.returncode, 0, run.stderr)
        text = self.env_copy.read_text(encoding="utf-8")
        values = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        for key in ("PTR_DB_PASSWORD", "PTR_ADMIN_PASSWORD"):
            self.assertGreaterEqual(len(values[key]), 32, key)
            self.assertNotIn("example", values[key])
        self.assertNotEqual(values["PTR_DB_PASSWORD"], values["PTR_ADMIN_PASSWORD"])
        env_file = next(c for c in self.calls() if "--env-file" in c).split("--env-file ", 1)[1].split()[0]
        self.assertFalse(Path(env_file).exists())

    def test_missing_pane_port_stops_before_docker(self):
        run = self.run_script(PANE_PORT=None)
        self.assertEqual(run.returncode, 2)
        self.assertIn("PANE_PORT", run.stderr)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
