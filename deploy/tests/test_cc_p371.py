# SPDX-License-Identifier: MIT
"""Keep the development and release builds on the same tested ERPNext image."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class TenantImageTest(unittest.TestCase):
    def test_both_builds_use_the_release_digest(self):
        pins = dict(
            line.split("=", 1)
            for line in (ROOT / "deploy/parity/release.env").read_text().splitlines()
            if line and not line.startswith("#")
        )
        image = pins["PARITY_BASE_IMAGE"]
        self.assertRegex(image, r"^frappe/erpnext:v[\d.]+@sha256:[a-f0-9]{64}$")
        self.assertEqual(image.split("@")[0], "frappe/erpnext:v" + pins["PARITY_ERPNEXT_VERSION"])
        for key, minimum in (("FRAPPE", (16, 68, 0)), ("ERPNEXT", (16, 64, 0))):
            version = tuple(map(int, pins[f"PARITY_{key}_VERSION"].split(".")))
            self.assertEqual(version[0], 16)
            self.assertGreaterEqual(version, minimum)
        for filename in ("dev/Dockerfile.tenant", "deploy/images/tenant.Dockerfile"):
            with self.subTest(filename=filename):
                lines = (ROOT / filename).read_text().splitlines()
                self.assertEqual([line for line in lines if line.startswith("FROM ")], ["FROM " + image])
