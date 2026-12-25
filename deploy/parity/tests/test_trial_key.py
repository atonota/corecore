# SPDX-License-Identifier: MIT
"""A second parity run must never destroy the original backup key."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import trial_key


class TrialKeyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "site_config.json")
        self.saved = Path(self.path + ".trial-key")
        self.initial = {"backup_encryption_key": "original"}
        Path(self.path).write_text(json.dumps(self.initial))

    def test_interrupted_trial_cannot_be_overwritten(self):
        trial_key.begin_trial(self.path, "first", "trial")
        self.assertEqual(self.saved.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            trial_key.begin_trial(self.path, "second", "new")
        with self.assertRaises(RuntimeError):
            trial_key.finish_trial(self.path, "second", lambda: None)
        trial_key.finish_trial(self.path, "first", lambda: None)
        self.assertEqual(json.loads(Path(self.path).read_text()), self.initial)
        self.assertFalse(self.saved.exists())

    def test_failed_replacement_keeps_both_files(self):
        with patch.object(trial_key.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                trial_key.begin_trial(self.path, "first", "trial")
        self.assertEqual(json.loads(Path(self.path).read_text()), self.initial)
        self.assertTrue(self.saved.exists())
        trial_key.finish_trial(self.path, "first", lambda: None)
        self.assertFalse(self.saved.exists())

    def test_failed_recovery_can_be_retried(self):
        trial_key.begin_trial(self.path, "first", "trial")
        with patch.object(trial_key.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                trial_key.finish_trial(self.path, "first", lambda: None)
        self.assertTrue(self.saved.exists())
        trial_key.finish_trial(self.path, "first", lambda: None)
        self.assertEqual(json.loads(Path(self.path).read_text()), self.initial)

    def test_interrupted_settings_restore_keeps_recovery_copy(self):
        def fail():
            raise OSError

        trial_key.begin_trial(self.path, "first", "trial")
        with self.assertRaises(OSError):
            trial_key.finish_trial(self.path, "first", fail)
        self.assertTrue(self.saved.exists())
        trial_key.finish_trial(self.path, "first", lambda: None)
        self.assertFalse(self.saved.exists())
