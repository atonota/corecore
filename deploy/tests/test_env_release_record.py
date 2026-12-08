"""Tests for the signature that binds an environment release record (AJA-6833, finding B-1).

Run from the repository root:
    python3 -I -m unittest discover -s deploy/tests -p 'test_env_release*.py'
"""

import sys
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))

import env_release_record  # noqa: E402

SHA = "a" * 40
OLD_SHA = "b" * 40
KEY = b"k" * 32
TAG = "beta/2026-12-03.1"
# Computed outside this code base:
#   printf '%s' "$MESSAGE" | openssl dgst -sha256 -mac HMAC -macopt hexkey:6b6b...6b (32 bytes)
# MESSAGE is the 643 byte JSON text that the module documentation describes for this record.
SIGNATURE = "b2bbb94127ab2dd2a3542ad2f7aba1249e8252be626865d2f4d2cc3466ec24cd"


def record(**changes):
    apps = ("frappe", "erpnext", "hrms", "platform_core", "hrms_tr", "tr_localization")
    release_record = {
        "environment": "beta",
        "source_commit": SHA,
        "kind": "promote",
        "request_id": "101",
        "manifest": {
            "source_environment": "alpha",
            "completed_at": "2026-12-02T22:00:00Z",
            "apps": dict.fromkeys(apps, SHA),
            "frontend_commit": SHA,
            "identity_version": "1.2.3",
            "jenkins_build": "34",
            "signature": SIGNATURE,
        },
    }
    release_record.update(changes)
    return release_record


class SignatureTests(unittest.TestCase):
    def test_sign_matches_independent_value(self):
        self.assertEqual(env_release_record.sign(KEY, record()), SIGNATURE)

    def test_sign_ignores_existing_signature(self):
        unsigned = record()
        del unsigned["manifest"]["signature"]
        self.assertEqual(env_release_record.sign(KEY, unsigned), SIGNATURE)

    def test_verify_accepts_signed_record_on_its_tag(self):
        env_release_record.verify(KEY, record(), TAG, SHA)

    def test_reject_each_changed_field(self):
        # The tag is passed as the changed record would claim it, so only the signature can object.
        changes = {
            "environment": ("rc", "rc/2026-12-03.1", SHA),
            "source_commit": (OLD_SHA, TAG, OLD_SHA),
            "kind": ("rollback", TAG, SHA),
            "request_id": ("102", TAG, SHA),
        }
        for field, (changed, tag, commit) in changes.items():
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "signature"):
                env_release_record.verify(KEY, record(**{field: changed}), tag, commit)

    def test_reject_changed_manifest(self):
        changed = record()
        changed["manifest"]["apps"]["frappe"] = OLD_SHA
        with self.assertRaisesRegex(ValueError, "signature"):
            env_release_record.verify(KEY, changed, TAG, SHA)

    def test_reject_other_key(self):
        with self.assertRaisesRegex(ValueError, "signature"):
            env_release_record.verify(b"x" * 32, record(), TAG, SHA)

    def test_reject_non_ascii_signature_as_value_error(self):
        changed = record()
        changed["manifest"]["signature"] = "ş" * 64
        with self.assertRaisesRegex(ValueError, "signature"):
            env_release_record.verify(KEY, changed, TAG, SHA)

    def test_reject_short_key(self):
        for call in (lambda: env_release_record.sign(b"k" * 31, record()),
                     lambda: env_release_record.verify(b"k" * 31, record(), TAG, SHA),
                     lambda: env_release_record.sign("k" * 32, record())):
            with self.assertRaisesRegex(ValueError, "key"):
                call()

    def test_reject_unexpected_record_shape(self):
        extra = record(note="x")
        missing = record()
        del missing["kind"]
        for invalid in (extra, missing, record(manifest="text"), record(request_id=101), []):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "record"):
                env_release_record.verify(KEY, invalid, TAG, SHA)


class ProtectedTagTests(unittest.TestCase):
    """The protected tag, not the editable release text, names the environment and the commit."""

    def test_reject_tag_of_other_environment(self):
        for tag in ("rc/2026-12-03.1", "prod/2026-12-03.1", "beta-x/2026-12-03.1",
                    "beta/2026-12-03.0", "beta/2026-12-03", "main", "beta/2026-12-03.1\n"):
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, "tag"):
                env_release_record.verify(KEY, record(), tag, SHA)

    def test_reject_tag_at_other_commit(self):
        with self.assertRaisesRegex(ValueError, "tag"):
            env_release_record.verify(KEY, record(), TAG, OLD_SHA)


if __name__ == "__main__":
    unittest.main()
