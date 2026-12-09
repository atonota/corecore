import os
from pathlib import Path
import subprocess
import sys
import unittest


CHECK = Path(__file__).resolve().parents[1] / "check_pr_body.py"


class CheckPullRequestBodyTest(unittest.TestCase):
    def run_check(self, body):
        return subprocess.run(
            [sys.executable, "-I", str(CHECK)],
            env={**os.environ, "PR_BODY": body},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_accepts_requirement_line(self):
        for body in ("Özet\nGereksinim: G-178", "Özet\r\nGereksinim: G-178\r\n"):
            with self.subTest(body=body):
                self.assertEqual(self.run_check(body).returncode, 0)

    def test_accepts_exception_with_reason(self):
        self.assertEqual(
            self.run_check("Gereksinim: yok, bağımlılık güncellemesi").returncode, 0
        )

    def test_rejects_missing_or_malformed_line(self):
        for body in ("", "Özet", "Örnek: Gereksinim: G-178", "Gereksinim: G-178 ek"):
            with self.subTest(body=body):
                check_run = self.run_check(body)
                self.assertEqual(check_run.returncode, 1)
                self.assertIn("Gereksinim: G-178", check_run.stderr)
                self.assertIn("Gereksinim: yok, bağımlılık güncellemesi", check_run.stderr)

    def test_rejects_exception_without_reason(self):
        for body in ("Gereksinim: yok", "Gereksinim: yok,   ", "Gereksinim: yok,\nÖzet"):
            with self.subTest(body=body):
                self.assertEqual(self.run_check(body).returncode, 1)
