# SPDX-License-Identifier: MIT
"""Shared first step of every operations job (AJA-7351, plan AJA-6767 sections 6 and 8).

The bot starts a Jenkins job with a signed request. A job runs this check before it opens a key
or changes anything. A job started by hand has no signed request, so it stops here (H-1, H-4).

A request is "<body>.<signature>":
  body       base64url of a JSON object, without padding
  signature  HMAC-SHA-256 of the body text with the shared key, as 64 hex digits
Both parts use only letters, digits, "-" and "_". A request with any other character is refused
before it is decoded, so a shell sign in it reaches nothing (SB-29).

Fields of the JSON object:
  v             1
  id            request number, 16 to 64 of [A-Za-z0-9_-]; a preview and its run differ
  command       id of the command in the command list
  params        parameter values of the command
  sender        chat account number of the sender
  message       chat message number
  time          seconds since 1970 when the bot signed the request
  mode          "preview" or "run"
  confirmed_at  seconds since 1970 of the confirmation, when one was given
  digest        SHA-256 of the release list the preview showed, when there was one
  code          second factor for prod, when one was given

Order of the check. Each step refuses with a code of reasons.json:
  1. shape and signature, compared in constant time           request_invalid
  2. age: at most ten minutes old                              request_invalid
  3. command, values, job parameters, job path and mode        request_invalid
  4. confirmation: needed, and at most five minutes old        not_confirmed
  5. request number: checked and stored in one step            request_invalid
  6. second factor for prod, on the machine that holds it      not_confirmed
The number is stored before the second factor is read, so a replayed request cannot count as
another wrong number. The release list digest is a later step of a job: check_digest.

Every value comes from an environment variable, never from the command line of a shell step.
The second factor is never printed and never written. Only the standard library is used.
"""

import base64
import binascii
import fcntl
import hashlib
import hmac
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import command_list  # noqa: E402
import second_factor  # noqa: E402

MAX_AGE_SECONDS = 10 * 60
MAX_CONFIRM_AGE_SECONDS = 5 * 60
# A clock of the bot may be this far ahead of the clock of Jenkins.
CLOCK_SLACK_SECONDS = 60
MIN_KEY_BYTES = 32
MODES = ("preview", "run")

REQUEST_INVALID = "request_invalid"
NOT_CONFIRMED = "not_confirmed"
PREVIEW_CHANGED = "preview_changed"

REQUEST = re.compile(r"([A-Za-z0-9_-]{1,8000})\.([0-9a-f]{64})")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REQUIRED = ("v", "id", "command", "params", "sender", "message", "time", "mode")
OPTIONAL = ("confirmed_at", "digest", "code")
NUMBERS_FILE = "request-numbers"
SECOND_FACTOR_FILE = "second-factor.json"


