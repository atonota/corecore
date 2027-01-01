# SPDX-License-Identifier: MIT
"""Route only the repository owner's internal branches to the test runners."""

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


class RoutingTests(unittest.TestCase):
    def test_owner_only_with_hosted_fallback(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        targets = {
            "module-boundaries",
            "security",
            "ai-readiness",
            "dev-tests",
            "naming",
            "deploy-tests",
            "e2e-tests",
            "press-ai",
            "contract",
            "keycloak-theme",
            "theme-tests",
            "new-theme-tests",
            "login-screens",
            "press-install",
            "identity-sync",
            "build-and-test",
        }
        sections = re.split(r"^  ([a-z][a-z0-9-]*):\s*\n", text.split("\njobs:\n", 1)[1], flags=re.M)
        jobs = dict(zip(sections[1::2], sections[2::2]))
        self.assertFalse(targets - jobs.keys())
        for name, body in jobs.items():
            with self.subTest(job=name):
                route = body.split("runs-on:", 1)[1].splitlines()[0].strip()
                if name not in targets:
                    self.assertNotIn("b3d-ci", route)
                    continue
                self.assertEqual(
                    route,
                    (
                        "${{ github.event_name == 'pull_request' && "
                        "github.event.pull_request.head.repo.full_name == github.repository && "
                        "github.event.pull_request.user.login == 'karacaismail' && "
                        "github.actor == 'karacaismail' && github.base_ref == 'main' && "
                        "vars.B3D_CI == '1' && 'b3d-ci-v1' || 'ubuntu-24.04' }}"
                    ),
                )
                self.assertIn("timeout-minutes:", body)
                if name == "login-screens":
                    self.assertIn("openjdk-21-jdk-headless maven", body)
                    self.assertIn("JAVA_HOME_21_X64=", body)
                if name in {"security", "ai-readiness", "dev-tests", "deploy-tests",
                            "keycloak-theme", "theme-tests", "new-theme-tests"}:
                    self.assertIn("sudo systemctl start docker", body)
                    self.assertIn("docker info >/dev/null", body)
                    self.assertIn("docker compose version", body)
