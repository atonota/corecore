"""The shared first step of every operations job keeps its rules (AJA-7351, plan AJA-6767 sections 6 and 8).

deploy/jenkins/request_check.py checks the signed request of the bot before a job does anything:
signature, age, single use, parameters, confirmation, second factor for prod and the digest of the
release list. The tests use a clock they pass in, a signing key made in the test and the RFC 6238
example seed. No test reaches a server.

    python3.14 -B -m unittest discover -s deploy/jenkins/tests -v
"""

import base64
import copy
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import yaml

JENKINS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(JENKINS))

import request_check  # noqa: E402
import second_factor  # noqa: E402

NOW = 1234567890
SIGNED = object()
SIGNING_KEY = bytes(range(32))
RFC_SEED = b"1234567890" * 2
DIGEST = hashlib.sha256(b"release list").hexdigest()


def load_commands():
    return yaml.safe_load((JENKINS / "commands.yaml").read_text(encoding="utf-8"))


def command(name):
    return next(entry for entry in load_commands()["commands"] if entry["id"] == name)


def number_at(seconds):
    return second_factor.totp(RFC_SEED, seconds // 30)


def payload(**changes):
    """A valid run request of the bot: promote alpha to beta."""
    body = {
        "v": 1,
        "id": "req-0001-abcdefghijkl",
        "command": "promote",
        "params": {"SOURCE": "alpha", "TARGET": "beta"},
        "sender": 1001,
        "message": 2002,
        "time": NOW - 5,
        "mode": "run",
    }
    body.update(changes)
    return {name: entry for name, entry in body.items() if entry is not None}


def prod_payload(**changes):
    body = payload(
        params={"SOURCE": "rc", "TARGET": "prod"},
        confirmed_at=NOW - 20,
        digest=DIGEST,
        code=number_at(NOW),
    )
    body.update(changes)
    return {name: entry for name, entry in body.items() if entry is not None}


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def check(self, body, *, name="promote", job=None, job_params=None, mode=None, now=NOW,
              key=SIGNING_KEY, secret=RFC_SEED, text=SIGNED, listed=None, read_only=False):
        entry = copy.deepcopy(listed or command(name))
        params = body.get("params", {}) if isinstance(body, dict) else {}
        if job_params is None:
            job_params = dict(params)
            for param_name, param in entry["params"].items():
                if "default" in param:
                    job_params.setdefault(param_name, param["default"])
        if job is None:
            job = entry["job"].format(**job_params)
        if text is SIGNED:
            text = request_check.encode_request(body, SIGNING_KEY)
        return request_check.check(
            text,
            key=key,
            command=entry,
            job_name=job,
            job_params=job_params,
            mode=mode or body.get("mode", "run"),
            now=now,
            state_dir=self.folder,
            second_factor_secret=secret,
            read_only=read_only,
        )

    def refused(self, body, **options):
        with self.assertRaises(request_check.RequestRefused) as caught:
            self.check(body, **options)
        return caught.exception.reason


class Signature(Case):
    def test_a_valid_request_passes_and_returns_its_fields(self):
        verified = self.check(payload())
        self.assertEqual(verified["command"], "promote")
        self.assertEqual(verified["params"], {"SOURCE": "alpha", "TARGET": "beta", "SCOPE": "all"})
        self.assertEqual(verified["id"], "req-0001-abcdefghijkl")

    def test_the_signature_is_hmac_sha_256_over_the_encoded_body(self):
        text = request_check.encode_request(payload(), SIGNING_KEY)
        body, _, signature = text.partition(".")
        expected = hmac.new(SIGNING_KEY, body.encode("ascii"), hashlib.sha256).hexdigest()
        self.assertEqual(signature, expected)
        padded = body + "=" * (-len(body) % 4)
        self.assertEqual(json.loads(base64.urlsafe_b64decode(padded)), payload())

    def test_a_wrong_signature_is_refused(self):
        text = request_check.encode_request(payload(), SIGNING_KEY)
        body, _, signature = text.partition(".")
        flipped = ("0" if signature[0] != "0" else "1") + signature[1:]
        self.assertEqual(self.refused(payload(), text=f"{body}.{flipped}"), "request_invalid")

    def test_a_request_signed_with_another_key_is_refused(self):
        text = request_check.encode_request(payload(), bytes(range(1, 33)))
        self.assertEqual(self.refused(payload(), text=text), "request_invalid")

    def test_a_changed_body_is_refused(self):
        text = request_check.encode_request(payload(), SIGNING_KEY)
        other = request_check.encode_request(prod_payload(), SIGNING_KEY)
        swapped = other.partition(".")[0] + "." + text.partition(".")[2]
        self.assertEqual(self.refused(prod_payload(), text=swapped), "request_invalid")

    def test_signatures_are_compared_in_constant_time(self):
        source = (JENKINS / "request_check.py").read_text(encoding="utf-8")
        self.assertIn("hmac.compare_digest(", source)
        self.assertNotRegex(source, r"signature\s*[!=]=")

    def test_an_empty_or_unsigned_request_is_refused(self):
        body = request_check.encode_request(payload(), SIGNING_KEY).partition(".")[0]
        for text in ("", " ", body, body + ".", "manual start", None):
            self.assertEqual(self.refused(payload(), text=text), "request_invalid", repr(text))

    def test_a_short_signing_key_is_refused(self):
        self.assertEqual(self.refused(payload(), key=b"k" * 31), "request_invalid")

    def test_a_body_with_a_wrong_shape_is_refused(self):
        broken = (
            payload(v=2),
            payload(id="short"),
            payload(id="../../etc/passwd-0000000"),
            payload(command=7),
            payload(params=["alpha", "beta"]),
            payload(params={"SOURCE": 1, "TARGET": "beta"}),
            payload(sender="1001"),
            payload(time=True),
            payload(time=float(NOW)),
            payload(mode="apply"),
            payload(extra="field"),
            payload(digest="not a digest"),
            payload(confirmed_at="now"),
            payload(sender=None),
            ["not", "a", "mapping"],
        )
        for body in broken:
            text = request_check.encode_request(body, SIGNING_KEY)
            self.assertEqual(self.refused(payload(), text=text), "request_invalid", repr(body))

    def test_a_body_with_the_same_key_twice_is_refused(self):
        raw = json.dumps(payload())[:-1] + ', "mode": "preview"}'
        body = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
        signature = hmac.new(SIGNING_KEY, body.encode("ascii"), hashlib.sha256).hexdigest()
        self.assertEqual(self.refused(payload(), text=f"{body}.{signature}"), "request_invalid")


class AgeAndSingleUse(Case):
    def test_a_request_older_than_ten_minutes_is_refused(self):
        self.assertEqual(self.refused(payload(time=NOW - 601)), "request_invalid")

    def test_a_request_of_exactly_ten_minutes_passes(self):
        self.check(payload(time=NOW - 600))

    def test_a_request_from_the_future_is_refused(self):
        self.assertEqual(self.refused(payload(time=NOW + 61)), "request_invalid")

    def test_a_request_number_is_accepted_once(self):
        self.check(payload())
        self.assertEqual(self.refused(payload()), "request_invalid")
        self.assertEqual(self.refused(payload(time=NOW - 1)), "request_invalid")

    def test_the_used_numbers_are_kept_in_a_file(self):
        self.check(payload())
        kept = [path for path in self.folder.rglob("*") if path.is_file()]
        self.assertTrue(any("req-0001-abcdefghijkl" in path.read_text() for path in kept), kept)
        for path in kept:
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)

    def test_another_number_passes_after_the_first(self):
        self.check(payload())
        self.check(payload(id="req-0002-abcdefghijkl"))

    def test_two_runs_at_the_same_moment_accept_the_number_once(self):
        text = request_check.encode_request(payload(), SIGNING_KEY)
        outcomes = []
        start = threading.Barrier(8)

        def run():
            start.wait()
            try:
                self.check(payload(), text=text)
                outcomes.append("passed")
            except request_check.RequestRefused as refused:
                outcomes.append(refused.reason)

        threads = [threading.Thread(target=run) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["passed"] + ["request_invalid"] * 7)

    def test_a_refused_request_does_not_use_its_number(self):
        self.refused(payload(), job_params={"SOURCE": "beta", "TARGET": "beta", "SCOPE": "all"})
        self.check(payload())

    def test_old_numbers_leave_the_file_only_after_they_can_no_longer_pass(self):
        self.check(payload())
        later = NOW + 3600
        self.check(payload(id="req-0003-abcdefghijkl", time=later - 1), now=later)
        self.assertEqual(self.refused(payload(), now=later), "request_invalid")


