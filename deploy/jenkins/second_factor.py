# SPDX-License-Identifier: MIT
"""Second factor of a prod request (AJA-7351, plan AJA-6767 section 8).

A prod promotion and a prod rollback need a six digit number from the owner's phone. The number
follows RFC 6238 with SHA-1 and a 30 second slice, as phone apps produce it. The seed stays on
the prod Jenkins machine. The bot never sees it.

Rules of verify:
  - the number of the current slice or of the slice before passes, an older one does not
  - an accepted slice and every older slice never pass again
  - five wrong numbers in a row close prod for fifteen minutes
  - the number is never written to the state file, to a message or to the output

The state file holds the last accepted slice, the count of wrong numbers and the end of the lock.
One exclusive lock covers reading and writing it, so two runs cannot accept the same slice.
Only the standard library is used.
"""

import base64
import binascii
import fcntl
import hashlib
import hmac
import json
import os
import struct
from pathlib import Path

STEP_SECONDS = 30
DIGITS = 6
MAX_WRONG = 5
LOCK_SECONDS = 15 * 60
MIN_SECRET_BYTES = 16

MISSING, WRONG, USED, LOCKED, STATE = "missing", "wrong", "used", "locked", "state"
MESSAGES = {
    MISSING: "the request holds no second factor",
    WRONG: "the second factor is wrong",
    USED: "this second factor or a newer one was already accepted",
    LOCKED: "too many wrong second factors, prod is closed for a while",
    STATE: "the second factor state cannot be read",
}


class SecondFactorError(ValueError):
    """The second factor did not pass. kind is one of the names above."""

    def __init__(self, kind):
        super().__init__(MESSAGES[kind])
        self.kind = kind


def decode_secret(text):
    """Read the seed as phone apps show it: base32, any case, spaces allowed."""
    if not isinstance(text, str):
        raise SecondFactorError(STATE)
    compact = "".join(text.split()).upper()
    compact += "=" * (-len(compact) % 8)
    try:
        secret = base64.b32decode(compact)
    except (binascii.Error, ValueError):
        raise SecondFactorError(STATE) from None
    if len(secret) < MIN_SECRET_BYTES:
        raise SecondFactorError(STATE)
    return secret


def totp(secret, step, digits=DIGITS):
    """The number of one 30 second slice (RFC 6238 over RFC 4226, SHA-1)."""
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


def _whole(candidate):
    return isinstance(candidate, int) and not isinstance(candidate, bool) and candidate >= 0


def _read_state(path):
    if not path.exists():
        return {"last_step": 0, "wrong": 0, "locked_until": 0}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SecondFactorError(STATE) from None
    names = ("last_step", "wrong", "locked_until")
    if not isinstance(state, dict) or not all(_whole(state.get(name)) for name in names):
        raise SecondFactorError(STATE)
    return {name: state[name] for name in names}


def _write_state(path, state):
    partial = path.with_name(path.name + ".new")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, path)


def _matching_step(secret, code, current):
    """The slice whose number equals code, or None. Both slices are always compared."""
    found = None
    if isinstance(code, str) and len(code) == DIGITS and code.isascii() and code.isdigit():
        for step in (current - 1, current):
            if hmac.compare_digest(totp(secret, step), code):
                found = step
    return found


def verify(secret, code, state_path, now):
    """Accept the number once and return its slice, or raise SecondFactorError."""
    path = Path(state_path)
    guard = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX)
        state = _read_state(path)
        if now < state["locked_until"]:
            raise SecondFactorError(LOCKED)
        if code is None or code == "":
            raise SecondFactorError(MISSING)
        step = _matching_step(secret, code, int(now) // STEP_SECONDS)
        if step is None:
            state["wrong"] += 1
            closed = state["wrong"] >= MAX_WRONG
            if closed:
                state["wrong"] = 0
                state["locked_until"] = int(now) + LOCK_SECONDS
            _write_state(path, state)
            raise SecondFactorError(LOCKED if closed else WRONG)
        if step <= state["last_step"]:
            raise SecondFactorError(USED)
        _write_state(path, {"last_step": step, "wrong": 0, "locked_until": 0})
        return step
    finally:
        os.close(guard)
