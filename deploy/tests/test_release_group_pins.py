"""Check the approved Press and Release Group pins without contacting a server."""

import json
from pathlib import Path
import unittest


DEPLOY = Path(__file__).resolve().parents[1]


class ReleaseGroupPinsTest(unittest.TestCase):
    def setUp(self):
        self.pins = json.loads((DEPLOY / "environments" / "release-group-v16.json").read_text())

    def test_press_pin_matches_production_image(self):
        press = self.pins["press"]
        self.assertEqual(press, {
            "tag": "v0.154.1",
            "commit": "7a4384d5eec9f0f0dce4124e9dd48b106e51222f",
        })
        dockerfile = (DEPLOY / "images" / "press.Dockerfile").read_text().splitlines()
        self.assertIn(f'ARG PRESS_TAG={press["tag"]}', dockerfile)
        self.assertIn(f'ARG PRESS_COMMIT={press["commit"]}', dockerfile)

    def test_release_group_pins(self):
        group = self.pins["release_group"]
        self.assertEqual(group["frappe_version"], {"name": "Version 16", "default": 1})
        self.assertEqual(group["bench_dependency_version"], {
            "name": "Version 16",
            "PYTHON_VERSION": "3.14",
            "NODE_VERSION": "24.12.0",
            "WKHTMLTOPDF_VERSION": "0.12.6",
            "BENCH_VERSION": "5.31.0",
            "PIP": "25.3",
            "NVM": "0.39.x",
        })
        self.assertEqual(group["app_branches"], {
            **dict.fromkeys(("frappe", "erpnext", "hrms", "payments", "webshop"), "version-16"),
            "frappe/crm": "main",
        })
        self.assertEqual(group["environment_variables"], {
            "TZ": "Europe/Istanbul",
            "LANG": "tr_TR.UTF-8",
        })
        self.assertEqual(group["use_app_cache"], 1)
        self.assertEqual(group["use_delta_builds"], 1)
        self.assertEqual(self.pins["site_policy"], {
            "skip_auto_updates": 1,
            "initial_months": 6,
            "manual_deploy_window": "weekly",
        })
