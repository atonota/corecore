"""Probe for AJA-7353. This file fails on purpose. The pull request is closed without a merge."""

import unittest


class ProbeTest(unittest.TestCase):
    def test_probe_fails_on_purpose(self) -> None:
        self.fail("AJA-7353 probe: the name guard check must block the merge.")
