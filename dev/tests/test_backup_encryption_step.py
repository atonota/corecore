# SPDX-License-Identifier: MIT
"""G-49: test the backup encryption step without a Frappe site.

The site-backed tests live in `apps/platform_core/platform_core/tests/test_backup_encryption.py`.
This test loads `platform_core.config.backup_encryption` with stand-in modules so CI runs it without a site.
"""

import base64
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
KEY_NAME = "backup_encryption_key"
SETTING = ("System Settings", "encrypt_backup")
# The first six bits of these bytes are 111110, the sign "-" in URL-safe base64.
DASH_BYTES = b"\xf8" + bytes(31)
PLAIN_BYTES = b"n" * 32
DASH_FIRST = base64.urlsafe_b64encode(DASH_BYTES).decode()
OPERATOR_WORDS = "words an operator chose"


def _module(name, is_package=False, **attrs):
    module = ModuleType(name)
    if is_package:
        module.__path__ = []
    module.__dict__.update(attrs)
    return module


class BackupEncryptionStepTests(unittest.TestCase):
    def setUp(self):
        # `conf` is what the process reads: the common file and the site's own file together.
        self.conf = {}
        self.singles = {}
        self.events = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.own_file = Path(folder.name) / "site_config.json"
        self.own_file.write_text("{}", encoding="utf-8")

    def own_config(self):
        return json.loads(self.own_file.read_text(encoding="utf-8"))

    def empty_site(self):
        """Stop the stand-ins of the case before and start from a site that holds nothing."""
        self.doCleanups()
        self.setUp()

    def write_config(self, name, written):
        self.events.append(("config", name))
        self.own_file.write_text(json.dumps(self.own_config() | {name: written}), encoding="utf-8")
        self.conf[name] = written

    def clear_cache(self):
        self.events.append(("cache",))

    def set_single(self, doctype, field, written):
        self.events.append(("setting", field, written))
        self.singles[(doctype, field)] = written

    def load_step(self, *, held=None, common=None, setting=0, random_bytes=(PLAIN_BYTES,)):
        """`held` is the key in the site's own file; `common` is the key of the common file."""
        if common is not None:
            self.conf[KEY_NAME] = common
        if held is not None:
            self.own_file.write_text(json.dumps({KEY_NAME: held}), encoding="utf-8")
            self.conf[KEY_NAME] = held
        self.singles[SETTING] = setting
        sys_settings = "frappe.core.doctype.system_settings.system_settings"
        stand_ins = {
            "frappe": _module(
                "frappe",
                is_package=True,
                conf=self.conf,
                ValidationError=type("ValidationError", (Exception,), {}),
                get_site_path=lambda name: str(self.own_file.with_name(name)),
                db=SimpleNamespace(
                    get_single_value=lambda doctype, field: self.singles.get((doctype, field)),
                    set_single_value=self.set_single,
                ),
            ),
            "frappe.installer": _module("frappe.installer", update_site_config=self.write_config),
            sys_settings: _module(sys_settings, clear_system_settings_cache=self.clear_cache),
        }
        for name in list(stand_ins):
            while "." in name:
                name, _ = name.rsplit(".", 1)
                stand_ins.setdefault(name, _module(name, is_package=True))
        for name, module in stand_ins.items():
            if "." in name:
                parent, child = name.rsplit(".", 1)
                setattr(stand_ins[parent], child, module)
        for cm in (patch.dict(sys.modules, stand_ins), patch.object(sys, "path", [str(APP), *sys.path])):
            cm.start()
            self.addCleanup(cm.stop)
        for name in list(sys.modules):
            if name == "platform_core" or name.startswith("platform_core."):
                sys.modules.pop(name, None)
        step = importlib.import_module("platform_core.config.backup_encryption")
        cm = patch.object(step.os, "urandom", side_effect=list(random_bytes))
        cm.start()
        self.addCleanup(cm.stop)
        return step

    def test_site_without_a_key_gets_one_before_the_setting_is_turned_on(self):
        for held in (None, ""):
            with self.subTest(held=held):
                self.empty_site()
                self.load_step(held=held).apply()
                self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
                written = [("config", KEY_NAME), ("setting", "encrypt_backup", 1), ("cache",)]
                self.assertEqual(self.events, written)

    def test_key_that_begins_with_a_dash_is_replaced(self):
        self.load_step(held=DASH_FIRST).apply()
        self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
        self.assertEqual(self.singles[SETTING], 1)

    def test_key_that_may_have_encrypted_a_backup_stays(self):
        for held in (base64.urlsafe_b64encode(b"k" * 32).decode(), OPERATOR_WORDS):
            with self.subTest(held=held[:5]):
                self.empty_site()
                self.load_step(held=held).apply()
                self.assertEqual(self.own_config()[KEY_NAME], held)
                self.assertEqual(self.events, [("setting", "encrypt_backup", 1), ("cache",)])

    def test_key_that_only_the_common_file_supplies_stops_the_step(self):
        for setting in (0, 1):
            with self.subTest(setting=setting):
                self.empty_site()
                step = self.load_step(common=OPERATOR_WORDS, setting=setting)
                with self.assertRaises(step.frappe.ValidationError) as stopped:
                    step.apply()
                self.assertNotIn(OPERATOR_WORDS, str(stopped.exception))
                self.assertIn("common_site_config.json", str(stopped.exception))
                self.assertEqual(self.own_config(), {})
                self.assertEqual(self.events, [])

    def test_unusable_key_of_the_common_file_does_not_stop_the_step(self):
        for common in ("", DASH_FIRST):
            with self.subTest(common=common[:1]):
                self.empty_site()
                self.load_step(common=common).apply()
                self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
                self.assertEqual(self.singles[SETTING], 1)

    def test_own_key_is_kept_when_the_common_file_holds_another(self):
        self.load_step(held=OPERATOR_WORDS, common="another key").apply()
        self.assertEqual(self.own_config(), {KEY_NAME: OPERATOR_WORDS})
        self.assertEqual(self.events, [("setting", "encrypt_backup", 1), ("cache",)])

    def test_new_key_never_begins_with_a_dash(self):
        step = self.load_step(random_bytes=(DASH_BYTES, DASH_BYTES, PLAIN_BYTES))
        self.assertTrue(DASH_FIRST.startswith("-"))
        self.assertEqual(step.new_key(), base64.urlsafe_b64encode(PLAIN_BYTES).decode())

    def test_second_run_writes_nothing(self):
        step = self.load_step()
        step.apply()
        del self.events[:]
        step.apply()
        self.assertEqual(self.events, [])

    def test_setting_that_is_on_is_not_written_again(self):
        self.load_step(held=OPERATOR_WORDS, setting=1).apply()
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
