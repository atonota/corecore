"""The request isolation runner picks its Docker context from FS_COLIMA_PROFILE.

The check reads the script text. It starts no process, so it needs no Docker.
"""

import re
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "run-request-isolation"
SETTINGS = Path(__file__).resolve().parents[2] / "dev" / "security" / "container-settings"
PROFILE_CASE = re.compile(r'case "\$\{FS_COLIMA_PROFILE:-factory\}" in\n(.*?)\nesac', re.DOTALL)


class RequestIsolationRunnerTests(unittest.TestCase):
    def setUp(self):
        self.source = RUNNER.read_text(encoding="utf-8")

    def test_profile_arms_match_the_shared_container_settings(self):
        runner_case = PROFILE_CASE.search(self.source)
        shared_case = PROFILE_CASE.search(SETTINGS.read_text(encoding="utf-8"))
        self.assertIsNotNone(runner_case, "The runner must branch on FS_COLIMA_PROFILE")
        self.assertIsNotNone(shared_case)
        self.assertEqual(runner_case.group(1), shared_case.group(1))
        for arm in ("factory) docker_command=(docker --context colima-factory)", "default) docker_command=(docker --context colima)"):
            with self.subTest(arm=arm):
                self.assertIn(arm, runner_case.group(1))
        self.assertIn("exit 2", runner_case.group(1))

    def test_container_starts_only_through_the_selected_command(self):
        starts = [line.strip() for line in self.source.splitlines() if re.search(r"\brun --rm\b", line)]
        self.assertEqual(len(starts), 1, starts)
        self.assertTrue(starts[0].startswith('"${docker_command[@]}" run --rm'), starts[0])
        self.assertIn("--network none", starts[0])
        self.assertIn("--pull never", starts[0])


if __name__ == "__main__":
    unittest.main()