class RequestRefused(Exception):
    """The request did not pass. reason is a code of reasons.json, detail stays in the job log."""

    def __init__(self, reason, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _whole(candidate):
    return isinstance(candidate, int) and not isinstance(candidate, bool) and candidate >= 0


def _signature(key, body):
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()


def encode_request(payload, key):
    """Sign a request the way the bot does. The tests and the bot use the same shape."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    body = base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii").rstrip("=")
    return f"{body}.{_signature(key, body)}"


def _unique(pairs):
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError("a key appears twice")
    return dict(pairs)


def _shape_problem(payload):
    if not isinstance(payload, dict):
        return "the body is not a mapping"
    if not set(REQUIRED) <= set(payload) or not set(payload) <= set(REQUIRED + OPTIONAL):
        return "the body holds a wrong set of fields"
    params = payload["params"]
    checks = (
        payload["v"] == 1 and not isinstance(payload["v"], bool),
        isinstance(payload["id"], str) and REQUEST_ID.fullmatch(payload["id"]),
        isinstance(payload["command"], str),
        isinstance(params, dict)
        and all(isinstance(name, str) and isinstance(params[name], str) for name in params),
        _whole(payload["sender"]),
        _whole(payload["message"]),
        _whole(payload["time"]),
        payload["mode"] in MODES,
        "confirmed_at" not in payload or _whole(payload["confirmed_at"]),
        "digest" not in payload
        or (isinstance(payload["digest"], str) and DIGEST.fullmatch(payload["digest"])),
        "code" not in payload or isinstance(payload["code"], str),
    )
    return None if all(checks) else "a field of the body has a wrong value"


def read_request(text, key):
    """Return the fields of a request whose shape and signature are right."""
    if not isinstance(key, bytes) or len(key) < MIN_KEY_BYTES:
        raise RequestRefused(REQUEST_INVALID, "the signing key is missing or too short")
    match = REQUEST.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise RequestRefused(REQUEST_INVALID, "the job was started without a signed request")
    body, signature = match.groups()
    if not hmac.compare_digest(_signature(key, body), signature):
        raise RequestRefused(REQUEST_INVALID, "the signature is wrong")
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (binascii.Error, ValueError):
        raise RequestRefused(REQUEST_INVALID, "the body cannot be read") from None
    problem = _shape_problem(payload)
    if problem:
        raise RequestRefused(REQUEST_INVALID, problem)
    return payload


def use_number(state_dir, number, issued, now):
    """Store a request number. Refuse it when it is already stored.

    One exclusive lock covers the check and the write, so two runs cannot both pass. A number
    leaves the file only when its request is too old to pass the age check again.
    """
    folder = Path(state_dir)
    path = folder / NUMBERS_FILE
    guard = os.open(folder / (NUMBERS_FILE + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX)
        used = {}
        if path.exists():
            try:
                used = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                used = None
            if not isinstance(used, dict) or not all(_whole(entry) for entry in used.values()):
                raise RequestRefused(REQUEST_INVALID, "the request number file cannot be read")
        if number in used:
            raise RequestRefused(REQUEST_INVALID, "the request number was already used")
        oldest = now - MAX_AGE_SECONDS - CLOCK_SLACK_SECONDS
        kept = {name: stamp for name, stamp in used.items() if stamp >= oldest}
        kept[number] = issued
        partial = folder / (NUMBERS_FILE + ".new")
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(kept, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
    finally:
        os.close(guard)


def _job_path(command, values):
    def fill(match):
        return values.get(match.group(1), "")

    return command_list.PLACEHOLDER.sub(fill, str(command.get("job")))


def _needs_second_factor(command, values, read_only):
    """A run that names prod needs the number. A list cannot switch this off (SB-30).

    The one exception needs two sources to agree: the list says the command only reads, and the
    job file itself says that it only reads.
    """
    if command_list.PROD not in values.values():
        return False
    return not (read_only and command.get("risk") == "read")


def check(text, *, key, command, job_name, job_params, mode, now, state_dir,
          second_factor_secret=None, read_only=False):
    """Run the whole first step. Return the checked fields without the second factor."""
    payload = read_request(text, key)
    age = now - payload["time"]
    if age > MAX_AGE_SECONDS or age < -CLOCK_SLACK_SECONDS:
        raise RequestRefused(REQUEST_INVALID, "the request is too old or from the future")

    if not isinstance(command, dict) or payload["command"] != command.get("id"):
        raise RequestRefused(REQUEST_INVALID, "the request is for another command")
    try:
        values = command_list.resolve_values(command, payload["params"])
    except command_list.CommandListError as error:
        raise RequestRefused(REQUEST_INVALID, str(error)) from None
    if payload["mode"] != mode:
        raise RequestRefused(REQUEST_INVALID, "the mode of the job is not the mode of the request")
    if dict(job_params) != values:
        raise RequestRefused(
            REQUEST_INVALID, "the parameters of the job are not the parameters of the request"
        )
    if job_name != _job_path(command, values):
        raise RequestRefused(REQUEST_INVALID, "the request is for another job")

    running = mode == "run"
    if running and command_list.confirm_required(command, values):
        confirmed = payload.get("confirmed_at")
        if confirmed is None:
            raise RequestRefused(NOT_CONFIRMED, "the request holds no confirmation")
        if now - confirmed > MAX_CONFIRM_AGE_SECONDS or confirmed - now > CLOCK_SLACK_SECONDS:
            raise RequestRefused(NOT_CONFIRMED, "the confirmation is too old or from the future")

    use_number(state_dir, payload["id"], payload["time"], now)

    if running and _needs_second_factor(command, values, read_only):
        if second_factor_secret is None:
            raise RequestRefused(NOT_CONFIRMED, "this machine holds no second factor seed")
        try:
            second_factor.verify(
                second_factor_secret, payload.get("code"),
                Path(state_dir) / SECOND_FACTOR_FILE, now,
            )
        except second_factor.SecondFactorError as error:
            raise RequestRefused(NOT_CONFIRMED, str(error)) from None

    verified = {name: payload[name] for name in REQUIRED + ("confirmed_at", "digest")
                if name in payload}
    verified["params"] = values
    return verified


def list_digest(release_list):
    """Digest of a release list as the preview prints it and the run compares it."""
    return hashlib.sha256(release_list).hexdigest()


def check_digest(text, key, release_list):
    """Refuse a run whose release list is not the list the owner saw in the preview (SB-28)."""
    payload = read_request(text, key)
    expected = payload.get("digest")
    if expected is None or not hmac.compare_digest(list_digest(release_list), expected):
        raise RequestRefused(PREVIEW_CHANGED, "the release list is not the list of the preview")


def _read_key(environ):
    name = environ.get("OPS_REQUEST_KEY_FILE", "")
    try:
        return base64.b64decode(Path(name).read_bytes().strip(), validate=True)
    except (OSError, binascii.Error, ValueError):
        raise RequestRefused(REQUEST_INVALID, "the signing key file cannot be read") from None


def _read_command(environ):
    try:
        published = json.loads(Path(environ.get("OPS_COMMAND_LIST", "")).read_text("utf-8"))
        listing = published["list"]
    except (OSError, ValueError, KeyError, TypeError):
        raise RequestRefused(REQUEST_INVALID, "the published command list cannot be read") from None
    if command_list.check_command_list(listing):
        raise RequestRefused(REQUEST_INVALID, "the published command list breaks a rule")
    wanted = environ.get("OPS_COMMAND")
    for command in listing["commands"]:
        if command["id"] == wanted:
            return command
    raise RequestRefused(REQUEST_INVALID, "the job names a command that is not in the list")


def _read_secret(environ):
    name = environ.get("OPS_SECOND_FACTOR_FILE")
    if not name:
        return None
    try:
        return second_factor.decode_secret(Path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RequestRefused(NOT_CONFIRMED, "the second factor seed cannot be read") from None


def verify_from_environment(environ, now, command=None):
    """The step of a job: read every value from the environment and write the checked fields."""
    command = command or _read_command(environ)
    params = command.get("params") or {}
    verified = check(
        environ.get("REQUEST"),
        key=_read_key(environ),
        command=command,
        job_name=environ.get("JOB_NAME"),
        job_params={name: environ[name] for name in params if name in environ},
        mode=environ.get("MODE"),
        now=now,
        state_dir=environ.get("OPS_STATE_DIR", ""),
        second_factor_secret=_read_secret(environ),
        read_only=environ.get("OPS_READ_ONLY") == "1",
    )
    target = environ.get("OPS_VERIFIED")
    if target:
        Path(target).write_text(json.dumps(verified, sort_keys=True) + "\n", encoding="utf-8")
    return verified


def digest_from_environment(environ):
    try:
        release_list = Path(environ.get("OPS_RELEASE_LIST", "")).read_bytes()
    except OSError:
        raise RequestRefused(PREVIEW_CHANGED, "the release list cannot be read") from None
    check_digest(environ.get("REQUEST"), _read_key(environ), release_list)


def run(arguments, environ, command=None):
    """Entry of the command line. Prints the reason code of a refusal and nothing of the request."""
    try:
        if arguments == ["verify"]:
            verified = verify_from_environment(environ, int(time.time()), command)
            print(f"request {verified['id']} passed: {verified['command']} {verified['mode']}")
        elif arguments == ["digest"]:
            digest_from_environment(environ)
            print("the release list is the list of the preview")
        else:
            print("usage: request_check.py verify | digest", file=sys.stderr)
            return 2
    except RequestRefused as refused:
        print(f"refused: {refused.reason}: {refused.detail}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"refused: {REQUEST_INVALID}: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], os.environ))
