# SPDX-License-Identifier: MIT
"""Check that the local tenant image builds the front-end assets of every app it installs.

Frappe looks up `hrms.bundle.js` in sites/assets/assets.json. When an app is not built,
the lookup misses and the page asks for the bare path `/hrms.bundle.js`. That request
returns 404 for the tenant manager (AJA-511).
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEV_DOCKERFILE = ROOT / "dev/Dockerfile.tenant"
DEPLOY_DOCKERFILE = ROOT / "deploy/images/tenant.Dockerfile"
TRIAL_DOCKERFILE = ROOT / "deploy/images/tenant-trial.Dockerfile"


def built_apps(dockerfile):
    """Return the apps that the `bench build --apps` line of the Dockerfile builds."""
    text = dockerfile.read_text(encoding="utf-8")
    match = re.search(r"bench build --apps (\S+)", text)
    if match is None:
        return set()
    return set(match.group(1).split(","))


def installed_apps(dockerfile):
    """Return the apps that the Dockerfile appends to sites/apps.txt."""
    text = dockerfile.read_text(encoding="utf-8")
    apps = set()
    for block in re.findall(r"printf '((?:\\n[a-z_]+)+)\\n' >> sites/apps.txt", text):
        apps.update(name for name in block.split("\\n") if name)
    return apps


class TenantImageAssetsTest(unittest.TestCase):
    def test_every_installed_app_is_built(self):
        installed = installed_apps(DEV_DOCKERFILE)
        # HRMS left the product scope on 23 December 2026. The core apps must still be built.
        self.assertTrue({"platform_core", "tr_localization"} <= installed)
        self.assertLessEqual(installed, built_apps(DEV_DOCKERFILE))

    def test_dev_image_builds_the_apps_of_the_deploy_and_trial_images(self):
        trial = built_apps(TRIAL_DOCKERFILE)
        self.assertEqual(built_apps(DEV_DOCKERFILE), built_apps(DEPLOY_DOCKERFILE) | trial)
        # The trial apps stay out of the release image (CC-P385).
        self.assertFalse(built_apps(DEPLOY_DOCKERFILE) & trial)
        self.assertEqual(installed_apps(TRIAL_DOCKERFILE), trial)

    def test_every_package_ships_the_critical_message_list(self):
        """Product code reads this file at run time (CC-P429). A missing file gives HTTP 500."""
        name = "critical_messages.json"
        copies = re.findall(r"^COPY .*$", DEPLOY_DOCKERFILE.read_text(encoding="utf-8"), re.M)
        target = "/home/frappe/frappe-bench/apps/platform_core/contracts/"
        self.assertTrue([line for line in copies if f"contracts/{name}" in line and line.endswith(target)])
        ignore = Path(f"{DEPLOY_DOCKERFILE}.dockerignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(f"!contracts/{name}", ignore)
        self.assertIn(f'"{name}"', (ROOT / "deploy/press/pack").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
