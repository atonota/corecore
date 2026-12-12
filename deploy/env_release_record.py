#!/usr/bin/env python3
"""Signature that binds an environment release record (plan AJA-6767, section 12; AJA-6833 B-1).

Jenkins signs a record before it starts `.github/workflows/env-release.yml`. The rollback job
verifies the record that it reads back from the release page. Both sides call this module, so
they hash the same bytes. Python 3.9+, standard library only.

A record is the JSON object that the workflow publishes in the release text:

    {"environment": ..., "source_commit": ..., "kind": ..., "request_id": ..., "manifest": {...}}

The signed bytes are that object without `manifest.signature`, written as JSON with sorted
keys, no spaces around the separators, and encoded as UTF-8. The signature is the lower case
hexadecimal HMAC-SHA-256 of those bytes. It is stored in `manifest.signature`.

The release text can be edited by anyone who can write to the repository. The tag cannot:
a rule set protects it. `verify` therefore takes the tag name and the tag commit from the
caller and refuses a record that names another environment or another commit.
"""

import hashlib
import hmac
import json
import re

FIELDS = ("environment", "source_commit", "kind", "request_id")
MIN_KEY_BYTES = 32


def _signed_bytes(key, record):
    if not isinstance(key, bytes) or len(key) < MIN_KEY_BYTES:
        raise ValueError(f"Signing key must be at least {MIN_KEY_BYTES} bytes")
    if (not isinstance(record, dict) or record.keys() != {*FIELDS, "manifest"}
            or not isinstance(record["manifest"], dict)
            or any(not isinstance(record[field], str) for field in FIELDS)):
        raise ValueError("Unexpected release record shape")
    manifest = {name: entry for name, entry in record["manifest"].items() if name != "signature"}
    return json.dumps({**record, "manifest": manifest}, sort_keys=True,
                      separators=(",", ":")).encode()


def sign(key, record):
    """Return the signature for a record. An existing `manifest.signature` is ignored."""
    return hmac.new(key, _signed_bytes(key, record), hashlib.sha256).hexdigest()


def verify(key, record, tag_name, tag_commit):
    """Raise ValueError unless the record is signed and belongs to the protected tag."""
    expected = sign(key, record)
    tag = rf"{re.escape(record['environment'])}/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}\.[1-9][0-9]*"
    if not isinstance(tag_name, str) or re.fullmatch(tag, tag_name) is None:
        raise ValueError("Protected tag names another environment")
    if tag_commit != record["source_commit"]:
        raise ValueError("Protected tag points to another commit")
    signature = record["manifest"].get("signature")
    if not isinstance(signature, str) or not hmac.compare_digest(expected.encode(), signature.encode()):
        raise ValueError("Release record signature does not match")
