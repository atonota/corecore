# SPDX-License-Identifier: MIT
"""Check production endpoint selection without network access."""

import importlib.util
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "images" / "tenant-egress.py"
SPEC = importlib.util.spec_from_file_location("tenant_egress", SOURCE)
EGRESS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EGRESS)


class TenantEgressTest(unittest.TestCase):
    def test_identity_uses_the_same_fallback_as_the_application(self):
        with tempfile.TemporaryDirectory() as folder:
            sites = Path(folder)
            (sites / "common_site_config.json").write_text(json.dumps({
                "keycloak_public_url": "https://public.example.test",
            }))
            (sites / "internal.test").mkdir()
            (sites / "internal.test" / "site_config.json").write_text(json.dumps({
                "keycloak_internal_url": "https://internal.example.test",
            }))
            with patch.object(EGRESS, "SITES", sites), patch.dict(os.environ, {
                "ATONOTA_TENANT_SITES": "public.test internal.test",
                "TENANT_EGRESS_SMTP_HOST": "",
                "TENANT_EGRESS_SMTP_PORT": "",
            }, clear=True):
                endpoints = EGRESS.configured_endpoints()

        self.assertEqual(set(endpoints), {
            ("tenant-db", 3306), ("tenant-redis-cache", 6379), ("tenant-redis-queue", 6379),
            ("public.example.test", 443), ("internal.example.test", 443),
        })

    def test_mail_requires_both_settings(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(EGRESS, "SITES", Path(folder)):
            with patch.dict(os.environ, {
                "ATONOTA_TENANT_SITES": "",
                "TENANT_EGRESS_SMTP_HOST": "mail.example.test",
                "TENANT_EGRESS_SMTP_PORT": "587",
            }, clear=True):
                self.assertIn(("mail.example.test", 587), EGRESS.configured_endpoints())
                os.environ["TENANT_EGRESS_SMTP_PORT"] = ""
                with self.assertRaises(ValueError):
                    EGRESS.configured_endpoints()

    def test_each_destination_must_have_its_own_permitted_address(self):
        records = [
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))],
        ]
        with patch.object(socket, "getaddrinfo", side_effect=records), self.assertRaises(ValueError):
            EGRESS.resolve_endpoints([("allowed.example.test", 443), ("invalid.example.test", 443)])
