# SPDX-License-Identifier: MIT
"""G-54 audit of a live Release Group document.

dev/release_pins.py compares the document that the server returns for a Release Group with
deploy/environments/release-group-v16.json. These tests drive that audit. The expected values
come from the G-54 text of issue #331, not from the file.

Left to the live server, with no test here: reading the document from a running server.
"""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

DEV = Path(__file__).resolve().parents[2] / "dev"
_spec = importlib.util.spec_from_file_location("release_pins", DEV / "release_pins.py")
release_pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_pins)

# G-54: "Bench Dependency Version 'Version 16' ...". The server names each row with _VERSION.
DEPENDENCY_ROWS = {
    "PYTHON_VERSION": "3.14",
    "NODE_VERSION": "24.12.0",
    "WKHTMLTOPDF_VERSION": "0.12.6",
    "BENCH_VERSION": "5.31.0",
    "PIP_VERSION": "25.3",
    "NVM_VERSION": "0.39.1",
}
# G-54: "environment_variables TZ=Europe/Istanbul, LANG=tr_TR.UTF-8".
VARIABLE_ROWS = {"TZ": "Europe/Istanbul", "LANG": "tr_TR.UTF-8"}
# The server may send other keys next to the document.
SERVER_ANSWER_KEYS = ({}, {"_server_messages": "[]"})


def dependency_rows(**changes):
    return [{"dependency": name, "version": version}
            for name, version in {**DEPENDENCY_ROWS, **changes}.items()]


def variable_rows(**changes):
    return [{"key": name, "value": text} for name, text in {**VARIABLE_ROWS, **changes}.items()]


def live_document(**changes):
    document = {
        "name": "bench-0001",
        "version": "Version 16",
        "dependencies": dependency_rows(),
        "environment_variables": variable_rows(),
        "use_app_cache": 1,
        "use_delta_builds": 1,
    }
    document.update(changes)
    return document