class Parameters(Case):
    def test_job_parameters_that_differ_from_the_request_are_refused(self):
        for job_params in (
            {"SOURCE": "beta", "TARGET": "beta", "SCOPE": "all"},
            {"SOURCE": "alpha", "TARGET": "beta", "SCOPE": "canary"},
            {"SOURCE": "alpha", "TARGET": "beta"},
            {"SOURCE": "alpha", "TARGET": "beta", "SCOPE": "all", "EXTRA": "1"},
        ):
            reason = self.refused(payload(), job_params=job_params, job="corecore-ops/beta/promote")
            self.assertEqual(reason, "request_invalid", job_params)

    def test_a_target_that_is_not_the_folder_of_the_job_is_refused(self):
        reason = self.refused(payload(), job="corecore-ops/rc/promote")
        self.assertEqual(reason, "request_invalid")

    def test_a_request_for_another_command_is_refused(self):
        body = payload(command="rollback", params={"ENV": "beta"}, confirmed_at=NOW - 5)
        reason = self.refused(
            body, name="promote", job="corecore-ops/beta/promote",
            job_params={"SOURCE": "alpha", "TARGET": "beta", "SCOPE": "all"},
        )
        self.assertEqual(reason, "request_invalid")

    def test_a_value_outside_the_list_is_refused(self):
        for params in (
            {"SOURCE": "alpha", "TARGET": "gamma"},
            {"SOURCE": "alpha", "TARGET": "beta", "EXTRA": "x"},
            {"SOURCE": "alpha"},
        ):
            reason = self.refused(payload(params=params), job="corecore-ops/beta/promote",
                                  job_params=dict(params))
            self.assertEqual(reason, "request_invalid", params)

    def test_the_mode_of_the_job_must_be_the_mode_of_the_request(self):
        self.assertEqual(self.refused(payload(mode="preview"), mode="run"), "request_invalid")
        self.assertEqual(self.refused(payload(mode="run"), mode="preview"), "request_invalid")

    def test_a_preview_request_passes_without_confirmation(self):
        body = prod_payload(mode="preview", confirmed_at=None, digest=None, code=None)
        self.assertEqual(self.check(body)["mode"], "preview")


