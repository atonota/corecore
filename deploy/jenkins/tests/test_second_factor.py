# SPDX-License-Identifier: MIT
"""The second factor of a prod request keeps its rules (AJA-7351, plan AJA-6767 section 8).

deploy/jenkins/second_factor.py checks the six digit number of the owner's phone (RFC 6238).
The expected numbers below are the test values of RFC 6238, appendix B. The clock is a plain
number the test passes in, so no test waits and no test reads the real time.

    python3.14 -B -m unittest discover -s deploy/jenkins/tests -v
"""

import base64
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

JENKINS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(JENKINS))

import second_factor  # noqa: E402

# RFC 6238, appendix B: the SHA-1 seed is the ASCII text below. It is a published example.
RFC_SEED = b"1234567890" * 2
# Seconds since 1970 and the eight digit value the RFC lists for SHA-1.
RFC_VALUES = (
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
)
NOW = 1234567890
STEP = 30


def number_at(seconds):
    """The six digit number a phone shows at this second for the RFC seed."""
    return second_factor.totp(RFC_SEED, seconds // STEP)


class RfcValues(unittest.TestCase):
    def test_the_eight_digit_values_of_the_rfc(self):
        for seconds, expected in RFC_VALUES:
            self.assertEqual(second_factor.totp(RFC_SEED, seconds // STEP, digits=8), expected)

    def test_the_six_digit_number_is_the_end_of_the_rfc_value(self):
        for seconds, expected in RFC_VALUES:
            self.assertEqual(second_factor.totp(RFC_SEED, seconds // STEP), expected[-6:])

    def test_the_seed_is_read_as_base32_like_a_phone_app_reads_it(self):
        text = base64.b32encode(RFC_SEED).decode("ascii")
        self.assertEqual(second_factor.decode_secret(text.lower() + "\n"), RFC_SEED)
        self.assertEqual(second_factor.decode_secret(f"{text[:4]} {text[4:]}"), RFC_SEED)

    def test_a_short_or_broken_seed_is_refused(self):
        for text in ("", "MFRGG", "not base32 !!", base64.b32encode(b"short").decode("ascii")):
            with self.assertRaises(second_factor.SecondFactorError):
                second_factor.decode_secret(text)


class Verify(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "second-factor.json"

    def verify(self, code, now=NOW):
        return second_factor.verify(RFC_SEED, code, self.state, now)

    def refused(self, code, now=NOW):
        with self.assertRaises(second_factor.SecondFactorError) as caught:
            self.verify(code, now)
        return caught.exception.kind

    def test_the_number_of_this_slice_is_accepted(self):
        self.assertEqual(self.verify("005924"), NOW // STEP)

    def test_the_number_of_the_slice_before_is_accepted(self):
        self.assertEqual(self.verify(number_at(NOW - STEP)), NOW // STEP - 1)

    def test_a_number_two_slices_old_is_refused(self):
        self.assertEqual(self.refused(number_at(NOW - 2 * STEP)), "wrong")

    def test_a_number_of_the_next_slice_is_refused(self):
        self.assertEqual(self.refused(number_at(NOW + STEP)), "wrong")

    def test_no_number_is_refused(self):
        for code in (None, ""):
            self.assertEqual(self.refused(code), "missing")

    def test_a_wrong_number_is_refused(self):
        wrong = "000000" if number_at(NOW) != "000000" else "111111"
        self.assertEqual(self.refused(wrong), "wrong")

    def test_a_number_that_is_not_six_digits_is_refused(self):
        for code in ("05924", "0005924", "00592a", " 005924", "005924\n", 5924, ["005924"]):
            self.state.unlink(missing_ok=True)
            self.assertEqual(self.refused(code), "wrong", repr(code))

    def test_an_accepted_slice_is_not_accepted_again(self):
        self.verify("005924")
        self.assertEqual(self.refused("005924"), "used")
        self.assertEqual(self.refused("005924", NOW + 20), "used")

    def test_an_older_slice_is_not_accepted_after_a_newer_one(self):
        self.verify(number_at(NOW))
        self.assertEqual(self.refused(number_at(NOW - STEP)), "used")

    def test_the_next_slice_is_accepted_after_the_one_before(self):
        self.verify(number_at(NOW - STEP))
        self.assertEqual(self.verify(number_at(NOW)), NOW // STEP)

    def test_the_accepted_slice_is_kept_in_the_file(self):
        self.verify("005924")
        kept = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(kept["last_step"], NOW // STEP)
        # A second process reads the same file, so it refuses the same slice.
        with self.assertRaises(second_factor.SecondFactorError):
            second_factor.verify(RFC_SEED, "005924", self.state, NOW + 1)

    def test_the_file_never_holds_the_number_or_the_seed(self):
        self.verify("005924")
        self.refused("123456", NOW + 1)
        text = self.state.read_text(encoding="utf-8")
        self.assertNotIn("005924", text)
        self.assertNotIn("123456", text)
        self.assertNotIn(RFC_SEED.decode("ascii"), text)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)

    def test_five_wrong_numbers_in_a_row_close_prod_for_fifteen_minutes(self):
        for attempt in range(4):
            self.assertEqual(self.refused("000001", NOW + attempt), "wrong")
        self.assertEqual(self.refused("000001", NOW + 4), "locked")
        # The right number is refused too while the lock holds.
        self.assertEqual(self.refused(number_at(NOW + 60), NOW + 60), "locked")
        last = NOW + 4 + 15 * 60 - 1
        self.assertEqual(self.refused(number_at(last), last), "locked")
        after = NOW + 4 + 15 * 60
        self.assertEqual(self.verify(number_at(after), after), after // STEP)

    def test_four_wrong_numbers_do_not_close_prod(self):
        for attempt in range(4):
            self.refused("000001", NOW + attempt)
        self.assertEqual(self.verify(number_at(NOW + 5), NOW + 5), (NOW + 5) // STEP)

    def test_a_right_number_starts_the_count_again(self):
        for attempt in range(4):
            self.refused("000001", NOW + attempt)
        self.verify(number_at(NOW + 5), NOW + 5)
        later = NOW + 5 + STEP
        for attempt in range(4):
            self.assertEqual(self.refused("000001", later + attempt), "wrong")
        self.assertEqual(self.refused("000001", later + 4), "locked")

    def test_a_missing_number_is_not_counted_as_a_wrong_number(self):
        for _ in range(10):
            self.refused(None)
        self.assertEqual(self.verify("005924"), NOW // STEP)

    def test_a_broken_file_closes_prod(self):
        self.state.write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.refused("005924"), "state")
        self.state.write_text(json.dumps({"last_step": "x"}), encoding="utf-8")
        self.assertEqual(self.refused("005924"), "state")

    def test_no_message_and_no_output_holds_the_number(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.verify("005924")
            for code in ("123456", "005924"):
                try:
                    self.verify(code, NOW + 1)
                except second_factor.SecondFactorError as error:
                    self.assertNotIn(code, str(error))
                    self.assertNotIn(code, repr(error))
        self.assertEqual(out.getvalue() + err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
