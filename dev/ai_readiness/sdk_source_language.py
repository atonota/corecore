# SPDX-License-Identifier: MIT
"""Reject Turkish message sources in the SDK folder (CC-P418).

SDK messages are written in en-GB and pass through the translation function. Their Turkish text
belongs in `apps/platform_core/platform_core/translations/tr.csv`. The check reads message
literals only: the first argument of a raised exception and of a translation or message call.
Locale data, such as Turkish month names in a lookup table, is not a message and is not checked.
"""

import argparse
import ast
import re
import sys
from pathlib import Path

SDK_DIR = Path("apps/platform_core/platform_core/sdk")
RULE = "sdk-source-language"
MESSAGE = "Turkish message source. Write it in en-GB and add the Turkish text to translations/tr.csv."
TURKISH_LETTERS = re.compile("[çğıöşüÇĞİÖŞÜ]")
MESSAGE_CALLS = frozenset({"_", "_lt", "sdk_message", "throw", "msgprint"})


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _literal_parts(node):
    """Constant text of a string literal or an f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.JoinedStr):
        for part in node.values:
            yield from _literal_parts(part)


def _message_arguments(tree):
    for node in ast.walk(tree):
        calls = []
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            calls.append(node.exc)
        elif isinstance(node, ast.Call) and _call_name(node) in MESSAGE_CALLS:
            calls.append(node)
        for call in calls:
            arguments = list(call.args[:1]) + [word.value for word in call.keywords if word.arg in {"msg", "message"}]
            yield from arguments


def source_files(root):
    folder = root / SDK_DIR
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.rglob("*.py") if not path.name.startswith("test_"))


def file_findings(path, source):
    """Line numbers of Turkish message literals in one Python source."""
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        return [(error.lineno or 1, "Could not parse source.")]
    lines = set()
    for argument in _message_arguments(tree):
        for node in ast.walk(argument):
            if any(TURKISH_LETTERS.search(text) for text in _literal_parts(node)):
                lines.add(node.lineno)
    return [(line, MESSAGE) for line in sorted(lines)]


def sdk_source_language_checks(root, emit):
    """Emit one finding per line. Return "pass" or "fail" for the gate summary."""
    failed = False
    for path in source_files(root):
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            emit(path, 1, RULE, "Could not read source.")
            failed = True
            continue
        for line, message in file_findings(path, source):
            emit(path, line, RULE, message)
            failed = True
    return "fail" if failed else "pass"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    root = parser.parse_args(argv).root.resolve()

    def emit(path, line, rule, message):
        print(f"{path.relative_to(root).as_posix()}:{line} [{rule}] {message}")

    return int(sdk_source_language_checks(root, emit) == "fail")


if __name__ == "__main__":
    sys.exit(main())
