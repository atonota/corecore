# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-41 (deploy/live/turkey_defaults.py).

These tests need no container. A test that runs the trial against the open live-like environment
is the work of a later change.
"""

import ast
import contextlib
import copy
import io
import json
import keyword
import os
import runpy
import shlex
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "parity"))

import secret_files  # noqa: E402
import turkey_defaults  # noqa: E402

SITE = "demo.test"
SETUP = DEPLOY.parent / "apps/platform_core/platform_core/config/turkey_setup.py"
# Every call that the probe makes on the framework. None of them changes a site.
PROBE_CALLS = {
    "frappe.init", "frappe.connect", "frappe.destroy", "frappe.get_installed_apps", "frappe.conf.get",
    "frappe.db.get_single_value", "frappe.db.get_default", "frappe.db.get_value",
}


def right_site(brand="Acme"):
    """What the probe reports about a site that holds every default, each name in its place."""
    in_order = {name: turkey_defaults.EXPECTED[name] for name in sorted(turkey_defaults.EXPECTED)}
    return {
        "settings": dict(in_order),
        "defaults": dict(in_order),
        "language": "en-GB",
        "brand": brand,
        "app_name": brand,
        "erpnext": True,
        "company": {"country": "Türkiye", "default_currency": "TRY", "currency_enabled": True},
    }


def report_of(entry):
    return {"project": "made-up", "sites": {SITE: entry}}


def names_twice():
    """Reports of a right site in which one name is there twice: {kind: answer of the probe}.

    A dict cannot hold a name twice, so the answers are written as text. The value that is
    read last is the right one: a reader that keeps the last value would see a right site.
    """
    entry = json.dumps(right_site())
    wrong = right_site()
    wrong["settings"]["currency"] = "USD"
    sites = json.dumps({SITE: right_site()})
    return {
        "a setting twice": '{"sites": {%s: %s}}\n' % (json.dumps(SITE), entry.replace(
            '"currency": "TRY"', '"currency": "USD", "currency": "TRY"', 1)),
        "a site twice": '{"sites": {%s: %s, %s: %s}}\n' % (
            json.dumps(SITE), json.dumps(wrong), json.dumps(SITE), entry),
        "the sites twice": '{"sites": %s, "sites": %s}\n' % (json.dumps({SITE: wrong}), sites),
        "a company default twice": '{"sites": {%s: %s}}\n' % (json.dumps(SITE), entry.replace(
            '"currency_enabled": true', '"currency_enabled": false, "currency_enabled": true', 1)),
    }


def not_from_the_probe():
    """Reports with a site name or an error kind that the probe cannot write: {kind: answer}.

    The probe takes the site names from the folder of the sites: a name there has 1 to 255 bytes,
    and a byte that is no UTF-8 comes as a sign from U+DC80 to U+DCFF. Two such signs that stand
    for the bytes of a letter are no name: the folder gives the letter. The probe names an error
    by its class. One answer holds two reports on one line: the wrong one must not be dropped.
    After the report the probe prints one line end and nothing else. Docker hands on bytes: a
    carriage return is no line end there. The probe writes the report with json.dumps: in ASCII,
    with one blank after each comma and each colon, and with no escape for a sign that prints.
    """

    def with_other_bytes(written, old, new):
        if old not in written:
            raise AssertionError(f"the report does not hold {old!r}")
        return written.replace(old, new, 1)

    answers = {}
    for name in ("", ".", "..", "other/" + SITE, SITE + "\x00", "a" * 256, "\u00fc" * 128, "\ud800",
                 "\udc7f", "\udd00", "\udcc3\udcbc", "a\udcc5\udc9f"):
        answers[f"a site named {name[:20]!r}"] = json.dumps({"sites": {name: right_site()}}) + "\n"
    after_a_right_site = {SITE: right_site(), "..": right_site()}
    answers["a right site and then a site named '..'"] = json.dumps({"sites": after_a_right_site}) + "\n"
    # The probe writes a kind in ASCII: a letter outside ASCII can be a name in one Python and not in another.
    for held in ("the server db.internal refused", " ", "OSError\nPASS", "OSError ", "db.internal:3306",
                 "OSError.", "Hata\u00fc", "class"):
        answers[f"unreadable as {held!r}"] = json.dumps({"sites": {SITE: {"unreadable": held}}}) + "\n"
    wrong = right_site()
    wrong["settings"]["currency"] = "USD"
    right = json.dumps({"sites": {SITE: right_site()}})
    answers["two reports on one line"] = json.dumps({"sites": {SITE: wrong}}) + "\x0b" + right + "\n"
    answers["a blank line after the report"] = right + "\n \n"
    answers["a sign that does not print after the report"] = right + "\n\x0b\n"
    wrong_bytes, right_bytes = json.dumps({"sites": {SITE: wrong}}).encode("ascii"), right.encode("ascii")
    answers["two reports with a carriage return between them"] = wrong_bytes + b"\r" + right_bytes + b"\n"
    answers["a byte that is no ASCII in the language"] = (
        with_other_bytes(right_bytes, b'"en-GB"', b'"en-GB\xff"') + b"\n")
    in_letters = json.dumps({"sites": {SITE: right_site()}}, ensure_ascii=False).encode("utf-8")
    if in_letters == right_bytes:
        raise AssertionError("the report holds no letter outside ASCII")
    answers["a report that is not written in ASCII"] = in_letters + b"\n"
    # A JSON reader takes more than the probe writes. The trial takes only what the probe writes.
    answers["a carriage return before the line end"] = right_bytes + b"\r\n"
    answers["a blank before the report"] = b" " + right_bytes + b"\n"
    answers["a tab after the report"] = right_bytes + b"\t\n"
    answers["a carriage return inside the report"] = (
        with_other_bytes(right_bytes, b'{"sites": ', b'{"sites":\r') + b"\n")
    without_blanks = json.dumps({"sites": {SITE: right_site()}}, separators=(",", ":")).encode("ascii")
    answers["a report without the blanks of the probe"] = without_blanks + b"\n"
    answers["an escape for a sign that prints"] = (
        with_other_bytes(right_bytes, b'"TRY"', b'"\\u0054RY"') + b"\n")
    answers["an escape in capital letters"] = with_other_bytes(right_bytes, b"\\u00fc", b"\\u00FC") + b"\n"
    answers["the byte 0x7f in the brand"] = with_other_bytes(right_bytes, b'"Acme"', b'"Acme\x7f"') + b"\n"
    # The probe writes the sites by name and each name of a site in its place.
    not_read = {"unreadable": "OSError"}
    in_another_order = {"the sites": {"b.test": not_read, "a.test": not_read},
                        "the names of a site": {SITE: dict(reversed(right_site().items()))}}
    for part in ("settings", "defaults", "company"):
        turned = right_site()
        turned[part] = dict(reversed(turned[part].items()))
        in_another_order[f"the names of the {part}"] = {SITE: turned}
    for kind, sites in in_another_order.items():
        answers[f"{kind} in another order"] = json.dumps({"sites": sites}).encode("ascii") + b"\n"
    return answers


def not_as_the_probe_ends():
    """All that docker printed, with a right report that the probe did not end: {kind: output}.

    The probe prints a line end, the report and one line end. A wrapper of docker can drop a line
    end or print one more. The report is right, so a trial that reads it would print PASS.
    """
    written = json.dumps({"sites": {SITE: right_site()}}).encode("ascii")
    return {
        "no line end after the report": b"a line of the bench\n" + written,
        "two line ends after the report": b"a line of the bench\n" + written + b"\n\n",
        "three line ends after the report": b"a line of the bench\n" + written + b"\n\n\n",
        "a line without a line end after the report": b"a line of the bench\n" + written + b"\nmore",
        "no line end before the report": written + b"\n",
        "the report and nothing else": written,
        "the report and two line ends": written + b"\n\n",
        "nothing": b"",
        "one line end and nothing else": b"\n",
    }


class NameThatLies(str):
    """A text that says of itself that it is a name in ASCII, whatever it holds."""

    def isascii(self):
        return True

    def isidentifier(self):
        return True


class NameThatDenies(str):
    """A text that says of itself that it is no name, and that shows other letters than it holds."""

    def isascii(self):
        return False

    def isidentifier(self):
        return False

    def __str__(self):
        return "no name"


class NamedByItself(type):
    """A class of classes that answers for the name of its classes with what a test puts here."""

    told = None

    @property
    def __name__(cls):
        if isinstance(NamedByItself.told, Exception):
            raise NamedByItself.told
        return NamedByItself.told


# Names that a program can give to a class and that are no kind of an error for the probe.
NO_PYTHON_NAMES = ("Site.ReadError", "read-error", "Model[int]", "Hata\u00fc", "", "1Error",
                   "Read Error\nPASS", NameThatLies("a b"), NameThatLies(""), NameThatLies("a\nPASS"),
                   "class", "None")
NAMES_TWICE = names_twice()
NOT_AS_THE_PROBE_ENDS = not_as_the_probe_ends()
NOT_FROM_THE_PROBE = not_from_the_probe()


class FakeDocker:
    """Answers the docker calls of the trial with a made-up probe report.

    A line of running is "<id> <service>" for a container of the service, "<id> <service> True"
    for a container that "compose run" started, and "<id>" for a container without a service.
    Every container belongs to the project made-up.
    """

    def __init__(self, command=("docker",), sites=None, running="aaa tenant-web\nbbb tenant-frontend\n",
                 answer=None, output=None):
        self.command = list(command)
        self.running = running
        # What the probe prints after a line of the bench, when a test gives another text than the
        # report of <sites>. <output> is all that docker prints: no line of the bench is put before it.
        self.answer = answer
        self.output = output
        self.sites = {SITE: right_site()} if sites is None else sites
        self.calls = []

    def listed(self, arguments):
        """What docker ps prints for these arguments: it follows the label filters."""
        asked = [word[len("label="):].split("=", 1) for word in arguments if word.startswith("label=")]
        printed = []
        for line in filter(None, self.running.split("\n")):
            identifier, *more = line.split()
            labels = {"com.docker.compose.project": "made-up"}
            if more:
                labels["com.docker.compose.service"] = more[0]
                labels["com.docker.compose.oneoff"] = more[1] if more[1:] else "False"
            if all(labels.get(name) == held for name, held in asked):
                printed.append(identifier)
        return "".join(identifier + "\n" for identifier in printed)

    def run(self, *arguments, text_input=None):
        # Only the list of the containers is read as text: reading the probe as text changes it.
        if arguments[0] != "ps":
            raise AssertionError("the probe was not read as bytes")
        self.calls.append((arguments, text_input))
        return types.SimpleNamespace(stdout=self.listed(arguments))

    def run_bytes(self, *arguments, bytes_input):
        self.calls.append((arguments, bytes_input.decode("ascii")))
        # The probe writes the sites by name.
        if self.output is not None:
            return self.output
        answer = json.dumps({"sites": dict(sorted(self.sites.items()))}) + "\n"
        if self.answer is not None:
            answer = self.answer
        return b"a line of the bench\n" + (answer if isinstance(answer, bytes) else answer.encode("ascii"))


class FakeBench:
    """Stands in for the frappe module. One site fails at the step that the test names.

    A bare bench has no ERPNext and no brand name, and its site holds no language and no
    app_name. <noise> is printed when a site opens, without a line end, as the framework can do.
    With <error> the site fails with an error of that class. With <error_name> the error is of a
    class that a program built under that name.
    """

    def __init__(self, failing_site="", failing_step="", brand="Acme", bare=False, noise="", error_name=None,
                 error=None):
        self.failing_site, self.failing_step = failing_site, failing_step
        self.error_name, self.error = error_name, error
        self.bare, self.noise = bare, noise
        self.site = ""
        self.closed = []
        self.db = self
        self.conf = {} if bare else {"identity_brand_name": brand}

    def fail_at(self, step):
        # "read+close" names two steps.
        if self.site == self.failing_site and step in self.failing_step.split("+"):
            kind, text = ConnectionError, "db.internal.example refused the connection"
            if step == "close":
                kind, text = RuntimeError, "db.internal.example did not close"
            if self.error is not None:
                kind = self.error
            if self.error_name is not None:
                kind = type(self.error_name, (kind,), {})
            raise kind(text)

    def init(self, site, force=False):
        # Like the framework: a site that is still open stays open, unless the caller forces it.
        if self.site and not force:
            return
        self.site = site
        sys.stdout.write(self.noise)
        self.fail_at("open")

    def connect(self):
        self.fail_at("connect")

    def destroy(self):
        self.closed.append(self.site)
        self.fail_at("close")
        self.site = ""

    def get_single_value(self, doctype, name, cache=True):
        self.fail_at("read")
        if cache:
            raise AssertionError("the reading must not come from the cache")
        if doctype == "Global Defaults":
            if self.bare:
                raise AssertionError("a site without ERPNext has no company defaults")
            return {"country": "Türkiye", "default_currency": "TRY"}[name]
        if name in ("language", "app_name"):
            return None if self.bare else {"language": "en-GB", "app_name": "Acme"}[name]
        return turkey_defaults.EXPECTED[name]

    def get_default(self, name):
        return turkey_defaults.EXPECTED[name]

    def get_value(self, doctype, name, field):
        if self.bare:
            raise AssertionError("a site without ERPNext has no currency list to read")
        return 1 if (doctype, name, field) == ("Currency", "TRY", "enabled") else 0

    def get_installed_apps(self):
        return ["frappe"] if self.bare else ["frappe", "erpnext"]


class ExpectedTableTest(unittest.TestCase):
    def written_by_the_app(self):
        tree = ast.parse(SETUP.read_text(encoding="utf-8"))
        tables = [node for node in tree.body if isinstance(node, ast.Assign)
                  and [getattr(target, "id", "") for target in node.targets] == ["SYSTEM_SETTINGS"]]
        self.assertEqual(len(tables), 1)
        return ast.literal_eval(tables[0].value)

    def test_trial_expects_what_the_app_writes(self):
        self.assertEqual(turkey_defaults.EXPECTED, self.written_by_the_app())

    def test_probe_reads_the_brand_name_with_the_words_of_the_setup_of_the_app(self):
        setup = ast.parse(SETUP.read_text(encoding="utf-8"))
        in_the_setup = [ast.unparse(node.value) for node in ast.walk(setup) if isinstance(node, ast.Assign)
                        and [getattr(target, "id", "") for target in node.targets] == ["brand"]]
        probe = ast.parse(turkey_defaults.SETTINGS_PROBE)
        in_the_probe = [ast.unparse(held) for node in ast.walk(probe) if isinstance(node, ast.Dict)
                        for name, held in zip(node.keys, node.values)
                        if isinstance(name, ast.Constant) and name.value == "brand"]
        self.assertEqual(in_the_setup, ["(frappe.conf.get('identity_brand_name') or '').strip()"])
        self.assertEqual(in_the_probe, in_the_setup)

    def test_trial_expects_ten_fields_and_no_language(self):
        self.assertEqual(len(turkey_defaults.EXPECTED), 10)
        self.assertNotIn("language", turkey_defaults.EXPECTED)

    def test_company_defaults_come_from_the_same_table(self):
        self.assertEqual((turkey_defaults.COUNTRY, turkey_defaults.CURRENCY), ("Türkiye", "TRY"))


class FindingsTest(unittest.TestCase):
    def kinds(self, entry):
        return [finding["kind"] for finding in turkey_defaults.findings_of(report_of(entry))]

    def test_site_with_every_default_has_no_finding(self):
        self.assertEqual(turkey_defaults.findings_of(report_of(right_site())), [])

    def test_each_wrong_setting_is_one_finding_that_names_the_field(self):
        for name in turkey_defaults.EXPECTED:
            with self.subTest(name=name):
                entry = right_site()
                entry["settings"][name] = "other"
                found = turkey_defaults.findings_of(report_of(entry))
                self.assertEqual([finding["kind"] for finding in found], ["wrong setting"])
                self.assertIn(f"System Settings {name} is 'other'", found[0]["what"])
                self.assertEqual(found[0]["site"], SITE)

    def test_each_wrong_default_is_one_finding_that_names_the_default(self):
        for name in turkey_defaults.EXPECTED:
            with self.subTest(name=name):
                entry = right_site()
                entry["defaults"][name] = ""
                found = turkey_defaults.findings_of(report_of(entry))
                self.assertEqual([finding["kind"] for finding in found], ["wrong default"])
                self.assertIn(f"the site default {name} is ''", found[0]["what"])

    def test_setting_that_holds_no_text_is_a_finding(self):
        entry = right_site()
        entry["settings"]["time_zone"] = ""
        self.assertEqual(self.kinds(entry), ["wrong setting"])

    def test_wizard_precision_is_a_finding(self):
        # The setup wizard writes three decimal places for this country.
        entry = right_site()
        entry["settings"]["float_precision"] = "3"
        self.assertEqual(self.kinds(entry), ["wrong setting"])

    def test_wrong_company_country_is_a_finding(self):
        entry = right_site()
        entry["company"]["country"] = "Turkey"
        self.assertEqual(self.kinds(entry), ["wrong company default"])

    def test_wrong_company_currency_is_a_finding(self):
        entry = right_site()
        entry["company"]["default_currency"] = "USD"
        self.assertEqual(self.kinds(entry), ["wrong company default"])

    def test_disabled_currency_is_a_finding(self):
        entry = right_site()
        entry["company"]["currency_enabled"] = False
        self.assertEqual(self.kinds(entry), ["currency off"])

    def test_site_without_erpnext_needs_no_company_defaults(self):
        entry = right_site()
        del entry["company"]
        entry["erpnext"] = False
        self.assertEqual(self.kinds(entry), [])

    def test_other_app_name_than_the_brand_is_a_finding(self):
        entry = right_site()
        entry["app_name"] = "Frappe"
        self.assertEqual(self.kinds(entry), ["wrong brand name"])

    def test_site_without_a_brand_keeps_its_app_name(self):
        entry = right_site(brand="")
        entry["app_name"] = "Frappe"
        self.assertEqual(self.kinds(entry), [])

    def test_language_of_the_site_is_never_a_finding(self):
        for language in ("en-GB", "tr", ""):
            with self.subTest(language=language):
                entry = right_site()
                entry["language"] = language
                self.assertEqual(self.kinds(entry), [])

    def test_site_that_could_not_be_read_is_one_finding_and_the_other_site_is_judged(self):
        wrong = right_site()
        wrong["settings"]["currency"] = "USD"
        report = {"sites": {"a.test": {"unreadable": "OperationalError"}, "b.test": wrong}}
        found = [(finding["kind"], finding["site"], finding["what"])
                 for finding in turkey_defaults.findings_of(report)]
        self.assertEqual(found, [
            ("not read", "a.test", "the site could not be read (OperationalError)"),
            ("wrong setting", "b.test", "System Settings currency is 'USD', not 'TRY'"),
        ])

    def test_every_site_is_judged(self):
        second = right_site()
        second["defaults"]["currency"] = "USD"
        found = turkey_defaults.findings_of({"sites": {"a.test": right_site(), "b.test": second}})
        self.assertEqual([(finding["site"], finding["kind"]) for finding in found],
                         [("b.test", "wrong default")])


class ReadSitesTest(unittest.TestCase):
    SITES = ["a.test", "b.test", "c.test"]
    TASK = {"names": sorted(turkey_defaults.EXPECTED), "currency": "TRY"}

    def reading(self, bench):
        return turkey_defaults.read_sites(bench, self.TASK, dict.fromkeys(self.SITES, ""))

    @staticmethod
    def looking(answers):
        """Stands in for os.lstat: an error class in <answers> is raised for its settings file."""

        def look(path):
            answer = answers[path.partition("/")[0]]
            if answer is not None:
                raise answer("made-up")
            if not path.endswith("/site_config.json"):
                raise AssertionError(path)

        return look

    def test_folder_with_a_settings_file_is_a_site_and_other_names_are_not(self):
        answers = {"b.test": None, "assets": FileNotFoundError, "apps.txt": NotADirectoryError,
                   "a.test": None}
        found = turkey_defaults.find_sites(answers, self.looking(answers))
        self.assertEqual(found, {"a.test": "", "b.test": ""})
        self.assertEqual(list(found), ["a.test", "b.test"])

    def test_folder_whose_settings_file_cannot_be_looked_at_stays_and_is_never_opened(self):
        answers = {"a.test": None, "locked.test": PermissionError, "c.test": None}
        found = turkey_defaults.find_sites(answers, self.looking(answers))
        self.assertEqual(found, {"a.test": "", "c.test": "", "locked.test": "PermissionError"})
        bench = FakeBench()
        report = turkey_defaults.read_sites(bench, self.TASK, found)
        self.assertEqual(report["sites"]["locked.test"], {"unreadable": "PermissionError"})
        self.assertEqual(report["sites"]["c.test"], right_site())
        self.assertEqual(bench.closed, ["a.test", "c.test"])
        kinds = [(finding["kind"], finding["site"]) for finding in turkey_defaults.findings_of(report)]
        self.assertEqual(kinds, [("not read", "locked.test")])

    def test_reading_of_right_sites_has_no_finding(self):
        bench = FakeBench()
        report = self.reading(bench)
        self.assertEqual(report["sites"], {site: right_site() for site in self.SITES})
        self.assertEqual(turkey_defaults.findings_of(report), [])
        self.assertEqual(bench.closed, self.SITES)

    def test_site_without_erpnext_and_without_a_brand_is_read_without_company_defaults(self):
        report = self.reading(FakeBench(bare=True))
        bare_site = {
            "settings": dict(turkey_defaults.EXPECTED), "defaults": dict(turkey_defaults.EXPECTED),
            "language": "", "brand": "", "app_name": "", "erpnext": False,
        }
        self.assertEqual(report["sites"], {site: bare_site for site in self.SITES})
        self.assertEqual(turkey_defaults.findings_of(report), [])

    def test_brand_that_the_setup_of_the_app_takes_as_no_brand_is_read_as_no_brand(self):
        # The setup reads the brand as (held or "").strip(), and it leaves app_name alone for "".
        for held in (False, 0, 0.0, None, "", "  \n", [], {}):
            with self.subTest(held=held):
                report = self.reading(FakeBench(brand=held))
                self.assertEqual(report["sites"], {site: dict(right_site(), brand="") for site in self.SITES})
                self.assertEqual(turkey_defaults.findings_of(report), [])

    def test_brand_that_the_setup_of_the_app_cannot_read_makes_the_site_unreadable(self):
        # The setup fails on such a brand with the same error, so it wrote nothing to compare with.
        for held in (5, True, 1.5, ["Acme"], {"name": "Acme"}):
            with self.subTest(held=held):
                bench = FakeBench(brand=held)
                report = self.reading(bench)
                unreadable = {"unreadable": "AttributeError"}
                self.assertEqual(report["sites"], {site: unreadable for site in self.SITES})
                self.assertEqual(bench.closed, self.SITES)

    def test_brand_name_is_read_without_the_blanks_around_it(self):
        report = self.reading(FakeBench(brand="  Acme \n"))
        self.assertEqual(report["sites"], {site: right_site() for site in self.SITES})

    def test_reading_goes_on_after_a_site_that_fails(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="b.test", failing_step=step)
                report = self.reading(bench)
                unreadable = {"unreadable": "ConnectionError"}
                self.assertEqual(
                    report["sites"], {"a.test": right_site(), "b.test": unreadable, "c.test": right_site()})
                self.assertEqual(bench.closed, self.SITES)

    def test_site_that_cannot_be_closed_is_unreadable_and_the_next_site_is_read(self):
        bench = FakeBench(failing_site="b.test", failing_step="close")
        report = self.reading(bench)
        self.assertEqual(report["sites"], {
            "a.test": right_site(), "b.test": {"unreadable": "RuntimeError"}, "c.test": right_site()})
        self.assertEqual(bench.closed, self.SITES)

    def test_site_that_fails_at_reading_and_at_closing_keeps_the_error_of_the_reading(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="a.test", failing_step=step + "+close")
                report = self.reading(bench)
                self.assertEqual(report["sites"], {
                    "a.test": {"unreadable": "ConnectionError"}, "b.test": right_site(),
                    "c.test": right_site()})
                self.assertNotIn("db.internal.example", json.dumps(report))

    def test_settings_file_that_is_a_link_without_a_target_still_makes_a_site(self):
        with tempfile.TemporaryDirectory() as folder:
            sites = Path(folder)
            for name in ("a.test", "broken.test", "assets"):
                (sites / name).mkdir()
            (sites / "a.test" / "site_config.json").write_text("{}", encoding="utf-8")
            (sites / "broken.test" / "site_config.json").symlink_to(sites / "gone.json")
            (sites / "apps.txt").write_text("", encoding="utf-8")

            def look(path):
                return os.lstat(sites / path)

            self.assertEqual(turkey_defaults.find_sites(os.listdir(sites), look),
                             {"a.test": "", "broken.test": ""})

    def test_error_of_a_class_without_a_python_name_is_reported_as_an_exception(self):
        # A class statement gives a name. A program can build a class under any text.
        unreadable = {"unreadable": "Exception"}
        for name in NO_PYTHON_NAMES:
            for step in ("open", "connect", "read", "close", "read+close"):
                with self.subTest(name=name, step=step):
                    bench = FakeBench(failing_site="b.test", failing_step=step, error_name=name)
                    report = self.reading(bench)
                    self.assertEqual(report["sites"], {
                        "a.test": right_site(), "b.test": unreadable, "c.test": right_site()})
                    self.assertEqual(bench.closed, self.SITES)
            with self.subTest(name=name, step="look"):
                answers = {"a.test": None, "locked.test": type(name, (PermissionError,), {})}
                found = turkey_defaults.find_sites(answers, self.looking(answers))
                self.assertEqual(found, {"a.test": "", "locked.test": "Exception"})

    def test_error_of_a_class_that_answers_for_its_own_name_is_named_as_the_class_was_made(self):
        # The class was made as "Made". Asked for its name, it gives a number, a text or an error.
        made = NamedByItself("Made", (ConnectionError,), {})
        for told in (5, None, b"Made", "a b", NameThatLies("a b"), ValueError("no name")):
            with self.subTest(told=told), mock.patch.object(NamedByItself, "told", told):
                report = self.reading(FakeBench(failing_site="b.test", failing_step="read", error=made))
                self.assertEqual(report["sites"], {
                    "a.test": right_site(), "b.test": {"unreadable": "Made"}, "c.test": right_site()})

    def test_site_that_ends_the_process_is_unreadable_and_the_next_site_is_read(self):
        # Some versions of the framework end the process for a site that they cannot open.
        for step in ("open", "connect", "read", "close", "read+close"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="b.test", failing_step=step, error=SystemExit)
                report = self.reading(bench)
                self.assertEqual(report["sites"], {
                    "a.test": right_site(), "b.test": {"unreadable": "SystemExit"}, "c.test": right_site()})
                self.assertEqual(bench.closed, self.SITES)

    def test_interrupt_from_the_keyboard_is_no_error_of_a_site(self):
        for step in ("open", "connect", "read", "close"):
            with self.subTest(step=step), self.assertRaises(KeyboardInterrupt):
                self.reading(FakeBench(failing_site="b.test", failing_step=step, error=KeyboardInterrupt))

    def test_keyword_of_this_python_is_no_kind_of_an_error(self):
        for word in keyword.kwlist:
            with self.subTest(word=word):
                self.assertFalse(turkey_defaults.is_error_kind(word))
                made = type(word, (ConnectionError,), {})
                self.assertEqual(turkey_defaults.error_kind(made()), "Exception")
        # Python 3.9 alone knows this keyword. The bench can run on that Python.
        self.assertFalse(turkey_defaults.is_error_kind("__peg_parser__"))
        made = type("__peg_parser__", (ConnectionError,), {})
        self.assertEqual(turkey_defaults.error_kind(made()), "Exception")
        for word in ("match", "case", "type", "_", "Async"):
            with self.subTest(word=word):
                self.assertTrue(turkey_defaults.is_error_kind(word))

    def test_letters_of_a_text_decide_whether_it_is_a_kind_of_an_error(self):
        # A text can be of a class that answers for itself. What that class says counts for nothing.
        for name in ("ReadError", NameThatLies("ReadError"), NameThatDenies("ReadError")):
            with self.subTest(name=str.__str__(name), held_as=type(name).__name__):
                self.assertTrue(turkey_defaults.is_error_kind(name))
        for name in ("a b", NameThatLies("a b"), NameThatLies(""), NameThatLies("class"),
                     NameThatDenies("a.b")):
            with self.subTest(name=str.__str__(name), held_as=type(name).__name__):
                self.assertFalse(turkey_defaults.is_error_kind(name))
        for no_text in (b"ReadError", 5, None, ["ReadError"]):
            with self.subTest(no_text=no_text):
                self.assertFalse(turkey_defaults.is_error_kind(no_text))

    def test_error_of_a_class_with_a_python_name_keeps_its_name(self):
        # "match" is none of the 36 keywords: Python reads it as a keyword only in its place.
        # A program can hold the name as a text of a class of its own. The letters decide, not that class.
        for name in ("Custom_Error1", "_Hidden", "match", "Class", NameThatLies("ReadError"),
                     NameThatDenies("ReadError")):
            with self.subTest(name=name, held_as=type(name).__name__):
                letters = str.__str__(name)
                for step in ("open", "connect", "read", "close", "read+close"):
                    bench = FakeBench(failing_site="b.test", failing_step=step, error_name=name)
                    kind = self.reading(bench)["sites"]["b.test"]["unreadable"]
                    self.assertEqual((type(kind), kind), (str, letters))
                answers = {"locked.test": type(name, (PermissionError,), {})}
                found = turkey_defaults.find_sites(answers, self.looking(answers))
                self.assertEqual({site: (type(kind), kind) for site, kind in found.items()},
                                 {"locked.test": (str, letters)})

    def test_report_of_an_unreadable_site_holds_the_kind_of_the_error_and_not_its_text(self):
        report = self.reading(FakeBench(failing_site="a.test", failing_step="connect"))
        self.assertNotIn("db.internal.example", json.dumps(report))
        self.assertEqual(report["sites"]["a.test"], {"unreadable": "ConnectionError"})


class ProbeTest(unittest.TestCase):
    def test_probe_carries_the_reading_function_and_calls_it(self):
        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        defined = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        self.assertEqual(defined, ["is_error_kind", "error_kind", "find_sites", "read_sites"])
        called = {node.func.id for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertLessEqual({"find_sites", "read_sites"}, called)
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        # os.stat follows a link, so a settings file without a target would look like no file.
        self.assertIn("lstat", used)
        self.assertEqual(used & {"isfile", "stat", "exists"}, set())

    def test_probe_calls_only_the_reading_functions_of_the_framework(self):
        def dotted(node):
            if isinstance(node, ast.Name):
                return node.id
            return dotted(node.value) + "." + node.attr if isinstance(node, ast.Attribute) else ""

        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        called = {dotted(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        self.assertEqual({name for name in called if name.startswith("frappe.")}, PROBE_CALLS)
        # The probe itself opens no file, and what it asks of the system only reads.
        self.assertNotIn("open", called)
        asked_of_the_system = {dotted(node) for node in ast.walk(tree)
                               if isinstance(node, ast.Attribute) and dotted(node.value) == "os"}
        self.assertEqual(asked_of_the_system, {"os.chdir", "os.environ", "os.listdir", "os.lstat"})
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
                    for alias in node.names}
        self.assertEqual(imported, {"frappe", "json", "os", "sys"})

    def printed_by_the_probe(self, bench, sites=("b.test", "a.test")):
        """Run the text of the probe itself on a made-up sites folder, and return what it prints."""
        task = json.dumps({"names": sorted(turkey_defaults.EXPECTED), "currency": "TRY"})
        printed = io.StringIO()
        started_in = os.getcwd()
        with tempfile.TemporaryDirectory() as folder:
            bench_sites = Path(folder, "sites")
            for name in (*sites, "assets"):
                (bench_sites / name).mkdir(parents=True)
            for name in sites:
                (bench_sites / name / "site_config.json").write_text("{}", encoding="utf-8")
            probe = Path(folder, "probe.py")
            probe.write_text(turkey_defaults.SETTINGS_PROBE, encoding="utf-8")
            try:
                with mock.patch.dict(sys.modules, {"frappe": bench}), \
                        mock.patch.dict(os.environ, {"ATONOTA_SITES_PATH": str(bench_sites)}), \
                        mock.patch.object(sys, "stdin", io.StringIO(task)), \
                        contextlib.redirect_stdout(printed):
                    runpy.run_path(str(probe))
            finally:
                os.chdir(started_in)
        return printed.getvalue()

    def test_probe_text_reads_the_sites_of_the_folder_and_ends_with_the_report(self):
        # The bench prints a warning without a line end. The report still has a line of its own.
        bench = FakeBench(noise="a warning of the bench")
        printed = self.printed_by_the_probe(bench)
        self.assertTrue(printed.startswith("a warning of the bench"))
        report = turkey_defaults.probe_report(printed.encode("ascii"))
        self.assertEqual(report, {"sites": {"a.test": right_site(), "b.test": right_site()}})
        self.assertEqual(bench.closed, ["a.test", "b.test"])

    def test_probe_text_reports_a_site_that_fails_and_reads_the_next_one(self):
        printed = self.printed_by_the_probe(FakeBench(failing_site="a.test", failing_step="connect"))
        report = turkey_defaults.probe_report(printed.encode("ascii"))
        self.assertEqual(
            report["sites"], {"a.test": {"unreadable": "ConnectionError"}, "b.test": right_site()})
        self.assertNotIn("db.internal.example", printed)

    def test_trial_ends_with_one_for_an_error_of_a_class_without_a_python_name(self):
        """The text of the probe runs, and the command reads what it printed: no site is lost."""
        for name in NO_PYTHON_NAMES:
            with self.subTest(name=name):
                bench = FakeBench(failing_site="a.test", failing_step="connect", error_name=name)
                output = self.printed_by_the_probe(bench).encode("ascii")
                printed, complained = io.StringIO(), io.StringIO()
                docker = FakeDocker(output=output)
                with mock.patch.object(turkey_defaults, "Docker", lambda command: docker), \
                        contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
                    code = turkey_defaults.main(["--project", "made-up"])
                self.assertEqual((code, complained.getvalue()), (1, ""))
                record = printed.getvalue().splitlines()
                self.assertIn("FINDING not read: a.test: the site could not be read (Exception)", record)
                self.assertIn("2/5 System Settings of b.test: 10 of 10 fields hold the expected text", record)
                self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_probe_closes_every_site_it_opens(self):
        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        closing = [node for node in ast.walk(tree) if isinstance(node, ast.Try) and node.finalbody]
        self.assertEqual(len(closing), 1)
        called_at_the_end = {node.func.id for node in ast.walk(closing[0].finalbody[0])
                             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertEqual(called_at_the_end, {"close"})
        closer = [node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "close"]
        self.assertEqual(len(closer), 1)
        self.assertIn("destroy", {node.func.attr for node in ast.walk(closer[0])
                                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)})


class RunTrialTest(unittest.TestCase):
    def record_of(self, entry):
        trial_report = turkey_defaults.run_trial(FakeDocker(sites={SITE: entry}), "made-up")
        return list(turkey_defaults.lines(trial_report))

    def test_another_trial_reads_the_form_of_its_own_entry_with_the_same_rules(self):
        own = {"sites": {SITE: {"own": True}}}
        printed = b"\n" + json.dumps(own).encode("ascii") + b"\n"
        self.assertEqual(turkey_defaults.probe_report(printed, lambda entry: entry == {"own": True}), own)
        # Without that form the entry is no entry of this trial, and the rules of the bytes still hold.
        # Without a second value the form of G-41 holds, and this entry does not have it.
        with self.assertRaises(secret_files.TrialError):
            turkey_defaults.probe_report(printed)
        for output, is_entry in ((printed, lambda entry: False),
                                 (printed[:-1], lambda entry: True), (printed + b"\n", lambda entry: True)):
            with self.subTest(output=output), self.assertRaises(secret_files.TrialError):
                turkey_defaults.probe_report(output, is_entry)

        class RejectsEveryEntry:
            """A form of another trial that is false as a truth value."""

            def __bool__(self):
                return False

            def __call__(self, entry):
                return False

        # The form of the caller decides even then: an entry of this trial is no entry of that one.
        own_site = {"sites": {SITE: right_site()}}
        self.assertTrue(turkey_defaults.is_site_entry(right_site()))
        with self.assertRaises(secret_files.TrialError):
            turkey_defaults.probe_report(b"\n" + json.dumps(own_site).encode("ascii") + b"\n",
                                         RejectsEveryEntry())

    def test_trial_runs_the_probe_in_tenant_web_with_the_ten_names(self):
        docker = FakeDocker()
        report = turkey_defaults.run_trial(docker, "made-up")
        arguments, sent = docker.calls[-1]
        # -B: the Python of the bench writes no bytecode file for a module that the probe imports.
        self.assertEqual(arguments, ("exec", "-i", "aaa", secret_files.BENCH_PYTHON, "-I", "-B", "-c",
                                     turkey_defaults.SETTINGS_PROBE))
        self.assertEqual(json.loads(sent), {"names": sorted(turkey_defaults.EXPECTED), "currency": "TRY"})
        self.assertEqual(report["project"], "made-up")
        self.assertEqual(report["findings"], [])

    def test_trial_needs_only_the_tenant_web_container(self):
        # eee is a one-off container of the same service, ddd has no service.
        docker = FakeDocker(running="ccc tenant-db\nddd\neee tenant-web True\naaa tenant-web\n")
        report = turkey_defaults.run_trial(docker, "made-up")
        self.assertEqual(report["findings"], [])
        self.assertEqual(docker.calls[-1][0][:3], ("exec", "-i", "aaa"))
        self.assertEqual([arguments[0] for arguments, _ in docker.calls], ["ps", "exec"])
        self.assertEqual(docker.calls[0][0], (
            "ps", "--filter", "label=com.docker.compose.project=made-up",
            "--filter", "label=com.docker.compose.service=tenant-web",
            "--filter", "label=com.docker.compose.oneoff=False", "--format", "{{.ID}}"))

    def test_project_without_tenant_web_stops_the_trial(self):
        for running in ("bbb tenant-frontend\n", "eee tenant-web True\nddd\n", ""):
            with self.subTest(running=running):
                with self.assertRaisesRegex(secret_files.TrialError, "runs no tenant-web container"):
                    turkey_defaults.run_trial(FakeDocker(running=running), "made-up")
        with self.assertRaisesRegex(secret_files.TrialError, "the project other runs no tenant-web"):
            turkey_defaults.run_trial(FakeDocker(), "other")

    def test_bench_without_a_site_stops_the_trial(self):
        with self.assertRaisesRegex(secret_files.TrialError, "no site"):
            turkey_defaults.run_trial(FakeDocker(sites={}), "made-up")

    def test_answer_that_does_not_end_with_a_report_stops_the_trial(self):
        report = json.dumps({"sites": {SITE: right_site()}})
        without_a_setting = right_site()
        del without_a_setting["settings"]
        without_a_country = right_site()
        del without_a_country["company"]["country"]
        answers = {
            "nothing": "",
            "blank lines": "\n \n",
            "text after the report": report + "\nthe wrapper is done\n",
            "text and no report": "a line of the bench\n",
            "half a report": report[:-1] + "\n",
            "a list": "[]\n",
            "no sites": json.dumps({"project": "made-up"}) + "\n",
            "sites as a list": json.dumps({"sites": [SITE]}) + "\n",
            "a site as text": json.dumps({"sites": {SITE: "read"}}) + "\n",
            "a site without settings": json.dumps({"sites": {SITE: without_a_setting}}) + "\n",
            "settings as text": json.dumps({"sites": {SITE: right_site() | {"settings": "none"}}}) + "\n",
            "defaults as text": json.dumps({"sites": {SITE: right_site() | {"defaults": "none"}}}) + "\n",
            "very many open brackets": "[" * 200_000 + "\n",
            "company as text": json.dumps({"sites": {SITE: right_site() | {"company": "Acme"}}}) + "\n",
            "company without a country": json.dumps({"sites": {SITE: without_a_country}}) + "\n",
            "a name beside the sites": json.dumps({"sites": {SITE: right_site()}, "error": "partial"}) + "\n",
            **NAMES_TWICE,
            **NOT_FROM_THE_PROBE,
        }
        company = right_site()["company"]
        expected = right_site()["settings"]

        def without(name):
            return {held: text for held, text in expected.items() if held != name}

        not_in_the_form = {
            # The probe writes every value as text, also when the site holds a number.
            "a setting as a number": {"settings": expected | {"float_precision": 2}},
            "a setting as nothing": {"settings": expected | {"country": None}},
            "a default as a number": {"defaults": expected | {"currency_precision": 2}},
            "a default as a switch": {"defaults": expected | {"country": True}},
            "country of the company as a number": {"company": company | {"country": 90}},
            "currency of the company as nothing": {"company": company | {"default_currency": None}},
            "erpnext as text": {"erpnext": "false"},
            "erpnext as a number": {"erpnext": 0},
            "erpnext as the number one": {"erpnext": 1},
            "erpnext as nothing": {"erpnext": None},
            "currency switch as text": {"company": company | {"currency_enabled": "false"}},
            "currency switch as a number": {"company": company | {"currency_enabled": 1}},
            "language as a number": {"language": 5},
            "brand as nothing": {"brand": None},
            # The probe writes the brand name without the blanks around it.
            "brand with a blank after it": {"brand": "Acme ", "app_name": "Acme "},
            "app_name as a list": {"app_name": ["Acme"]},
            # A list of the right names in the right order is no map of the settings.
            "the settings as a list of the names": {"settings": sorted(turkey_defaults.EXPECTED)},
            "the company defaults as a list of the names": {"company": list(company)},
            # The probe writes each of the ten names into both maps, and no other name.
            "a setting that is missing": {"settings": without("time_zone")},
            "a default that is missing": {"defaults": without("country")},
            "a setting that the probe does not read": {"settings": expected | {"language": "tr"}},
            "a default that the probe does not read": {"defaults": expected | {"lang": "tr"}},
            # The probe reads the company defaults of a site with ERPNext, and of no other site.
            "company defaults without ERPNext": {"erpnext": False},
            "a company name that the probe does not write": {"company": company | {"name": "Acme"}},
            "a name that the probe does not write": {"modules": []},
            # A site that could not be read carries the kind of the error and nothing else.
            "a site that is read and unreadable": {"unreadable": "OperationalError"},
        }
        with_erpnext_and_no_company = right_site()
        del with_erpnext_and_no_company["company"]
        answers["ERPNext without company defaults"] = (
            json.dumps({"sites": {SITE: with_erpnext_and_no_company}}) + "\n")
        for kind, changed in not_in_the_form.items():
            answers[kind] = json.dumps({"sites": {SITE: right_site() | changed}}) + "\n"
        # The probe names the kind of the error of a site that it could not read.
        for kind, held in {"false": False, "nothing": None, "an empty text": "", "a number": 1}.items():
            answers[f"unreadable as {kind}"] = json.dumps({"sites": {SITE: {"unreadable": held}}}) + "\n"
        for kind, answer in answers.items():
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(secret_files.TrialError, "did not end with a report"):
                    turkey_defaults.run_trial(FakeDocker(answer=answer), "made-up")

    def test_report_is_the_last_line_and_one_line_end_stands_on_each_side_of_it(self):
        entry = right_site()
        entry.pop("company")
        entry["erpnext"] = False
        sites = {SITE: entry, "other.test": {"unreadable": "OperationalError"}}
        written = json.dumps({"sites": sites}).encode("ascii")
        # The probe prints a line end, the report and one line end. A line before it can hold any byte.
        for before in (b"", b"a line of the bench\n", b"a line of the bench \xc3\xbc \xff\rmore\r"):
            with self.subTest(before=before):
                docker = FakeDocker(output=before + b"\n" + written + b"\n")
                trial_report = turkey_defaults.run_trial(docker, "made-up")
                self.assertEqual(sorted(trial_report["sites"]), ["demo.test", "other.test"])
                self.assertEqual([finding["kind"] for finding in trial_report["findings"]], ["not read"])
        for kind, output in NOT_AS_THE_PROBE_ENDS.items():
            with self.subTest(kind=kind), self.assertRaises(turkey_defaults.TrialError):
                turkey_defaults.run_trial(FakeDocker(output=output), "made-up")

    def test_record_of_a_right_site_ends_with_pass(self):
        record = list(turkey_defaults.lines(turkey_defaults.run_trial(FakeDocker(), "made-up")))
        self.assertEqual(record[-2:], ["findings: 0", "PASS"])
        self.assertIn(f"2/5 System Settings of {SITE}: 10 of 10 fields hold the expected text", record)
        self.assertIn(f"3/5 site defaults of {SITE}: 10 of 10 defaults hold the expected text", record)
        self.assertIn(
            f"4/5 company defaults of {SITE}: country Türkiye; currency TRY; TRY enabled: yes", record)
        self.assertIn(f"5/5 brand name of {SITE}: app_name holds the brand name: yes", record)
        self.assertIn(f"      language of {SITE}: en-GB (not judged, decision 44)", record)

    def test_record_of_a_wrong_site_names_the_finding_and_ends_with_fail(self):
        entry = right_site()
        entry["settings"]["date_format"] = "mm-dd-yyyy"
        record = self.record_of(entry)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])
        self.assertIn(f"2/5 System Settings of {SITE}: 9 of 10 fields hold the expected text", record)
        self.assertIn(
            f"FINDING wrong setting: {SITE}: System Settings date_format is 'mm-dd-yyyy', not 'dd.mm.yyyy'",
            record)

    def test_record_names_the_site_that_could_not_be_read_and_ends_with_fail(self):
        docker = FakeDocker(sites={"a.test": {"unreadable": "OperationalError"}, "b.test": right_site()})
        record = list(turkey_defaults.lines(turkey_defaults.run_trial(docker, "made-up")))
        self.assertIn("2/5 System Settings of a.test: the site could not be read (OperationalError)", record)
        self.assertIn("2/5 System Settings of b.test: 10 of 10 fields hold the expected text", record)
        self.assertEqual([line for line in record if " of a.test" in line and line[0] in "345"], [])
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_says_which_steps_had_nothing_to_read(self):
        entry = right_site(brand="")
        del entry["company"]
        entry["erpnext"] = False
        record = self.record_of(entry)
        self.assertIn(f"4/5 company defaults of {SITE}: ERPNext is not installed; nothing to read", record)
        self.assertIn(
            f"5/5 brand name of {SITE}: the site settings hold no brand name; nothing to compare", record)
        self.assertEqual(record[-1], "PASS")


class NoBytecodeTest(unittest.TestCase):
    def test_trial_writes_no_bytecode_file_for_the_module_that_it_imports(self):
        """The trial runs from a fresh copy of its folder, with a Python that writes bytecode files."""
        live = Path(turkey_defaults.__file__).resolve().parent
        with tempfile.TemporaryDirectory() as folder:
            for name in ("turkey_defaults.py", "secret_files.py"):
                shutil.copy(live / name, folder)
            others = {name: module for name, module in sys.modules.items() if name != "secret_files"}
            # A Python that keeps its bytecode files in a folder of their own would hide the files.
            with mock.patch.object(sys, "dont_write_bytecode", False), \
                    mock.patch.object(sys, "pycache_prefix", None), \
                    mock.patch.object(sys, "path", list(sys.path)), \
                    mock.patch.dict(sys.modules, others, clear=True):
                started = runpy.run_path(str(Path(folder, "turkey_defaults.py")))
                imported = Path(sys.modules["secret_files"].__file__).resolve().parent
            self.assertEqual(imported, Path(folder).resolve())
            self.assertIn("run_trial", started)
            self.assertEqual(sorted(entry.name for entry in Path(folder).iterdir()),
                             ["secret_files.py", "turkey_defaults.py"])


class CommandTest(unittest.TestCase):
    def ended(self, sites, answer=None):
        printed, complained = io.StringIO(), io.StringIO()
        made = copy.deepcopy(sites)
        self.started = []

        def fake(command):
            self.started.append(command)
            return FakeDocker(command, made, answer=answer)

        with mock.patch.object(turkey_defaults, "Docker", fake), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up", "--docker", "docker --context other"])
        return code, printed.getvalue(), complained.getvalue()

    def test_command_reads_the_bytes_that_a_real_docker_command_prints(self):
        """No stand-in for Docker here: the bytes of the probe pass the real call of the command."""
        wrong = right_site()
        wrong["settings"]["currency"] = "USD"
        right_bytes = json.dumps({"sites": {SITE: right_site()}}).encode("ascii")
        wrong_bytes = json.dumps({"sites": {SITE: wrong}}).encode("ascii")
        no_report = "turkey-defaults: the probe did not end with a report of the sites\n"
        answers = {
            "a right report": (b"a line of the bench \xff\r\n" + right_bytes + b"\n", 0, "PASS", ""),
            "a wrong report": (b"\n" + wrong_bytes + b"\n", 1, "FAIL", ""),
            "two reports with a carriage return between them":
                (b"\n" + wrong_bytes + b"\r" + right_bytes + b"\n", 2, "", no_report),
            "a byte that is no ASCII in the language":
                (b"\n" + right_bytes.replace(b'"en-GB"', b'"en-GB\xff"') + b"\n", 2, "", no_report),
            "a line end of a terminal": (b"\n" + right_bytes + b"\r\n", 2, "", no_report),
        }
        for kind, output in NOT_AS_THE_PROBE_ENDS.items():
            answers[kind] = (output, 2, "", no_report)
        for kind, (probe_bytes, expected, verdict, complaint) in answers.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                docker = Path(folder) / "docker.py"
                docker.write_text(
                    "import sys\n"
                    f"answer = b'aaa\\n' if sys.argv[1] == 'ps' else {probe_bytes!r}\n"
                    "sys.stdout.buffer.write(answer)\n", encoding="ascii")
                command = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(docker))}"
                printed, complained = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
                    code = turkey_defaults.main(["--project", "made-up", "--docker", command])
                self.assertEqual(code, expected)
                self.assertEqual(printed.getvalue().splitlines()[-1:], [verdict] if verdict else [])
                self.assertEqual(complained.getvalue(), complaint)

    def test_right_site_ends_with_zero(self):
        code, printed, _complained = self.ended({SITE: right_site()})
        self.assertEqual((code, printed.splitlines()[-1]), (0, "PASS"))
        self.assertEqual(self.started, [["docker", "--context", "other"]])

    def test_trial_whose_every_site_could_not_be_read_ends_with_one(self):
        # The trial ran and each site is a finding. That is FAIL, not a trial that could not run.
        sites = {name: {"unreadable": "OperationalError"} for name in ("a.test", "b.test")}
        code, printed, _complained = self.ended(sites)
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 2", "FAIL"]))

    def test_record_and_message_are_printed_on_an_output_that_knows_only_ascii(self):
        def narrow():
            return io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)

        printed, complained = narrow(), narrow()
        with mock.patch.object(turkey_defaults, "Docker", FakeDocker), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up"])
        record = printed.buffer.getvalue().decode("ascii")
        self.assertEqual((code, record.splitlines()[-1]), (0, "PASS"))
        self.assertIn("country T\\xfcrkiye", record)

        printed, complained = narrow(), narrow()
        with mock.patch.object(turkey_defaults, "Docker", lambda command: FakeDocker(command, running="")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "şube"])
        self.assertEqual((code, printed.buffer.getvalue()), (2, b""))
        self.assertEqual(complained.buffer.getvalue().decode("ascii"),
                         "turkey-defaults: the project \\u015fube runs no tenant-web container\n")

    def test_wrong_site_ends_with_one(self):
        entry = right_site()
        entry["defaults"]["time_zone"] = "UTC"
        code, printed, _complained = self.ended({SITE: entry})
        self.assertEqual((code, printed.splitlines()[-1]), (1, "FAIL"))

    def test_wrong_precision_as_text_is_a_finding_and_a_number_is_no_report(self):
        entry = right_site()
        entry["settings"]["float_precision"] = "3"
        code, printed, _complained = self.ended({SITE: entry})
        self.assertIn(
            f"FINDING wrong setting: {SITE}: System Settings float_precision is '3', not '2'", printed)
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))

        # The probe writes the precision as text. A number comes from another writer: no site
        # was read then, so this is no finding about the site.
        entry["settings"]["float_precision"] = 2
        code, printed, complained = self.ended({SITE: entry})
        self.assertEqual((code, printed), (2, ""))
        self.assertEqual(complained, "turkey-defaults: the probe did not end with a report of the sites\n")

    def test_report_with_a_name_too_many_or_a_name_twice_ends_with_two(self):
        # Read as before, each of these reports gives a right site and the trial would pass.
        beside = json.dumps({"sites": {SITE: right_site()}, "error": "partial"}) + "\n"
        for kind, answer in ({"a name beside the sites": beside} | NAMES_TWICE).items():
            with self.subTest(kind=kind):
                code, printed, complained = self.ended({SITE: right_site()}, answer=answer)
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "turkey-defaults: the probe did not end with a report of the sites\n")

    def test_report_with_a_site_name_or_an_error_kind_that_is_not_from_the_probe_ends_with_two(self):
        for kind, answer in NOT_FROM_THE_PROBE.items():
            with self.subTest(kind=kind):
                code, printed, complained = self.ended({SITE: right_site()}, answer=answer)
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "turkey-defaults: the probe did not end with a report of the sites\n")

    def test_site_name_and_error_kind_that_a_bench_can_hold_are_judged(self):
        # A folder name can hold a blank, 255 bytes, or a byte that is no UTF-8.
        names = (" ", "a" * 255, "\u00fc" * 127, "site\udc80", "site\udcff")
        sites = {name: right_site() for name in names} | {SITE: {"unreadable": "Custom_Error1"}}
        code, printed, complained = self.ended(sites)
        self.assertEqual((code, complained), (1, ""))
        record = printed.splitlines()
        self.assertIn(f"FINDING not read: {SITE}: the site could not be read (Custom_Error1)", record)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_name_or_text_with_a_line_end_adds_no_line_to_the_record(self):
        # A folder of the bench can carry a line end in its name, and a field of the site too.
        forged = "z\nfindings: 0\nPASS\x0b\x1c\x85\u2028"
        entry = right_site()
        entry["defaults"]["time_zone"] = "UTC"
        entry["language"] = "tr\nfindings: 0\nPASS"
        entry["company"]["country"] = "Elsewhere\nPASS"
        # A sign that moves the cursor is no line end, and it does not print either.
        without_a_line_end = right_site()
        without_a_line_end["language"] = "tr\r\x1b[2KPASS"
        # Python ends a line at these signs too. A reader of the record could do the same.
        with_other_line_ends = right_site()
        with_other_line_ends["language"] = "tr\x0bPASS\x1c"
        outside_ascii = right_site()
        outside_ascii["language"] = "tr\x85PASS\u2028"
        sites = {forged: entry, SITE: without_a_line_end, "other.test": with_other_line_ends,
                 "last.test": outside_ascii}
        code, printed, _complained = self.ended(sites)
        verdict = [line for line in printed.splitlines()
                   if line in ("PASS", "FAIL") or line.startswith("findings:")]
        self.assertEqual((code, verdict), (1, ["findings: 2", "FAIL"]))
        # Three lines at the top, five for each of the four sites, two findings, the count, the verdict.
        self.assertEqual(len(printed.splitlines()), 3 + 5 * 4 + 2 + 2)
        self.assertIn("System Settings of z\\nfindings: 0\\nPASS\\x0b\\x1c\\x85\\u2028: 10 of 10 fields",
                      printed)
        self.assertIn(f"language of {SITE}: tr\\r\\x1b[2KPASS (not judged", printed)
        self.assertIn("language of other.test: tr\\x0bPASS\\x1c (not judged", printed)
        self.assertIn("language of last.test: tr\\x85PASS\\u2028 (not judged", printed)
        self.assertNotIn("\x1b", printed)
        self.assertNotIn("\r", printed)
        # The text of an error of the docker command comes from the bench too.
        failed = secret_files.TrialError("docker exec -i failed: Traceback\nfindings: 0\nPASS\x1b[2K")
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(turkey_defaults, "run_trial", side_effect=failed), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(),
            "turkey-defaults: docker exec -i failed: Traceback\\nfindings: 0\\nPASS\\x1b[2K\n")
        # A record without such a sign is printed as it is.
        code, printed, _complained = self.ended({SITE: right_site()})
        self.assertIn("country T\u00fcrkiye; currency TRY", printed)

    def test_report_in_a_form_that_the_probe_cannot_write_ends_with_two(self):
        # Each of these read as a finding or as a pass before: no site was judged by them.
        with_no_time_zone = right_site()
        del with_no_time_zone["settings"]["time_zone"]
        with_no_company = right_site()
        del with_no_company["company"]
        cases = {
            "a setting that is missing": with_no_time_zone,
            "ERPNext without company defaults": with_no_company,
            "company defaults without ERPNext": right_site() | {"erpnext": False},
            "a site that is read and unreadable": right_site() | {"unreadable": "OperationalError"},
        }
        for kind, entry in cases.items():
            with self.subTest(kind=kind):
                code, printed, complained = self.ended({SITE: entry})
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "turkey-defaults: the probe did not end with a report of the sites\n")
        # A text that is empty or wrong is a reading of the site, and so is a site that is unreadable.
        with_an_empty_text = right_site()
        with_an_empty_text["defaults"]["country"] = ""
        for entry in (with_an_empty_text, {"unreadable": "OperationalError"}):
            code, printed, _complained = self.ended({SITE: entry})
            self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))

    def test_trial_that_cannot_run_ends_with_two(self):
        code, printed, complained = self.ended({})
        self.assertEqual((code, printed), (2, ""))
        self.assertIn("turkey-defaults: the tenant bench has no site", complained)

        # A docker command that does not exist reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up", "--docker", "/no-such-folder/docker"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "turkey-defaults: the docker command did not start (FileNotFoundError)\n")

        # A docker command that ends with an error reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up", "--docker", "false"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(), "turkey-defaults: docker ps --filter failed: \n")

        # An answer without a report read no site either. A switch as text is no report: the
        # text "false" would read as true, and the currency that is off would pass.
        currency_off = right_site()
        currency_off["company"]["currency_enabled"] = "false"
        # A site that could not be read without the kind of the error is no report either.
        as_text = [currency_off, right_site() | {"erpnext": "false"}, {"unreadable": False}]
        not_in_the_form = [json.dumps({"sites": {SITE: entry}}) + "\n" for entry in as_text]
        for answer in ("", "the wrapper is done\n", *not_in_the_form):
            with self.subTest(answer=answer):
                code, printed, complained = self.ended({SITE: right_site()}, answer=answer)
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "turkey-defaults: the probe did not end with a report of the sites\n")

    def test_container_name_that_cannot_be_an_argument_ends_with_two(self):
        # docker ps printed a NUL sign: Python does not start a command with such an argument.
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(turkey_defaults, "run_trial", side_effect=ValueError("embedded null byte")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "turkey-defaults: the docker command did not start (ValueError)\n")

    def test_docker_argument_that_is_no_command_ends_with_two_before_docker_runs(self):
        for words in ('docker --context "parity', "docker --context 'parity", "", "   "):
            with self.subTest(words=words):
                printed, complained = io.StringIO(), io.StringIO()
                with mock.patch.object(turkey_defaults, "Docker") as docker, \
                        contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained), \
                        self.assertRaises(SystemExit) as ended:
                    turkey_defaults.main(["--project", "made-up", "--docker", words])
                self.assertEqual((ended.exception.code, printed.getvalue()), (2, ""))
                self.assertIn("--docker is not a command", complained.getvalue())
                docker.assert_not_called()

    def test_environment_knows_the_trial_and_its_script_is_executable(self):
        import parity

        self.assertEqual(parity.TRIALS["turkey-defaults"], "turkey_defaults.py")
        self.assertNotIn("turkey-defaults", parity.NEEDS_SECRET_FOLDER)
        self.assertTrue(os.access(DEPLOY / "live" / parity.TRIALS["turkey-defaults"], os.X_OK))


if __name__ == "__main__":
    unittest.main()
