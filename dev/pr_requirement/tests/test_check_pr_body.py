import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest import mock


CHECK = Path(__file__).resolve().parents[1] / "check_pr_body.py"
SPEC = importlib.util.spec_from_file_location("check_pr_body", CHECK)
check_pr_body = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_pr_body)


class CheckPullRequestBodyTest(unittest.TestCase):
    def run_check(self, body):
        error_text = io.StringIO()
        with mock.patch.dict("os.environ", {"PR_BODY": body}):
            with contextlib.redirect_stderr(error_text):
                exit_code = check_pr_body.main()
        return exit_code, error_text.getvalue()

    def test_accepts_requirement_line(self):
        for body in ("Özet\nGereksinim: G-178", "Özet\r\nGereksinim: G-178\r\n"):
            with self.subTest(body=body):
                self.assertEqual(self.run_check(body)[0], 0)

    def test_accepts_exception_with_reason(self):
        self.assertEqual(self.run_check("Gereksinim: yok, bağımlılık güncellemesi")[0], 0)

    def test_rejects_missing_or_malformed_line(self):
        for body in ("", "Özet", "Örnek: Gereksinim: G-178", "Gereksinim: G-178 ek"):
            with self.subTest(body=body):
                exit_code, error_text = self.run_check(body)
                self.assertEqual(exit_code, 1)
                self.assertIn("Gereksinim: G-178", error_text)
                self.assertIn("Gereksinim: yok, bağımlılık güncellemesi", error_text)

    def test_rejects_exception_without_reason(self):
        for body in ("Gereksinim: yok", "Gereksinim: yok,   ", "Gereksinim: yok,\nÖzet"):
            with self.subTest(body=body):
                self.assertEqual(self.run_check(body)[0], 1)
