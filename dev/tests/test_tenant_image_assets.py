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

    def test_dev_image_builds_the_same_apps_as_the_deploy_image(self):
        self.assertEqual(built_apps(DEV_DOCKERFILE), built_apps(DEPLOY_DOCKERFILE))


if __name__ == "__main__":
    unittest.main()
