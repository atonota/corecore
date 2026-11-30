"""The Press invitation preview client (AJA-3546, AJA-3548).

Press previews a team invitation with its own client, `press-invite-preview`. That client is
in the preview list only. It previews invitations and does nothing else. `press-service` stays
in the deletion list only, so it still gets 403 on `/v1/invitations`.
"""

from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from identity_sync.config import ConfigError, load_settings

from . import test_access_matrix as matrix
from . import test_config_cli
from .test_access_matrix import AGENT, INVITATION, PRESS, STALE, Row

PRESS_PREVIEW = "press-invite-preview"
PACKAGE = Path(__file__).resolve().parents[1]
EXAMPLES = (PACKAGE / ".env.example", PACKAGE.parents[1] / "deploy" / "settings" / "identity-sync.production.env.example")


def _setting(path: Path, name: str) -> frozenset[str]:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return frozenset(part.strip() for part in line.split("=", 1)[1].split(",") if part.strip())
    return frozenset()


class PressInvitePreviewAccessTest(matrix.MatrixCase):
    """The press preview client over real HTTP, with the stand-in verifier."""

    make_verifier = matrix.AccessMatrixTest.make_verifier
    credential = matrix.AccessMatrixTest.credential

    def setUp(self) -> None:
        super().setUp()
        settings = self.stack.app.settings
        self.stack.app.settings = dataclasses.replace(settings, preview_azp=frozenset({AGENT, PRESS_PREVIEW}))
        self.serve(self.make_verifier())

    def status(self, azp: str, method: str, path: str, body: object) -> int:
        return self.send(Row("press", method, path, body, azp, 0, azp), self.credential(azp))

    def test_press_preview_client_previews_an_invitation(self) -> None:
        status = self.status(PRESS_PREVIEW, "POST", "/v1/invitations", {**INVITATION, "dry_run": True})
        self.assertEqual(status, 200)

    def test_press_preview_client_cannot_execute_an_invitation(self) -> None:
        before = self.writes()
        self.assertEqual(self.status(PRESS_PREVIEW, "POST", "/v1/invitations", {**INVITATION, **STALE}), 403)
        self.assertEqual(self.writes(), before)

    def test_press_preview_client_cannot_delete_or_reach_platform_queues(self) -> None:
        deletion = {"issuer": self.stack.issuer, "subject": "x", "reauthenticated_at": int(self.now) - 10}
        self.assertEqual(self.status(PRESS_PREVIEW, "POST", "/v1/account-deletions", deletion), 403)
        self.assertEqual(self.status(PRESS_PREVIEW, "POST", "/v1/recovery-key-removals", deletion), 403)
        self.assertEqual(self.status(PRESS_PREVIEW, "POST", "/v1/reconcile", {"dry_run": True}), 403)
        self.assertEqual(self.status(PRESS_PREVIEW, "GET", "/v1/operations", None), 403)

    def test_press_service_still_cannot_call_invitations(self) -> None:
        self.assertEqual(self.status(PRESS, "POST", "/v1/invitations", {**INVITATION, "dry_run": True}), 403)


class PressInvitePreviewSettingsTest(unittest.TestCase):
    ENV = {**test_config_cli.ConfigTest.ENV, "IDENTITY_SYNC_PREVIEW_AZP": f"ai-agent, {PRESS_PREVIEW}"}

    def test_press_preview_client_is_a_preview_client(self) -> None:
        settings = load_settings(self.ENV)
        self.assertIn(PRESS_PREVIEW, settings.preview_azp)
        self.assertNotIn(PRESS_PREVIEW, settings.deletion_azp | settings.execute_azp | settings.operator_azp)

    def test_one_client_in_two_lists_is_still_refused(self) -> None:
        # The shared-client ban of config.py stays. Neither Press client may hold both rights.
        for deletion in (PRESS_PREVIEW, f"press-service, {PRESS_PREVIEW}"):
            with self.subTest(deletion=deletion), self.assertRaises(ConfigError):
                load_settings({**self.ENV, "IDENTITY_SYNC_DELETION_AZP": deletion})
        with self.assertRaises(ConfigError):
            load_settings({**self.ENV, "IDENTITY_SYNC_PREVIEW_AZP": f"{PRESS_PREVIEW}, press-service"})

    def test_example_settings_list_the_press_preview_client(self) -> None:
        for path in EXAMPLES:
            with self.subTest(path=path.name):
                self.assertIn(PRESS_PREVIEW, _setting(path, "IDENTITY_SYNC_PREVIEW_AZP"))
                self.assertEqual(_setting(path, "IDENTITY_SYNC_DELETION_AZP"), frozenset({PRESS}))


if __name__ == "__main__":
    unittest.main()
