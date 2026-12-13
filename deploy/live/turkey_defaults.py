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
            found[name] = type(error).__name__
        else:
            found[name] = ""
    return found


def read_sites(frappe, task, found):
    """Read the settings of every site of <found> (find_sites) and write nothing.

    The function runs inside tenant-web with the bench Python: SETTINGS_PROBE carries its source.
    A site that cannot be opened, read or closed gets an entry that names the kind of the error,
    and the next site is read. When the reading and the closing both fail, the entry names the
    error of the reading. The text of the error stays out of the report: it can hold an address.
    """

    def close():
        try:
            frappe.destroy()
        except Exception as error:
            return type(error).__name__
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
            frappe.init(site)
            frappe.connect()
            entry = {
                "settings": {name: single("System Settings", name) for name in task["names"]},
                "defaults": {name: text(frappe.db.get_default(name)) for name in task["names"]},
                "language": single("System Settings", "language"),
                "brand": text(frappe.conf.get("identity_brand_name")).strip(),
                "app_name": single("System Settings", "app_name"),
                "erpnext": "erpnext" in frappe.get_installed_apps(),
            }
            if entry["erpnext"]:
                entry["company"] = {
                    "country": single("Global Defaults", "country"),
                    "default_currency": single("Global Defaults", "default_currency"),
                    "currency_enabled": bool(frappe.db.get_value("Currency", task["currency"], "enabled")),
                }
        except Exception as error:
            entry = {"unreadable": type(error).__name__}
        finally:
            not_closed = close()
        if not_closed and "unreadable" not in entry:
            entry = {"unreadable": not_closed}
        report["sites"][site] = entry
    return report


# Runs inside tenant-web with the bench Python; the task comes in on stdin as JSON.
SETTINGS_PROBE = "\n".join((
    "import json, os, sys",
    "task = json.load(sys.stdin)",
    'os.chdir(os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites"))',
    "import frappe",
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
            held = entry["settings"].get(name, "")
            if held != wanted:
                add("wrong setting", site, f"System Settings {name} is {held!r}, not {wanted!r}")
            held = entry["defaults"].get(name, "")
            if held != wanted:
                add("wrong default", site, f"the site default {name} is {held!r}, not {wanted!r}")
        company = entry.get("company")
        if entry["erpnext"] and company is None:
            add("not read", site, "Global Defaults of a site with ERPNext was not read")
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


def run_trial(docker, project):
    """Run the steps and return the report."""
    web = web_container(docker, project)
    task = {"names": sorted(EXPECTED), "currency": CURRENCY}
    output = docker.run("exec", "-i", web, BENCH_PYTHON, "-I", "-c", SETTINGS_PROBE,
                        text_input=json.dumps(task)).stdout
    report = json.loads(output.strip().splitlines()[-1])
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
        return sum(1 for name, wanted in EXPECTED.items() if held.get(name) == wanted)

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
        if not entry["erpnext"]:
            yield f"4/5 company defaults of {site}: ERPNext is not installed; nothing to read"
        elif company is None:
            yield f"4/5 company defaults of {site}: ERPNext is installed, but the defaults were not read"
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


def main(argv=None):
    root = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--project", required=True, help="compose project, for example atonota-<environment>")
    root.add_argument("--docker", default="docker",
                      help='docker command, for example "docker --context colima-factory"')
    arguments = root.parse_args(argv)
    try:
        report = run_trial(Docker(shlex.split(arguments.docker)), arguments.project)
    except TrialError as error:
        print(f"turkey-defaults: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        # The docker command itself did not start, so no site was read.
        print(f"turkey-defaults: the docker command did not start ({type(error).__name__})", file=sys.stderr)
        return 2
    print("\n".join(lines(report)))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
