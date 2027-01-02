# SPDX-License-Identifier: MIT
"""Three gates run on the own test machines, and only while enough machines are idle.

GitHub runs at most 20 jobs at once for the whole organization. These gates give their places back.
`theme-tests` stays on the hosted machines. WebKit is about three times slower than Chromium on the
three CPUs of an own machine, and the focus tests reached their time limit there.
The server keeps `B3D_IDLE` at 1 only while enough machines are idle, so a busy server never makes a
pull request wait. `B3D_CI` is the manual off switch.
"""

import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
ROUTED = {"dev-tests", "deploy-tests", "login-screens"}
ROUTE = (
    "${{ github.event_name == 'pull_request' && "
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "github.event.pull_request.user.login == 'karacaismail' && "
    "github.actor == 'karacaismail' && github.base_ref == 'main' && "
    "vars.B3D_CI == '1' && vars.B3D_IDLE == '1' && 'b3d-ci-v1' || 'ubuntu-24.04' }}"
)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]

    def test_only_the_named_gates_may_leave_the_hosted_machines(self):
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual(job["runs-on"], ROUTE if name in ROUTED else "ubuntu-24.04")

    def test_a_fork_another_author_and_a_busy_server_stay_on_hosted_machines(self):
        for condition in (
            "github.event.pull_request.head.repo.full_name == github.repository",
            "github.event.pull_request.user.login == 'karacaismail'",
            "github.actor == 'karacaismail'",
            "vars.B3D_CI == '1'",
            "vars.B3D_IDLE == '1'",
        ):
            with self.subTest(condition=condition):
                self.assertIn(f"{condition} && ", ROUTE)
        self.assertTrue(ROUTE.endswith("|| 'ubuntu-24.04' }}"))

    def test_the_clean_machine_gets_docker_and_java_before_they_are_used(self):
        for name, tool, first_use in (
            ("dev-tests", "Make sure Docker runs", "Prepare Docker context for Compose tests"),
            ("deploy-tests", "Make sure Docker runs", "Deploy tests"),
            ("login-screens", "Install JDK 21 and Maven on the own machine", "Build the theme archive"),
        ):
            with self.subTest(job=name):
                names = [step.get("name") for step in self.jobs[name]["steps"]]
                self.assertLess(names.index(tool), names.index(first_use))


if __name__ == "__main__":
    unittest.main()
