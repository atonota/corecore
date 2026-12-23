# SPDX-License-Identifier: MIT
"""Decision 44: comments and docstrings in tools/press-ai are written in English.

The test reads every file of the package with the repository comment scanner
(dev/comment_language/check_comments.py). It fails when a file holds a Turkish
comment or docstring. String literals such as screen text and help text do not count.
"""
import importlib.util
import os
import sys
import unittest

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(PACKAGE))
CHECKER = os.path.join(REPO, "dev", "comment_language", "check_comments.py")
SKIP_DIRS = {"__pycache__", ".git"}


def load_checker():
    spec = importlib.util.spec_from_file_location("press_ai_comment_checker", CHECKER)
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up in sys.modules while the class body runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(os.path.isfile(CHECKER), "the repository comment scanner is not next to this package")
class CommentLanguageTests(unittest.TestCase):
    def test_package_has_no_turkish_comments(self):
        checker = load_checker()
        found = []
        for folder, dirs, files in os.walk(PACKAGE):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, REPO).replace(os.sep, "/")
                with open(path, "rb") as handle:
                    raw = handle.read()
                try:
                    source = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if checker.classify(rel, source[:200]) in ("data", "unknown"):
                    continue
                for comment in checker.comments_in(rel, source):
                    if checker.is_turkish_comment(comment.text):
                        found.append(f"{rel}:{comment.line}: {checker.short(comment.text)}")
        self.assertEqual(found, [], f"{len(found)} Turkish comments:\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
