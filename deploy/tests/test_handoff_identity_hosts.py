"""Identity hosts in the handoff documents follow IDENTITY_DOMAIN (AJA-5195).

The brand scan skips docs/handoff/, so the identity settings are checked here.

    python3 -I -m unittest discover -s deploy/tests
"""

import unittest
from pathlib import Path

from test_dns_draft import identity_domain

ROOT = Path(__file__).resolve().parents[2]
HANDOFF = ROOT / "docs" / "handoff"
PLATFORMS = HANDOFF / "atonota-login-platforms.md"
HARDENING = HANDOFF / "keycloak-hardening.md"
# Built from parts, so a plain grep for the old spelling finds only the guard test.
OLD_LOGIN_PREFIX = ".".join(["api", "login", ""])


def line_with(path, needle):
    for line in path.read_text(encoding="utf-8").splitlines():
        if needle in line:
            return line
    raise AssertionError(f"{path.name}: no line with {needle!r}")


class HandoffIdentityHostTests(unittest.TestCase):
    def test_platform_base_is_the_identity_domain(self):
        line = line_with(PLATFORMS, "Prod ortamında")
        domain = identity_domain()
        self.assertIn(f"`{domain}`", line)
        self.assertIn(f"`alpha.{domain}`", line)
        self.assertIn("IDENTITY_DOMAIN", line)

    def test_login_dns_record_uses_the_identity_zone(self):
        line = line_with(PLATFORMS, "Alan adı sorumlusu kaydı")
        self.assertIn("kaydı `IDENTITY_DOMAIN` ayarının belirlediği DNS bölgesine", line)
        self.assertIn(f"`pass.{identity_domain()}` kaydını", line)
        self.assertIn(f"`{identity_domain()}` bölgesine", line)

    def test_rc_login_host_follows_the_identity_domain(self):
        line = line_with(HARDENING, "RC adresi")
        self.assertIn(f"`pass.rc.{identity_domain()}`", line)

    def test_no_old_login_spelling(self):
        for path in (PLATFORMS, HARDENING):
            self.assertNotIn(OLD_LOGIN_PREFIX, path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