def audit_text(text):
    """Run the audit's main() on a file with this text and return its exit code and stderr."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "release-group.json"
        path.write_text(text, encoding="utf-8")
        stderr = io.StringIO()
        argv = ["release_pins.py", "--release-group", str(path)]
        with mock.patch("sys.argv", argv), contextlib.redirect_stderr(stderr):
            returncode = release_pins.main()
        return SimpleNamespace(returncode=returncode, lines=stderr.getvalue().splitlines())


def audit(document):
    return audit_text(json.dumps(document))


class MatchingDocumentTest(unittest.TestCase):
    def test_document_with_the_pinned_settings_passes(self):
        audited = audit(live_document())
        self.assertEqual((audited.returncode, audited.lines), (0, []))

    def test_document_inside_the_server_answer_passes(self):
        for other_keys in SERVER_ANSWER_KEYS:
            with self.subTest(other_keys=other_keys):
                audited = audit({"data": live_document(), **other_keys})
                self.assertEqual((audited.returncode, audited.lines), (0, []))

    def test_wrong_setting_inside_the_server_answer_fails(self):
        for other_keys in SERVER_ANSWER_KEYS:
            with self.subTest(other_keys=other_keys):
                audited = audit({"data": live_document(version="Version 15"), **other_keys})
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(
                    audited.lines, ['version: expected Version 16, found "Version 15"'])

    def test_rows_that_the_pins_do_not_name_are_not_compared(self):
        document = live_document(
            dependencies=dependency_rows(GO_VERSION="1.22"),
            environment_variables=variable_rows(EDITOR="vi"),
        )
        audited = audit(document)
        self.assertEqual((audited.returncode, audited.lines), (0, []))

    def test_repeated_rows_that_the_pins_do_not_name_pass(self):
        go_rows = [{"dependency": "GO_VERSION", "version": version} for version in ("1.22", "1.23")]
        editor_rows = [{"key": "EDITOR", "value": editor} for editor in ("vi", "nano")]
        document = live_document(
            dependencies=dependency_rows() + go_rows,
            environment_variables=variable_rows() + editor_rows,
        )
        audited = audit(document)
        self.assertEqual((audited.returncode, audited.lines), (0, []))


class FrappeVersionTest(unittest.TestCase):
    def test_other_version_fails(self):
        audited = audit(live_document(version="Nightly"))
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines, ['version: expected Version 16, found "Nightly"'])

    def test_missing_version_fails(self):
        document = live_document()
        del document["version"]
        audited = audit(document)
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines, ["version: expected Version 16, found null"])


class DependencyTest(unittest.TestCase):
    def test_each_exact_pin(self):
        pins = {name: pinned for name, pinned in DEPENDENCY_ROWS.items() if name != "NVM_VERSION"}
        for name, pinned in pins.items():
            with self.subTest(name=name):
                audited = audit(live_document(dependencies=dependency_rows(**{name: "0.0.1"})))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(
                    audited.lines, [f'dependencies: {name} expected {pinned}, found "0.0.1"'])

    def test_longer_version_text_does_not_match_an_exact_pin(self):
        audited = audit(live_document(dependencies=dependency_rows(PYTHON_VERSION="3.14.1")))
        self.assertEqual(
            audited.lines, ['dependencies: PYTHON_VERSION expected 3.14, found "3.14.1"'])

    def test_version_must_be_text(self):
        audited = audit(live_document(dependencies=dependency_rows(PYTHON_VERSION=3.14)))
        self.assertEqual(audited.lines, ["dependencies: PYTHON_VERSION expected 3.14, found 3.14"])

    def test_nvm_version_must_be_text(self):
        audited = audit(live_document(dependencies=dependency_rows(NVM_VERSION=0.39)))
        self.assertEqual(audited.lines, ["dependencies: NVM_VERSION expected 0.39.x, found 0.39"])

    def test_nvm_pin_accepts_any_number_in_the_last_place(self):
        for version in ("0.39.0", "0.39.1", "0.39.12"):
            with self.subTest(version=version):
                audited = audit(live_document(dependencies=dependency_rows(NVM_VERSION=version)))
                self.assertEqual((audited.returncode, audited.lines), (0, []))

    def test_nvm_pin_refuses_other_versions(self):
        # The last version ends with a fullwidth digit.
        versions = ("0.40.0", "0.39", "0.39.x", "0.39.1.2", "0.39.1-rc", "10.39.1", "0x39.1",
                    "0.39.\uff11")
        for version in versions:
            with self.subTest(version=version):
                audited = audit(live_document(dependencies=dependency_rows(NVM_VERSION=version)))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(
                    audited.lines,
                    [f"dependencies: NVM_VERSION expected 0.39.x, found {json.dumps(version)}"])

    def test_missing_row_fails(self):
        for name in DEPENDENCY_ROWS:
            with self.subTest(name=name):
                rows = [row for row in dependency_rows() if row["dependency"] != name]
                audited = audit(live_document(dependencies=rows))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(audited.lines, [f"dependencies: {name} missing"])

    def test_row_named_without_the_server_ending_does_not_count(self):
        rows = [row for row in dependency_rows() if row["dependency"] != "PIP_VERSION"]
        rows.append({"dependency": "PIP", "version": "25.3"})
        audited = audit(live_document(dependencies=rows))
        self.assertEqual(audited.lines, ["dependencies: PIP_VERSION missing"])

    def test_row_listed_twice_fails_in_both_orders(self):
        pinned_row = {"dependency": "NODE_VERSION", "version": "24.12.0"}
        other_row = {"dependency": "NODE_VERSION", "version": "18.16.0"}
        rest = [row for row in dependency_rows() if row["dependency"] != "NODE_VERSION"]
        for pair in ([pinned_row, other_row], [other_row, pinned_row], [pinned_row, pinned_row]):
            with self.subTest(pair=pair):
                audited = audit(live_document(dependencies=rest + pair))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(
                    audited.lines, ["dependencies: NODE_VERSION is listed more than once"])

    def test_rows_must_be_a_list(self):
        document = live_document(dependencies=DEPENDENCY_ROWS)
        audited = audit(document)
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines[0], "dependencies: expected a list of rows")
        self.assertEqual(len(audited.lines), 1 + len(DEPENDENCY_ROWS))

    def test_row_without_a_name_fails(self):
        for row in ({"version": "3.14"}, {"dependency": 7, "version": "3.14"}, "PYTHON_VERSION"):
            with self.subTest(row=row):
                audited = audit(live_document(dependencies=[*dependency_rows(), row]))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(audited.lines, ["dependencies: a row has no dependency"])


class EnvironmentVariableTest(unittest.TestCase):
    def test_each_variable(self):
        for name, pinned in VARIABLE_ROWS.items():
            with self.subTest(name=name):
                rows = variable_rows(**{name: "UTC"})
                audited = audit(live_document(environment_variables=rows))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(
                    audited.lines, [f'environment_variables: {name} expected {pinned}, found "UTC"'])

    def test_missing_variable_fails(self):
        rows = [row for row in variable_rows() if row["key"] != "LANG"]
        audited = audit(live_document(environment_variables=rows))
        self.assertEqual(audited.lines, ["environment_variables: LANG missing"])

    def test_variable_listed_twice_fails_in_both_orders(self):
        pinned_row = {"key": "TZ", "value": "Europe/Istanbul"}
        other_row = {"key": "TZ", "value": "UTC"}
        rest = [row for row in variable_rows() if row["key"] != "TZ"]
        for pair in ([pinned_row, other_row], [other_row, pinned_row]):
            with self.subTest(pair=pair):
                audited = audit(live_document(environment_variables=rest + pair))
                self.assertEqual(audited.returncode, 1)
                self.assertEqual(audited.lines, ["environment_variables: TZ is listed more than once"])

    def test_missing_rows_fail(self):
        document = live_document()
        del document["environment_variables"]
        audited = audit(document)
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines[0], "environment_variables: expected a list of rows")


class FlagTest(unittest.TestCase):
    def test_each_flag_must_be_the_number_one(self):
        for flag in ("use_app_cache", "use_delta_builds"):
            for found, shown in ((0, "0"), ("1", '"1"'), (True, "true"), (None, "null")):
                with self.subTest(flag=flag, found=found):
                    audited = audit(live_document(**{flag: found}))
                    self.assertEqual(audited.returncode, 1)
                    self.assertEqual(audited.lines, [f"{flag}: expected 1, found {shown}"])

    def test_missing_flag_fails(self):
        document = live_document()
        del document["use_delta_builds"]
        audited = audit(document)
        self.assertEqual(audited.lines, ["use_delta_builds: expected 1, found null"])


class InputFileTest(unittest.TestCase):
    def test_text_that_is_not_json_fails(self):
        audited = audit_text("not json")
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines, ["release_group: cannot read a JSON object"])

    def test_json_that_is_not_an_object_fails(self):
        audited = audit_text("[]")
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines, ["release_group: expected a JSON object"])

    def test_missing_file_fails(self):
        stderr = io.StringIO()
        argv = ["release_pins.py", "--release-group", str(DEV / "no-such-file.json")]
        with mock.patch("sys.argv", argv), contextlib.redirect_stderr(stderr):
            returncode = release_pins.main()
        self.assertEqual(returncode, 1)
        self.assertEqual(stderr.getvalue().splitlines(), ["release_group: cannot read a JSON object"])

    def test_every_problem_is_reported_in_one_run(self):
        document = live_document(
            version="Nightly",
            dependencies=dependency_rows(NODE_VERSION="18.16.0"),
            environment_variables=variable_rows(TZ="UTC"),
            use_app_cache=0,
        )
        audited = audit(document)
        self.assertEqual(audited.returncode, 1)
        self.assertEqual(audited.lines, [
            'version: expected Version 16, found "Nightly"',
            'dependencies: NODE_VERSION expected 24.12.0, found "18.16.0"',
            'environment_variables: TZ expected Europe/Istanbul, found "UTC"',
            "use_app_cache: expected 1, found 0",
        ])


if __name__ == "__main__":
    unittest.main()
