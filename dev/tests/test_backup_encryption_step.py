# SPDX-License-Identifier: MIT
"""G-49: test the backup encryption step without a Frappe site.

This test loads `platform_core.config.backup_encryption` with stand-in modules so CI runs it without a site.
"""

import base64
import importlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
KEY_NAME = "backup_encryption_key"
# The mask of a usual run: the other accounts may read a new file.
USUAL_MASK = 0o022
SETTING = ("System Settings", "encrypt_backup")
# The first six bits of these bytes are 111110, the sign "-" in URL-safe base64.
DASH_BYTES = b"\xf8" + bytes(31)
PLAIN_BYTES = b"n" * 32
DASH_FIRST = base64.urlsafe_b64encode(DASH_BYTES).decode()
PLAIN_FIRST = base64.urlsafe_b64encode(b"k" * 32).decode()
# 32 bytes whose text holds both signs of URL-safe base64, "-" and "_", after the first character.
SIGNS_INSIDE = base64.urlsafe_b64encode(b"kkk" + b"\xfb\xef\xbe" * 4 + b"\xff" * 15 + b"kk").decode()
OPERATOR_WORDS = "words an operator chose"
# Keys in another form than the one the backup tool writes. The step must refuse each one.
OTHER_FORMS = (
    OPERATOR_WORDS,
    "words\0more words",
    "too-short",
    PLAIN_FIRST + "A",
    PLAIN_FIRST[:20] + ";" + PLAIN_FIRST[21:],
    PLAIN_FIRST[:20] + ";" + PLAIN_FIRST[20:],
    PLAIN_FIRST[:20] + " " + PLAIN_FIRST[20:],
    PLAIN_FIRST[:20] + " " + PLAIN_FIRST[21:],
    PLAIN_FIRST[:20] + "\n" + PLAIN_FIRST[21:],
    PLAIN_FIRST[:-1],
    PLAIN_FIRST[:-1] + "A",
    PLAIN_FIRST + "\n",
    12345,
    -5,
    ["a", "list"],
    {"a": "mapping"},
    True,
)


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
        # The folder of the sites holds the common file, and one folder for the site.
        self.common_file = Path(folder.name) / "common_site_config.json"
        self.own_file = Path(folder.name) / "site" / "site_config.json"
        self.own_file.parent.mkdir()
        self.own_file.write_text("{}", encoding="utf-8")
        self.own_file.chmod(0o600)
        # The mode of the site's own file at the time of each write.
        self.modes = []
        # True for a writer that puts a new file in the place of the old one.
        self.writer_makes_the_file_anew = False
        self.addCleanup(os.umask, os.umask(USUAL_MASK))

    def own_config(self):
        return json.loads(self.own_file.read_text(encoding="utf-8"))

    def own_mode(self):
        return stat.S_IMODE(self.own_file.stat().st_mode)

    def empty_site(self):
        """Stop the stand-ins of the case before and start from a site that holds nothing."""
        self.doCleanups()
        self.setUp()

    def write_config(self, name, written):
        self.events.append(("config", name))
        config = json.dumps(self.own_config() | {name: written})
        if self.writer_makes_the_file_anew:
            # The mask of the run decides who may read the new file from its first byte on.
            self.own_file.unlink()
            made = os.open(self.own_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            os.close(made)
        self.modes.append(("config", self.own_mode()))
        self.own_file.write_text(config, encoding="utf-8")
        self.conf[name] = written

    def clear_cache(self):
        self.events.append(("cache",))

    def set_single(self, doctype, field, written):
        self.events.append(("setting", field, written))
        self.modes.append(("setting", self.own_mode()))
        self.singles[(doctype, field)] = written

    def load_step(self, *, held=None, common=None, setting=0, random_bytes=(PLAIN_BYTES,)):
        """`held` is the key in the site's own file; `common` is the key of the common file."""
        if common is not None:
            self.common_file.write_text(json.dumps({KEY_NAME: common}), encoding="utf-8")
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
                local=SimpleNamespace(sites_path=str(self.common_file.parent)),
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
        # The backup tool takes an empty or false value for a missing key.
        for held in (None, "", False, 0, []):
            with self.subTest(held=held):
                self.empty_site()
                self.load_step(held=held).apply()
                self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
                written = [("config", KEY_NAME), ("setting", "encrypt_backup", 1), ("cache",)]
                self.assertEqual(self.events, written)

    def test_existing_dash_key_is_preserved_for_operator_recovery(self):
        step = self.load_step(held=DASH_FIRST)
        with self.assertRaises(step.frappe.ValidationError):
            step.apply()
        self.assertEqual(self.own_config()[KEY_NAME], DASH_FIRST)
        self.assertEqual(self.events, [])

    def test_key_that_may_have_encrypted_a_backup_stays(self):
        self.assertTrue("-" in SIGNS_INSIDE and "_" in SIGNS_INSIDE)
        for held in (PLAIN_FIRST, SIGNS_INSIDE):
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

    def test_own_copy_of_the_key_of_the_common_file_stops_the_step(self):
        # Every site on the bench reads the common file, so this key is no key of the site alone.
        # A copy in another form gets the same message: the operator must first find the sites
        # and the kept backups of the common key, and a new key in the own file would hide that.
        for case, held in enumerate((PLAIN_FIRST, "too-short", OPERATOR_WORDS, 12345)):
            for setting in (0, 1):
                with self.subTest(case=case, setting=setting):
                    self.empty_site()
                    step = self.load_step(held=held, common=held, setting=setting)
                    with self.assertRaises(step.frappe.ValidationError) as stopped:
                        step.apply()
                    self.assertEqual(str(stopped.exception), step.SHARED_KEY)
                    self.assertNotIn(str(held), str(stopped.exception))
                    self.assertEqual(self.own_config(), {KEY_NAME: held})
                    self.assertEqual(self.singles[SETTING], setting)
                    self.assertEqual(self.events, [])

    def test_common_file_without_a_key_leaves_the_own_key_in_use(self):
        self.common_file.write_text(json.dumps({"db_host": "made-up"}), encoding="utf-8")
        self.load_step(held=PLAIN_FIRST).apply()
        self.assertEqual(self.own_config(), {KEY_NAME: PLAIN_FIRST})
        self.assertEqual(self.singles[SETTING], 1)

    def test_key_in_another_form_stops_the_step_and_stays(self):
        for case, held in enumerate(OTHER_FORMS):
            for setting in (0, 1):
                with self.subTest(case=case, setting=setting):
                    self.empty_site()
                    step = self.load_step(held=held, setting=setting)
                    with self.assertRaises(step.frappe.ValidationError) as stopped:
                        step.apply()
                    self.assertEqual(str(stopped.exception), step.UNUSABLE_KEY)
                    self.assertEqual(self.own_config(), {KEY_NAME: held})
                    self.assertEqual(self.events, [])

    def test_messages_say_to_keep_the_key_before_it_is_removed(self):
        step = self.load_step()
        shared, unusable = step.SHARED_KEY, step.UNUSABLE_KEY
        self.assertTrue(shared.startswith("The backup key of this site is the key in common_site_config"))
        self.assertLess(shared.index("First keep that key"), shared.index("Remove it from"))
        self.assertIn("kept backups", shared)
        # The key that every site could read goes to no site: each site gets a new key of its own.
        self.assertLess(
            shared.index("Do not copy it into a site_config.json"), shared.index("Remove it from")
        )
        self.assertIn("from every site_config.json that holds a copy of it", shared)
        self.assertIn("a new key of its own for each site", shared)
        self.assertNotIn("move the key", shared)
        self.assertLess(unusable.index("First keep it in the secret store"), unusable.index("or remove it"))
        self.assertIn("kept backup", unusable)

    def test_key_in_another_form_that_is_no_copy_of_the_common_key_gets_its_own_message(self):
        for common in (PLAIN_FIRST, "too-short"):
            with self.subTest(common=common[:3]):
                self.empty_site()
                step = self.load_step(held=OPERATOR_WORDS, common=common)
                with self.assertRaises(step.frappe.ValidationError) as stopped:
                    step.apply()
                self.assertEqual(str(stopped.exception), step.UNUSABLE_KEY)
                self.assertEqual(self.events, [])

    def test_own_file_that_other_accounts_can_read_is_closed_before_the_key_is_used(self):
        # The key is in the site's own file. The live trial of G-49 takes mode 0600 and no other.
        for held in (None, PLAIN_FIRST):
            # The owner cannot read a file of mode 0: the step closes the file before it reads it.
            for mode in (0o644, 0o640, 0o400, 0o660, 0o000):
                with self.subTest(held=held is not None, mode=oct(mode)):
                    self.empty_site()
                    step = self.load_step(held=held)
                    self.own_file.chmod(mode)
                    step.apply()
                    self.assertEqual(self.own_mode(), 0o600)
                    self.assertEqual({held_mode for _, held_mode in self.modes}, {0o600})
                    self.assertEqual(self.singles[SETTING], 1)

    def test_own_file_is_closed_also_when_the_step_stops_at_its_key(self):
        for held, common in ((OPERATOR_WORDS, None), (PLAIN_FIRST, PLAIN_FIRST)):
            with self.subTest(common=common is not None):
                self.empty_site()
                step = self.load_step(held=held, common=common)
                self.own_file.chmod(0o644)
                with self.assertRaises(step.frappe.ValidationError):
                    step.apply()
                self.assertEqual(self.own_mode(), 0o600)

    def test_own_file_that_cannot_be_closed_stops_the_step(self):
        for held in (None, PLAIN_FIRST):
            with self.subTest(held=held is not None):
                self.empty_site()
                step = self.load_step(held=held)
                self.own_file.chmod(0o644)
                kept = self.own_config()
                with (
                    patch.object(step.os, "chmod", side_effect=PermissionError("made-up")),
                    self.assertRaises(step.frappe.ValidationError) as stopped,
                ):
                    step.apply()
                self.assertEqual(str(stopped.exception), step.OPEN_KEY_FILE)
                self.assertNotIn(PLAIN_FIRST, str(stopped.exception))
                self.assertIn("0600", str(stopped.exception))
                self.assertEqual((self.own_config(), self.singles[SETTING], self.events), (kept, 0, []))

    def test_file_that_the_writer_of_the_key_makes_anew_is_closed_from_its_first_byte(self):
        step = self.load_step()
        self.writer_makes_the_file_anew = True
        # No later change of the mode may be what closes the file: the key is in it by then.
        with patch.object(step.os, "chmod", side_effect=PermissionError("made-up")):
            step.apply()
        self.assertEqual(self.modes, [("config", 0o600), ("setting", 0o600)])
        self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
        self.assertEqual(self.singles[SETTING], 1)

    def test_mask_of_the_run_is_as_before_after_the_key_is_written(self):
        self.load_step().apply()
        self.assertEqual(os.umask(USUAL_MASK), USUAL_MASK)
        self.empty_site()
        step = self.load_step()
        with (
            patch.object(step, "update_site_config", side_effect=OSError("made-up")),
            self.assertRaises(OSError),
        ):
            step.apply()
        self.assertEqual(os.umask(USUAL_MASK), USUAL_MASK)
        self.assertEqual(self.singles[SETTING], 0)

    def test_unusable_key_of_the_common_file_does_not_stop_the_step(self):
        for common in ("", DASH_FIRST):
            with self.subTest(common=common[:1]):
                self.empty_site()
                self.load_step(common=common).apply()
                self.assertEqual(self.own_config()[KEY_NAME], base64.urlsafe_b64encode(PLAIN_BYTES).decode())
                self.assertEqual(self.singles[SETTING], 1)

    def test_own_key_is_kept_when_the_common_file_holds_another(self):
        self.load_step(held=PLAIN_FIRST, common=SIGNS_INSIDE).apply()
        self.assertEqual(self.own_config(), {KEY_NAME: PLAIN_FIRST})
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
        self.load_step(held=PLAIN_FIRST, setting=1).apply()
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