class Confirmation(Case):
    def rollback(self, **changes):
        body = payload(command="rollback", params={"ENV": "beta"}, confirmed_at=NOW - 20)
        body.update(changes)
        return {name: entry for name, entry in body.items() if entry is not None}

    def test_a_rollback_without_confirmation_is_refused(self):
        self.assertEqual(self.refused(self.rollback(confirmed_at=None), name="rollback"),
                         "not_confirmed")

    def test_a_confirmed_rollback_passes(self):
        self.check(self.rollback(), name="rollback")

    def test_a_prod_request_without_confirmation_is_refused(self):
        self.assertEqual(self.refused(prod_payload(confirmed_at=None)), "not_confirmed")

    def test_a_confirmation_older_than_five_minutes_is_refused(self):
        self.assertEqual(self.refused(self.rollback(confirmed_at=NOW - 301), name="rollback"),
                         "not_confirmed")
        self.check(self.rollback(confirmed_at=NOW - 300), name="rollback")

    def test_a_confirmation_from_the_future_is_refused(self):
        self.assertEqual(self.refused(self.rollback(confirmed_at=NOW + 61), name="rollback"),
                         "not_confirmed")

    def test_a_list_that_drops_the_confirmation_cannot_drop_it(self):
        listed = command("rollback")
        listed["confirm"] = "never"
        self.assertEqual(
            self.refused(self.rollback(confirmed_at=None), listed=listed), "not_confirmed"
        )
        listed = command("promote")
        listed["confirm"] = "never"
        self.assertEqual(
            self.refused(prod_payload(confirmed_at=None), listed=listed), "not_confirmed"
        )

    def test_a_beta_promotion_by_fixed_command_needs_no_confirmation(self):
        self.check(payload())


