# SPDX-License-Identifier: MIT
"""The module bridge is an opt-in target, outside release and normal trial images."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "deploy/images/tenant-trial.Dockerfile"


class SuiteModulesTrialTest(unittest.TestCase):
    def test_bridge_is_only_built_when_selected(self):
        recipe = TRIAL.read_text()
        stages = re.findall(r"^FROM (.+)$", recipe, re.MULTILINE)
        self.assertEqual(stages, [
            "${TENANT_IMAGE} AS trial", "trial AS suite-modules-trial", "trial AS default-trial",
        ])
        base, rest = recipe.split("FROM trial AS suite-modules-trial")
        bridge, default = rest.split("FROM trial AS default-trial")
        self.assertFalse(default.strip())
        release = (ROOT / "deploy/images/tenant.Dockerfile").read_text()
        for marker in ("suite_modules", "add_frappe_parts.py", "FRAPPE17_COMMIT"):
            with self.subTest(marker=marker):
                self.assertIn(marker, bridge)
                self.assertNotIn(marker, base)
                self.assertNotIn(marker, release)
        self.assertNotIn("suite-modules-trial", (ROOT / "deploy/parity/parity.py").read_text())
        self.assertNotIn("suite-modules-trial", (ROOT / "deploy/bin/build-release").read_text())

    def test_bridge_keeps_the_pinned_suite_and_requires_a_single_installation(self):
        recipe = TRIAL.read_text()
        self.assertEqual(recipe.count("https://github.com/frappe/suite.git"), 1)
        self.assertNotIn("suite-assets.tar.gz", recipe)
        _, marker, target = recipe.partition("FROM trial AS suite-modules-trial")
        self.assertTrue(marker)
        self.assertIn("ARG FRAPPE17_COMMIT=bf9b89cdc325c546b08fba12b5ff0ba2cd2447f6", target)
        self.assertIn('test "$(git -C /tmp/frappe17 rev-parse HEAD)" = "$FRAPPE17_COMMIT"', target)
        patches = (
            "0001-mail-list-headers.patch",
            "0002-core-sign-in-rules.patch",
            "0003-archived-file-space.patch",
        )
        for filename in patches:
            with self.subTest(patch=filename):
                self.assertIn(filename, target)
                patch = ROOT / "apps/suite_modules/suite-patches" / filename
                self.assertTrue(patch.is_file() and patch.stat().st_size > 0)
        self.assertIn('test -s "apps/suite_modules/suite-patches/$item"', target)
        self.assertIn('patch -d apps/suite -p1 --fuzz=0 < "apps/suite_modules/suite-patches/$item"', target)
        self.assertIn("uv pip install --python env/bin/python --no-deps -e apps/suite_modules", target)
        self.assertIn("uv pip check --python env/bin/python", target)
        self.assertIn('test "$(grep -cx suite sites/apps.txt)" = 1', target)
        self.assertIn(r"s/^suite$/suite_modules\nsuite/", target)
