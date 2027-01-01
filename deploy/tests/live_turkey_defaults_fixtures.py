# SPDX-License-Identifier: MIT
"""Made-up sites, reports and stand-ins for the tests of the G-41 trial (deploy/live/turkey_defaults.py).

The tests live in test_live_turkey_defaults.py. This module holds no test, so discovery skips it.
"""

import json
import sys
import types
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "parity"))

import turkey_defaults  # noqa: E402

SITE = "demo.test"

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