class SecondFactor(Case):
    def test_a_prod_promotion_without_a_number_is_refused(self):
        self.assertEqual(self.refused(prod_payload(code=None)), "not_confirmed")

    def test_a_prod_rollback_without_a_number_is_refused(self):
        body = prod_payload(command="rollback", params={"ENV": "prod"}, code=None)
        self.assertEqual(self.refused(body, name="rollback"), "not_confirmed")

    def test_a_prod_request_with_the_right_number_passes(self):
        self.check(prod_payload())
        body = prod_payload(command="rollback", params={"ENV": "prod"},
                            id="req-0005-abcdefghijkl", code=number_at(NOW + 30))
        self.check(body, name="rollback", now=NOW + 30)

    def test_a_wrong_number_is_refused(self):
        wrong = "000000" if number_at(NOW) != "000000" else "111111"
        self.assertEqual(self.refused(prod_payload(code=wrong)), "not_confirmed")

    def test_a_number_two_slices_old_is_refused_and_the_one_before_passes(self):
        self.assertEqual(self.refused(prod_payload(code=number_at(NOW - 60))), "not_confirmed")
        self.check(prod_payload(id="req-0006-abcdefghijkl", code=number_at(NOW - 30)))

    def test_an_accepted_number_is_refused_in_a_second_request(self):
        self.check(prod_payload())
        self.assertEqual(self.refused(prod_payload(id="req-0007-abcdefghijkl")), "not_confirmed")

    def test_five_wrong_numbers_close_prod_for_fifteen_minutes(self):
        for attempt in range(5):
            body = prod_payload(id=f"req-wrong-{attempt}-abcdefgh", code="000001")
            self.assertEqual(self.refused(body), "not_confirmed")
        closed = prod_payload(id="req-0008-abcdefghijkl", time=NOW + 55, confirmed_at=NOW + 50,
                              code=number_at(NOW + 60))
        self.assertEqual(self.refused(closed, now=NOW + 60), "not_confirmed")
        after = NOW + 15 * 60 + 1
        opened = prod_payload(id="req-0009-abcdefghijkl", time=after - 5, confirmed_at=after - 5,
                              code=number_at(after))
        self.check(opened, now=after)

    def test_beta_and_rc_need_no_number(self):
        self.check(payload(), secret=None)
        rc = payload(id="req-0010-abcdefghijkl", params={"SOURCE": "beta", "TARGET": "rc"})
        self.check(rc, secret=None)

    def test_prod_is_refused_when_the_machine_has_no_seed(self):
        self.assertEqual(self.refused(prod_payload(), secret=None), "not_confirmed")

    def test_a_list_cannot_switch_the_second_factor_off(self):
        listed = command("promote")
        listed["risk"] = "read"
        listed["confirm"] = "never"
        listed["second_factor"] = False
        self.assertEqual(self.refused(prod_payload(code=None), listed=listed), "not_confirmed")

    def test_only_a_read_job_that_says_so_itself_reads_prod_without_a_number(self):
        listed = command("promote")
        listed["risk"] = "read"
        self.check(prod_payload(code=None), listed=listed, read_only=True)
        changing = prod_payload(id="req-0011-abcdefghijkl", code=None)
        self.assertEqual(self.refused(changing, read_only=True), "not_confirmed")

    def test_the_number_is_not_in_the_result_and_not_in_a_refusal(self):
        code = number_at(NOW)
        verified = self.check(prod_payload())
        self.assertNotIn("code", verified)
        self.assertNotIn(code, json.dumps(verified))
        with self.assertRaises(request_check.RequestRefused) as caught:
            self.check(prod_payload(id="req-0012-abcdefghijkl"))
        self.assertNotIn(code, str(caught.exception))
        self.assertNotIn(code, caught.exception.detail)
        for path in self.folder.rglob("*"):
            if path.is_file():
                self.assertNotIn(code, path.read_text(), path)


