#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Live trial of G-41: every site holds the country defaults of the product.

The trial runs on the server of an environment (decision of AJA-6558). It reads the settings of
every site and writes nothing. The same steps run against the live-like local environment
(deploy/parity/README.md).

Usage:
  turkey_defaults.py --project atonota-<environment>
  turkey_defaults.py --project fs-parity --docker "docker --context colima-factory"

Steps:
  1. Find the running tenant-web container of the compose project. No other service is needed.
  2. Read ten fields of System Settings of every site. Each must hold the text of EXPECTED.
  3. Read the site default of the same ten names. Each must hold the same text.
  4. On a site with ERPNext: Global Defaults must hold the country and the currency, and the
     currency must be enabled.
  5. On a site with a brand name in its settings: System Settings app_name must hold that name.

A site that cannot be opened, read or closed is a finding. The other sites are still read. A
folder whose settings file cannot be looked at may be a site, so it is a finding too.

The trial does not judge the language of a site: a site keeps its own language (decision 44).
It prints the language so that the trial record shows it.

apps/platform_core/platform_core/config/turkey_setup.py writes these settings after the setup
wizard and after every migration. deploy/tests/test_live_turkey_defaults.py keeps EXPECTED in
step with that file.

The trial ends with PASS (exit 0) or FAIL (exit 1). A trial that cannot run, for example
without a running tenant-web container, ends with exit 2. Python 3.9+, standard library only.
"""

import argparse
import inspect
import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The trial writes nothing: Python would else keep the bytecode of secret_files.py in this folder.
sys.dont_write_bytecode = True

from secret_files import BENCH_PYTHON, Docker, TrialError  # noqa: E402

# What turkey_setup.py writes into System Settings and into the site defaults.
EXPECTED = {
    "country": "Türkiye",
    "time_zone": "Europe/Istanbul",
    "currency": "TRY",
    "number_format": "#.###,##",
    "date_format": "dd.mm.yyyy",
    "time_format": "HH:mm",
    "first_day_of_the_week": "Monday",
    "float_precision": "2",
    "currency_precision": "2",
    "rounding_method": "Commercial Rounding",
}
COUNTRY, CURRENCY = EXPECTED["country"], EXPECTED["currency"]

def is_error_kind(name):
    """True when <name> can stand in the report as the kind of an error.

    The function runs inside tenant-web too: SETTINGS_PROBE carries its source, so the probe and
    the trial use one rule. A kind is a plain text of ASCII letters, digits and "_" that is not
    empty, starts with no digit and is none of the 36 words below. A letter outside ASCII can be
    a name in one Python and not in another. The words are the keywords of Python 3.9 to 3.14,
    and they stand here as a list for the same reason: the Python of the bench and the Python of
    the trial can know other keywords. Python 3.9 alone knows "__peg_parser__". A name can be a
    text of a class that answers for itself. So the letters are taken as str holds them, and
    the letters decide: what that class says of the text counts for nothing.
    """
    keywords = ("False", "None", "True", "__peg_parser__", "and", "as", "assert", "async", "await",
                "break", "class", "continue", "def", "del", "elif", "else", "except", "finally", "for",
                "from", "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass",
                "raise", "return", "try", "while", "with", "yield")
    if not isinstance(name, str):
        return False
    letters = str.__str__(name)
    return letters.isascii() and letters.isidentifier() and letters not in keywords


def error_kind(error):
    """The name of the class of <error>, or "Exception" when that name is no kind of an error.

    The function runs inside tenant-web: SETTINGS_PROBE carries its source. A program can build
    a class under any text, with a dot, a blank or a line end in it, or under a keyword. The
    trial takes only a kind (is_error_kind), so that a text of an error cannot come into the
    record, and the report says "Exception" for such a class.

    A class can answer for its own name, so the name is taken as the interpreter holds it. A
    program can hold that name as a text of a class of its own. The report then holds the
    letters of the name as a plain text: a name whose letters are a kind stays.
    """
    name = str.__str__(type.__dict__["__name__"].__get__(type(error)))
    return name if is_error_kind(name) else "Exception"


def find_sites(names, look):
    """Which of <names> are sites: {name: ""}, or {name: kind of the error} when nobody can tell.

    The function runs inside tenant-web: SETTINGS_PROBE carries its source. A site is a folder
    with a site_config.json; <look> is os.lstat, which does not follow a link. So a settings
    file that is a link without a target still makes a site, and the reading reports it. A name
    without that file is no site. When the file cannot be looked at, for example for a missing
    permission, the name may be a site, so it stays in the answer with the kind of the error.
    """
    found = {}
    for name in sorted(names):
        try:
            look(name + "/site_config.json")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            found[name] = error_kind(error)
        else:
            found[name] = ""
    return found


def read_sites(frappe, task, found):
    """Read the settings of every site of <found> (find_sites) and write nothing.

    The function runs inside tenant-web with the bench Python: SETTINGS_PROBE carries its source.
    A site that cannot be opened, read or closed gets an entry that names the kind of the error,
    and the next site is read. When the reading and the closing both fail, the entry names the
    error of the reading. The text of the error stays out of the report: it can hold an address.
    A framework can end the process for a site that it cannot open: that is SystemExit, and the
    site is unreadable like any other. An interrupt from the keyboard is no error of a site.
    """

    def close():
        try:
            frappe.destroy()
        except (Exception, SystemExit) as error:
            return error_kind(error)
        return ""

    def text(held):
        return "" if held is None else str(held)

    def single(doctype, name):
        return text(frappe.db.get_single_value(doctype, name, cache=False))

    report = {"sites": {}}
    for site, hidden in found.items():
        if hidden:
            report["sites"][site] = {"unreadable": hidden}
            continue
        try:
            # force: a site that stayed open after a failed closing must not answer for this one.
            frappe.init(site, force=True)
            frappe.connect()
            entry = {
                "settings": {name: single("System Settings", name) for name in task["names"]},
                "defaults": {name: text(frappe.db.get_default(name)) for name in task["names"]},
                "language": single("System Settings", "language"),
                # As the setup of the app reads it: what is false there is no brand name.
                "brand": (frappe.conf.get("identity_brand_name") or "").strip(),
                "app_name": single("System Settings", "app_name"),
                "erpnext": "erpnext" in frappe.get_installed_apps(),
            }
            if entry["erpnext"]:
                entry["company"] = {
                    "country": single("Global Defaults", "country"),
                    "default_currency": single("Global Defaults", "default_currency"),
                    "currency_enabled": bool(frappe.db.get_value("Currency", task["currency"], "enabled")),
                }
        except (Exception, SystemExit) as error:
            entry = {"unreadable": error_kind(error)}
        finally:
            not_closed = close()
        if not_closed and "unreadable" not in entry:
            entry = {"unreadable": not_closed}
        report["sites"][site] = entry
    return report


# What read_sites writes for a site that it read, and for the company defaults of that site:
# the names in the order in which it writes them.
ENTRY_NAMES = ["settings", "defaults", "language", "brand", "app_name", "erpnext"]
COMPANY_NAMES = ["country", "default_currency", "currency_enabled"]
# What read_sites writes as text for a site that it read.
TEXT_NAMES = ("language", "brand", "app_name")

# Runs inside tenant-web with the bench Python; the task comes in on stdin as JSON.
SETTINGS_PROBE = "\n".join((
    "import json, os, sys",
    "task = json.load(sys.stdin)",
    'os.chdir(os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites"))',
    "import frappe",
    inspect.getsource(is_error_kind),
    inspect.getsource(error_kind),
    inspect.getsource(find_sites),
    inspect.getsource(read_sites),
    'print("\\n" + json.dumps(read_sites(frappe, task, find_sites(os.listdir("."), os.lstat))))',
))


def findings_of(report):
    """What keeps a site from holding the country defaults."""
    findings = []

    def add(kind, site, what):
        findings.append({"kind": kind, "site": site, "what": what})

    for site, entry in sorted(report["sites"].items()):
        if "unreadable" in entry:
            add("not read", site, f"the site could not be read ({entry['unreadable']})")
            continue
        for name, wanted in EXPECTED.items():
            held = entry["settings"][name]
            if held != wanted:
                add("wrong setting", site, f"System Settings {name} is {held!r}, not {wanted!r}")
            held = entry["defaults"][name]
            if held != wanted:
                add("wrong default", site, f"the site default {name} is {held!r}, not {wanted!r}")
        company = entry.get("company")
        if company is not None:
            if company["country"] != COUNTRY:
                add("wrong company default", site,
                    f"Global Defaults country is {company['country']!r}, not {COUNTRY!r}")
            if company["default_currency"] != CURRENCY:
                add("wrong company default", site,
                    f"Global Defaults default_currency is {company['default_currency']!r}, not {CURRENCY!r}")
            if not company["currency_enabled"]:
                add("currency off", site, f"the currency {CURRENCY} is not enabled")
        if entry["brand"] and entry["app_name"] != entry["brand"]:
            add("wrong brand name", site, "System Settings app_name differs from identity_brand_name")
    return findings


def web_container(docker, project):
    """The id of the running tenant-web container of the compose project.

    The probe runs only there, so the trial asks for no other service of the project. A
    container that "compose run" started for one command carries the same service name. It is
    not the service, so the one-off label leaves it out.
    """
    labels = {"project": project, "service": "tenant-web", "oneoff": "False"}
    filters = [word for name, held in labels.items()
               for word in ("--filter", f"label=com.docker.compose.{name}={held}")]
    listed = docker.run("ps", *filters, "--format", "{{.ID}}").stdout.split()
    if not listed:
        raise TrialError(f"the project {project} runs no tenant-web container")
    return listed[0]


def is_text_map(held):
    """True when <held> holds a text for each name of EXPECTED and no other name.

    read_sites writes all ten names, also for a field that holds nothing, and every value as text,
    also when the site holds a number. Another map is no reading of a site.
    """
    return (isinstance(held, dict) and list(held) == sorted(EXPECTED)
            and all(isinstance(text, str) for text in held.values()))


def is_company_entry(company):
    return (isinstance(company, dict) and list(company) == COMPANY_NAMES
            and isinstance(company["country"], str) and isinstance(company["default_currency"], str)
            and isinstance(company["currency_enabled"], bool))


def is_site_entry(entry):
    """True when <entry> has the form that read_sites writes for one site, name for name.

    The two switches are true or false and nothing else. The text "false" is not empty: read as a
    switch it would stand for true, and a currency that is off would pass. The company defaults
    are there for a site with ERPNext and for no other site. The brand name has no blanks
    around it. A site that could not be read carries the kind of the error and nothing else.
    The kind comes from error_kind, so is_error_kind holds for it. A text with a blank, a dot or a
    line end is the text of an error, and that stays out of the record.
    """
    if not isinstance(entry, dict):
        return False
    if "unreadable" in entry:
        kind = entry["unreadable"]
        return entry.keys() == {"unreadable"} and is_error_kind(kind)
    if not isinstance(entry.get("erpnext"), bool):
        return False
    return (list(entry) == (ENTRY_NAMES + ["company"] if entry["erpnext"] else ENTRY_NAMES)
            and all(isinstance(entry[name], str) for name in TEXT_NAMES)
            and entry["brand"] == entry["brand"].strip()
            and is_text_map(entry["settings"]) and is_text_map(entry["defaults"])
            and (not entry["erpnext"] or is_company_entry(entry["company"])))


def is_site_name(name):
    """True when <name> can be a name in the folder of the sites: the probe lists that folder.

    A name there has 1 to 255 bytes, holds no "/" and no NUL sign, and is never "." or "..".
    A byte that is no UTF-8 comes as a sign from U+DC80 to U+DCFF: only such a sign goes back
    to a byte, and any other half of a sign pair is no name of a folder. Bytes that are a
    letter in UTF-8 come as the letter, so the bytes of the name must read back as the name.
    """
    try:
        raw = name.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        return False
    return (0 < len(raw) <= 255 and raw.decode("utf-8", "surrogateescape") == name
            and name not in (".", "..") and "/" not in name and "\x00" not in name)


def one_line(text):
    """<text> as one line of the record.

    A line with a sign that does not print is written whole in codes: a line end as "\\n", and
    also a letter outside ASCII and a backslash. Any other line stays as it is.

    A site name, a text of a site and the text of an error of the docker command come from
    the bench. With a line end in it, such a text could add a line, for example a second "PASS".
    """
    return text if text.isprintable() else text.encode("unicode_escape").decode("ascii")


def probe_report(output, is_entry=None):
    """The report on the last line that the probe printed. <output> is the bytes that docker printed.

    Another trial gives <is_entry>: the form of the entry that its own probe writes for a site.
    Without <is_entry> an entry has the form that is_site_entry checks.

    The docker command can be a wrapper. A wrapper can drop this line or print after it. The trial
    has read no site then, so it stops: that is exit code 2 and not a finding about a site.

    The probe ends a line with "\\n" and prints nothing after the report. So only the byte "\\n"
    ends a line here. Read as text, a carriage return would end a line too, and str.splitlines
    also ends a line at a sign like "\\x0b": of two reports on one line the trial would read the
    second one and drop the first.

    The probe prints a line end, the report and one line end. So the output ends with these
    three, and the report is the line between the two line ends. A wrapper that drops the last
    line end, prints one more or prints a line of blanks after the report did not hand on what
    the probe printed. The lines of the bench before the report can hold any byte.

    The probe writes the report with json.dumps, so the line is ASCII and json.dumps writes the
    same line again from what was read. A line that comes out in another way is no report: it
    holds a name twice, a blank or a carriage return that the probe does not write, an escape
    that the probe does not write, or a byte below 0x80 that json.dumps writes as an escape.
    """
    # The last two line ends are enough: the lines of the bench are not split.
    printed = output.rsplit(b"\n", 2)
    try:
        if len(printed) < 3 or printed[-1]:
            raise ValueError("no line end before the report or no line end after it")
        written = printed[-2].decode("ascii")
        report = json.loads(written)
        if json.dumps(report) != written:
            raise ValueError("the probe does not write the report in this way")
    except (ValueError, RecursionError):
        # A byte that is no ASCII raises ValueError. A line of very many open brackets is no report either.
        report = None
    sites = report["sites"] if isinstance(report, dict) and report.keys() == {"sites"} else None
    # The form that the caller gives decides, also when it is false as a truth value.
    entry_form = is_site_entry if is_entry is None else is_entry
    if not isinstance(sites, dict) or list(sites) != sorted(sites) or not all(
            is_site_name(name) and entry_form(entry) for name, entry in sites.items()):
        raise TrialError("the probe did not end with a report of the sites")
    return report


def run_trial(docker, project):
    """Run the steps and return the report."""
    web = web_container(docker, project)
    task = {"names": sorted(EXPECTED), "currency": CURRENCY}
    output = docker.run_bytes("exec", "-i", web, BENCH_PYTHON, "-I", "-B", "-c", SETTINGS_PROBE,
                              bytes_input=json.dumps(task).encode("ascii"))
    report = probe_report(output)
    if not report["sites"]:
        raise TrialError("the tenant bench has no site")
    report["project"] = project
    report["findings"] = findings_of(report)
    return report


def lines(report):
    """The report as text for the trial record."""

    def word(state):
        return "yes" if state else "no"

    def right(held):
        return sum(1 for name, wanted in EXPECTED.items() if held[name] == wanted)

    yield "G-41 live trial: every site holds the country defaults"
    yield f"project: {report['project']}; sites: {', '.join(sorted(report['sites']))}"
    yield "1/5 container: tenant-web is running"
    for site, entry in sorted(report["sites"].items()):
        if "unreadable" in entry:
            yield f"2/5 System Settings of {site}: the site could not be read ({entry['unreadable']})"
            continue
        yield (f"2/5 System Settings of {site}: {right(entry['settings'])} of {len(EXPECTED)} fields "
               "hold the expected text")
        yield (f"3/5 site defaults of {site}: {right(entry['defaults'])} of {len(EXPECTED)} defaults "
               "hold the expected text")
        company = entry.get("company")
        if company is None:
            yield f"4/5 company defaults of {site}: ERPNext is not installed; nothing to read"
        else:
            yield (f"4/5 company defaults of {site}: country {company['country'] or 'not set'}; "
                   f"currency {company['default_currency'] or 'not set'}; "
                   f"{CURRENCY} enabled: {word(company['currency_enabled'])}")
        if entry["brand"]:
            yield (f"5/5 brand name of {site}: app_name holds the brand name: "
                   f"{word(entry['app_name'] == entry['brand'])}")
        else:
            yield f"5/5 brand name of {site}: the site settings hold no brand name; nothing to compare"
        yield f"      language of {site}: {entry['language'] or 'not set'} (not judged, decision 44)"
    for finding in report["findings"]:
        yield f"FINDING {finding['kind']}: {finding['site']}: {finding['what']}"
    yield f"findings: {len(report['findings'])}"
    yield "FAIL" if report["findings"] else "PASS"


def trial_command(name, description, argv, docker_class, trial, record_lines):
    """Run one trial as a command and give its exit code.

    <name> starts every line of an error. <trial> takes the docker command and the project and
    gives the report. <record_lines> turns the report into the lines of the record.
    """
    root = argparse.ArgumentParser(description=description,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--project", required=True, help="compose project, for example atonota-<environment>")
    root.add_argument("--docker", default="docker",
                      help='docker command, for example "docker --context colima-factory"')
    arguments = root.parse_args(argv)
    # The project name, a site name or the text of an error can hold a letter that the output
    # cannot show. The letter is then written as an escape, so the trial still prints its record
    # and its exit code holds.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        command = shlex.split(arguments.docker)
    except ValueError:
        command = []
    if not command:
        # No docker command ran and no site was read: argparse ends with exit code 2.
        root.error("--docker is not a command: it is empty, or a quote in it is not closed")
    try:
        report = trial(docker_class(command), arguments.project)
    except TrialError as error:
        print(one_line(f"{name}: {error}"), file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        # The docker command itself did not start, so no site was read. Python raises ValueError
        # for an argument with a NUL sign, for example in a container name that docker ps printed.
        print(f"{name}: the docker command did not start ({type(error).__name__})", file=sys.stderr)
        return 2
    print("\n".join(one_line(line) for line in record_lines(report)))
    return 1 if report["findings"] else 0


def main(argv=None):
    return trial_command("turkey-defaults", __doc__, argv, Docker, run_trial, lines)


if __name__ == "__main__":
    sys.exit(main())