class Digest(Case):
    def test_the_digest_of_the_release_list_must_match_the_request(self):
        text = request_check.encode_request(prod_payload(), SIGNING_KEY)
        request_check.check_digest(text, SIGNING_KEY, b"release list")
        with self.assertRaises(request_check.RequestRefused) as caught:
            request_check.check_digest(text, SIGNING_KEY, b"another release list")
        self.assertEqual(caught.exception.reason, "preview_changed")

    def test_a_run_request_without_a_digest_is_refused(self):
        text = request_check.encode_request(payload(), SIGNING_KEY)
        with self.assertRaises(request_check.RequestRefused) as caught:
            request_check.check_digest(text, SIGNING_KEY, b"release list")
        self.assertEqual(caught.exception.reason, "preview_changed")

    def test_the_digest_check_also_checks_the_signature(self):
        text = request_check.encode_request(prod_payload(), bytes(range(1, 33)))
        with self.assertRaises(request_check.RequestRefused) as caught:
            request_check.check_digest(text, SIGNING_KEY, b"release list")
        self.assertEqual(caught.exception.reason, "request_invalid")


class CommandLine(Case):
    """The step as a job runs it: every value arrives in an environment variable.

    The command line has no test clock, because a variable that moves the clock would let an old
    number pass. So these tests sign their requests with the real time.
    """

    def setUp(self):
        super().setUp()
        self.key_file = self.folder / "request.key"
        self.key_file.write_bytes(base64.b64encode(SIGNING_KEY))
        self.seed_file = self.folder / "second-factor"
        self.seed_file.write_text(base64.b32encode(RFC_SEED).decode("ascii"), encoding="utf-8")
        self.list_file = self.folder / "commands.json"
        self.list_file.write_text(json.dumps({"commit": "0" * 40, "list": load_commands()}),
                                  encoding="utf-8")
        self.state = self.folder / "state"
        self.state.mkdir()
        self.verified = self.folder / "verified.json"

    def run_step(self, request, **changes):
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "REQUEST": request,
            "MODE": "run",
            "SOURCE": "alpha",
            "TARGET": "beta",
            "SCOPE": "all",
            "JOB_NAME": "corecore-ops/beta/promote",
            "OPS_COMMAND": "promote",
            "OPS_COMMAND_LIST": str(self.list_file),
            "OPS_REQUEST_KEY_FILE": str(self.key_file),
            "OPS_STATE_DIR": str(self.state),
            "OPS_VERIFIED": str(self.verified),
        }
        environment.update(changes)
        return subprocess.run(
            [sys.executable, "-I", str(JENKINS / "request_check.py"), "verify"],
            env=environment, capture_output=True, text=True, timeout=60, check=False,
            cwd=self.folder,
        )

    def test_a_valid_request_passes_and_writes_the_checked_fields(self):
        request = request_check.encode_request(payload(time=int(time.time())), SIGNING_KEY)
        done = self.run_step(request)
        self.assertEqual(done.returncode, 0, done.stderr)
        verified = json.loads(self.verified.read_text(encoding="utf-8"))
        self.assertEqual(verified["params"]["TARGET"], "beta")

    def test_a_manual_start_without_a_request_stops(self):
        for request in ("", "start it please"):
            done = self.run_step(request)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("request_invalid", done.stderr)
            self.assertFalse(self.verified.exists())

    def test_shell_signs_in_the_request_run_nothing(self):
        marker = self.folder / "marker"
        for request in (f"$(touch {marker})", f"`touch {marker}`", f"; touch {marker} #",
                        f"x' ; touch {marker} ; '", f'x" && touch {marker} && "', "$(id)"):
            done = self.run_step(request)
            self.assertNotEqual(done.returncode, 0, request)
            self.assertIn("request_invalid", done.stderr)
            self.assertFalse(marker.exists(), request)
            self.assertNotIn("uid=", done.stdout + done.stderr)

    def test_shell_signs_in_a_job_parameter_run_nothing(self):
        marker = self.folder / "marker"
        request = request_check.encode_request(payload(time=int(time.time())), SIGNING_KEY)
        done = self.run_step(request, SOURCE=f"$(touch {marker})")
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse(marker.exists())

    def test_the_step_reads_no_argument_from_the_command_line(self):
        done = subprocess.run(
            [sys.executable, "-I", str(JENKINS / "request_check.py"), "verify", "REQUEST=x"],
            env={"PATH": os.environ.get("PATH", "")}, capture_output=True, text=True, timeout=60,
            check=False,
        )
        self.assertNotEqual(done.returncode, 0)

    def test_the_output_never_holds_the_number_the_request_or_a_key(self):
        now = int(time.time())
        code = number_at(now)
        fresh = {"time": now, "confirmed_at": now, "code": code}
        for body in (prod_payload(**fresh), prod_payload(id="req-0013-abcdefghijkl", **fresh)):
            request = request_check.encode_request(body, SIGNING_KEY)
            done = self.run_step(
                request, SOURCE="rc", TARGET="prod", JOB_NAME="corecore-ops/prod/promote",
                OPS_SECOND_FACTOR_FILE=str(self.seed_file),
            )
            output = done.stdout + done.stderr
            self.assertNotIn(code, output)
            self.assertNotIn(request, output)
            self.assertNotIn(request.partition(".")[0], output)
            self.assertNotIn(base64.b64encode(SIGNING_KEY).decode("ascii"), output)
            self.assertNotIn(base64.b32encode(RFC_SEED).decode("ascii"), output)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not_confirmed", done.stderr)
        self.assertNotIn(code, self.verified.read_text(encoding="utf-8"))

    def test_an_old_request_is_refused_by_the_real_clock(self):
        done = self.run_step(request_check.encode_request(payload(), SIGNING_KEY),
                             OPS_NOW=str(NOW))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("request_invalid", done.stderr)

    def test_the_digest_step_compares_the_release_list(self):
        release_list = self.folder / "release-list.json"
        release_list.write_bytes(b"release list")
        request = request_check.encode_request(prod_payload(), SIGNING_KEY)
        command_line = [sys.executable, "-I", str(JENKINS / "request_check.py"), "digest"]
        environment = {
            "PATH": os.environ.get("PATH", ""), "REQUEST": request,
            "OPS_REQUEST_KEY_FILE": str(self.key_file), "OPS_RELEASE_LIST": str(release_list),
        }
        done = subprocess.run(command_line, env=environment, capture_output=True, text=True,
                              timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        release_list.write_bytes(b"another release list")
        done = subprocess.run(command_line, env=environment, capture_output=True, text=True,
                              timeout=60, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("preview_changed", done.stderr)


if __name__ == "__main__":
    unittest.main()
