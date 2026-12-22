#!/usr/bin/env python3
"""Live trial of G-49: a backup is encrypted and opens only with the key of its site (AJA-6576).

The trial runs on the server of an environment (decision of AJA-6558). It takes one backup of
every site into a folder of its own, reads that backup and removes it. It turns no switch on and
writes no key. Frappe itself writes a backup key into site_config.json when a site with the
switch on has none. The same steps run against the live-like local environment
(deploy/parity/README.md).

Usage:
  backup_encryption.py --project atonota-<environment>
  backup_encryption.py --project fs-parity --docker "docker --context colima-factory"

Steps:
  1. Find the running tenant-web container of the compose project. GnuPG must be in it.
  2. Read the switch of every site: System Settings "encrypt_backup" must be on.
  3. Take a backup with files of every site, with the options of remote/backup, into
     sites/deploy-backups/trial-<random>/<site>.
  4. Read the backup. Each of the three parts (database, public files, private files) must be an
     OpenPGP message that is encrypted with a passphrase. It must open with
     backup_encryption_key of its site and hold a database dump or a tar archive. It must not
     open with a new key, nor with the key of the site after one character is changed.
     No other file of the backup may hold a secret of the site. The key must be a Fernet key
     that does not begin with "-", in the closed site_config.json of its site only.
  5. Remove the folder of step 3.

The file name of a part proves nothing: Frappe keeps a plain file under its "-enc" name when
gpg fails, and still says that the backup succeeded. The trial reads the files.

The trial prints names and places, never a key. It ends with PASS (exit 0) or FAIL (exit 1).
Python 3.9+, standard library only.
"""

import argparse
import json
import secrets
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from secret_files import BENCH_PYTHON, NAME_RULE, SHORTEST, Docker, TrialError, containers  # noqa: E402

BENCH = "/home/frappe/frappe-bench"
# remote/backup takes the backup of a site with these options (deploy/tests/test_live_backup_encryption.py
# keeps the two in step). Frappe copies site_config.json, with the backup key and every other
# secret of the site, beside each backup. The null device as its place keeps that copy from
# being written at all.
BACKUP_OPTIONS = ["--with-files", "--backup-path-conf", "/dev/null"]
# Folder of the trial inside the sites folder, beside the folders remote/backup makes.
TRIAL_FOLDER = "deploy-backups/trial-"
PARTS = ("database", "private", "public")
HOLDS = {"database": "a database dump", "private": "a tar archive", "public": "a tar archive"}

# Runs inside tenant-web with the bench Python. It reads the switch of every site.
SWITCH_PROBE = r"""
import json, os, shutil, sys
sites_folder = os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites")
os.chdir(sites_folder)
import frappe
report = {"gpg": shutil.which("gpg") is not None, "sites": {}}
for site in sorted(name for name in os.listdir(".") if os.path.isfile(os.path.join(name, "site_config.json"))):
    frappe.init(site)
    frappe.connect()
    try:
        switch = int(frappe.db.get_single_value("System Settings", "encrypt_backup") or 0)
        report["sites"][site] = {"switch": switch, "key_before": bool(frappe.conf.get("backup_encryption_key"))}
    finally:
        frappe.destroy()
print("\n" + json.dumps(report))
"""

# Runs inside tenant-web with the bench Python and the standard library only; the task comes in
# on stdin as JSON. It reads the backup folders, opens each part with gpg and removes the folder
# of the trial. The key goes to gpg on its standard input. Opened data goes through memory and
# is never written to a file. The report holds names and numbers, no key.
VERIFY_PROBE = r"""
import base64, binascii, hashlib, json, os, re, shutil, stat, subprocess, sys, tempfile, zlib
task = json.load(sys.stdin)
sites_folder = os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites")
name_rule = re.compile(task["name_rule"], re.I)
part_rules = (("database", r"-database(-enc)?\.sql\.gz$"), ("private", r"-private-files(-enc)?\.tar$"),
              ("public", r"-files(-enc)?\.tar$"))
failures = {"BADMDC", "DECRYPTION_FAILED", "ERROR", "FAILURE", "NODATA", "UNEXPECTED"}

def valid_key(text):
    # The form Fernet.generate_key() writes: 32 random bytes in URL-safe base64.
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}=", text):
        return False
    try:
        return len(base64.urlsafe_b64decode(text)) == 32
    except (binascii.Error, ValueError):
        return False

def mode_of(path):
    return oct(stat.S_IMODE(os.stat(path).st_mode))

def first_packet(path):
    # Tag of the first OpenPGP packet; 3 is a session key that is encrypted with a passphrase.
    with open(path, "rb") as stream:
        first = stream.read(1)
    if not first or not first[0] & 0x80:
        return None
    return first[0] & 0x3F if first[0] & 0x40 else (first[0] >> 2) & 0x0F

class Search:
    # Looks for texts in a stream of blocks; a text may lie across two blocks.
    def __init__(self, needles):
        self.needles = {name: text.encode() for name, text in needles.items()}
        self.keep = max([len(text) for text in self.needles.values()] + [1])
        self.tail, self.found = b"", set()

    def feed(self, block):
        window = self.tail + block
        self.found |= {name for name, text in self.needles.items() if text in window}
        self.tail = window[-self.keep:]

def held_in(path, needles):
    search = Search(needles)
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1 << 20)
            if not block:
                return sorted(search.found)
            search.feed(block)

def open_with(path, key, part, marks):
    # The opened data of a database part is a gzip stream; the search reads the SQL text in it.
    needles = dict(marks)
    if part == "database":
        needles["CREATE TABLE"] = "CREATE TABLE"
    search, unpack, broken, head, size = Search(needles), None, False, b"", 0
    if part == "database":
        unpack = zlib.decompressobj(zlib.MAX_WBITS | 16)
    with tempfile.TemporaryDirectory(prefix="trial-gpg-") as home:
        status = os.path.join(home, "status")
        command = ["gpg", "--no-options", "--no-autostart", "--homedir", home, "--batch", "--no-tty",
                   "--no-symkey-cache", "--pinentry-mode", "loopback", "--passphrase-fd", "0",
                   "--status-file", status, "--output", "-", "--decrypt", path]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        process.stdin.write(key.encode() + b"\n")
        process.stdin.close()
        while True:
            block = process.stdout.read(1 << 20)
            if not block:
                break
            size += len(block)
            if unpack is not None:
                # Frappe writes the dump as several gzip members, one after the other.
                packed, block = block, b""
                try:
                    while packed:
                        block += unpack.decompress(packed)
                        packed = unpack.unused_data if unpack.eof else b""
                        if unpack.eof:
                            unpack = zlib.decompressobj(zlib.MAX_WBITS | 16)
                except zlib.error:
                    unpack, broken = None, True
            head = (head + block)[:512]
            search.feed(block)
        code = process.wait()
        events = set()
        if os.path.isfile(status):
            with open(status, encoding="utf-8", errors="replace") as stream:
                events = {line.split()[1] for line in stream if line.startswith("[GNUPG:] ") and len(line.split()) > 1}
    opened = code == 0 and {"DECRYPTION_OKAY", "GOODMDC"} <= events and not events & failures
    form = "CREATE TABLE" in search.found if part == "database" else head[257:262] == b"ustar"
    return {"opened": opened, "bytes": size, "form": bool(opened and form and not broken),
            "marks": sorted(search.found - {"CREATE TABLE"})}

common, digests, report = {}, {}, {"sites": {}}
if os.path.isfile(os.path.join(sites_folder, "common_site_config.json")):
    with open(os.path.join(sites_folder, "common_site_config.json"), encoding="utf-8") as stream:
        common = json.load(stream)
for site, folder in sorted(task["folders"].items()):
    config = os.path.join(sites_folder, site, "site_config.json")
    with open(config, encoding="utf-8") as stream:
        held = json.load(stream)
    key = held.get("backup_encryption_key")
    site_secrets = {name: text for name, text in held.items()
                    if isinstance(text, str) and len(text) >= task["shortest"] and name_rule.search(name)}
    entry = {"key": {"present": bool(key), "valid": valid_key(key), "dash": isinstance(key, str) and key.startswith("-"),
                     "mode": mode_of(config), "common": "backup_encryption_key" in common, "shared": []},
             "parts": {}, "others": []}
    if isinstance(key, str) and key:
        digests[site] = hashlib.sha256(key.encode()).hexdigest()
    marks = {text: text for text in task["marks"].values()}
    for name in sorted(os.listdir(folder) if os.path.isdir(folder) else []):
        path = os.path.join(folder, name)
        part = next((part for part, rule in part_rules if re.search(rule, name)), None)
        if part is None:
            entry["others"].append({"file": name, "mode": mode_of(path), "holds": held_in(path, site_secrets)})
            continue
        own = {task["marks"][part]: task["marks"][part]} if part in task["marks"] else {}
        checked = {"file": name, "bytes": os.path.getsize(path), "encrypted": first_packet(path) == 3,
                   "plain": held_in(path, marks), "opened": False, "form": False, "marks": [], "wrong": []}
        if checked["encrypted"] and valid_key(key):
            tried = open_with(path, key, part, own)
            checked.update({name: tried[name] for name in ("opened", "form", "marks")})
            changed = ("A" if key[0] != "A" else "B") + key[1:]
            for label, wrong in (("a new key", base64.urlsafe_b64encode(os.urandom(32)).decode()),
                                 ("the key with one changed character", changed)):
                tried = open_with(path, wrong, part, {})
                checked["wrong"].append({"key": label, "opened": tried["opened"], "bytes": tried["bytes"]})
        entry["parts"][part] = checked
    report["sites"][site] = entry
for site, entry in report["sites"].items():
    entry["key"]["shared"] = sorted(other for other in digests if other != site and digests[other] == digests.get(site))
# Only the folder of this trial is removed.
root = os.path.normpath(task["remove"])
allowed = os.path.join(os.path.realpath(sites_folder), task["trial_folder"])
if os.path.realpath(root).startswith(allowed) and os.path.isdir(root):
    shutil.rmtree(root)
report["left"] = os.path.exists(root)
print("\n" + json.dumps(report))
"""


def probe(docker, container, code, task):
    """Run code with the bench Python of a container; its report is the last line it prints."""
    output = docker.run("exec", "-i", container, BENCH_PYTHON, "-I", "-c", code, text_input=json.dumps(task)).stdout
    return json.loads(output.strip().splitlines()[-1])


def backup_command(site, folder):
    return ["bench", "--site", site, "backup", *BACKUP_OPTIONS, "--backup-path", folder]


def findings_of(report):
    """What keeps the backup of a site from being encrypted with a key of its own."""
    findings = []

    def add(kind, site, what):
        findings.append({"kind": kind, "site": site, "what": what})

    if not report["gpg"]:
        add("no gpg", "-", "the tenant-web container has no gpg program")
    for site, entry in sorted(report["sites"].items()):
        key = entry["key"]
        if not entry["switch"]:
            add("switch off", site, "System Settings encrypt_backup is off")
        if entry["backup"] != "finished":
            add("backup failed", site, "bench backup did not finish")
        if not key["present"]:
            add("no key", site, "site_config.json holds no backup_encryption_key")
        elif not key["valid"]:
            add("malformed key", site, "backup_encryption_key is not a Fernet key")
        elif key["dash"]:
            add("key begins with -", site, "gpg reads a backup_encryption_key that begins with - as an option")
        if key["mode"] != "0o600":
            add("open key file", site, f"site_config.json has mode {key['mode']}")
        if key["common"]:
            add("key in common file", site, "common_site_config.json holds a backup_encryption_key")
        if key["shared"]:
            add("shared key", site, f"the same key opens the backup of {', '.join(key['shared'])}")
        for part in PARTS:
            checked = entry["parts"].get(part)
            if checked is None:
                add("missing part", site, f"{part} part is not in the backup")
                continue
            name = checked["file"]
            if not checked["encrypted"]:
                add("plain backup", site, f"{part} part {name} is not encrypted")
                continue
            if checked["plain"]:
                add("plain text", site, f"{part} part {name} shows known text of the site")
            if not checked["opened"]:
                add("not opened", site, f"{part} part {name} does not open with the key of the site")
            elif not checked["form"]:
                add("wrong content", site, f"{part} part {name} opens but holds no {HOLDS[part].split(' ', 1)[1]}")
            if report["marks"] and report["marks"].get(part) not in checked["marks"] and checked["opened"]:
                add("wrong content", site, f"{part} part {name} opens without the known text of the site")
            for tried in checked["wrong"]:
                if tried["opened"] or tried["bytes"]:
                    add("opened with a wrong key", site, f"{part} part {name} gave data to {tried['key']}")
            if key["valid"] and len(checked["wrong"]) < 2:
                add("not opened", site, f"{part} part {name} was not tried with wrong keys")
        for other in entry["others"]:
            if other["holds"]:
                add("secret beside the backup", site,
                    f"{other['file']} (mode {other['mode']}) holds {len(other['holds'])} secrets in plain text")
    if report["left"]:
        add("files left", "-", "the folder of the trial could not be removed")
    return findings


def run_trial(docker, project, marks=None):
    """Run the five steps and return the report. The report holds names and places, no key.

    marks is for tests: known text of each part ({"database": ..., "private": ..., "public": ...}).
    The text must be unreadable in the stored file and readable in the opened part.
    """
    web = containers(docker, project)["tenant-web"]["id"]
    state = probe(docker, web, SWITCH_PROBE, {})
    if not state["sites"]:
        raise TrialError("the tenant bench has no site")
    root = f"{BENCH}/sites/{TRIAL_FOLDER}{secrets.token_hex(8)}"
    folders = {site: f"{root}/{site}" for site in state["sites"]}
    verified = None
    try:
        docker.run("exec", web, "install", "-d", "-m", "0700", root)
        for site, folder in folders.items():
            try:
                docker.run("exec", web, *backup_command(site, folder))
                state["sites"][site]["backup"] = "finished"
            except TrialError:
                state["sites"][site]["backup"] = "failed"
        verified = probe(docker, web, VERIFY_PROBE, {
            "name_rule": NAME_RULE, "shortest": SHORTEST, "folders": folders, "marks": marks or {},
            "remove": root, "trial_folder": TRIAL_FOLDER})
    finally:
        if verified is None:
            docker.run("exec", web, "rm", "-rf", "--", root)
    report = {"project": project, "gpg": state["gpg"], "marks": marks or {}, "left": verified["left"], "sites": {}}
    for site, entry in state["sites"].items():
        report["sites"][site] = {**entry, **verified["sites"][site]}
    report["findings"] = findings_of(report)
    del report["marks"]
    return report


def lines(report):
    """The report as text for the trial record."""

    def word(state):
        return "yes" if state else "no"

    yield "G-49 live trial: a backup is encrypted and opens only with the key of its site"
    yield f"project: {report['project']}; sites: {', '.join(sorted(report['sites']))}"
    yield f"1/5 container: tenant-web is running; gpg program: {word(report['gpg'])}"
    for site, entry in sorted(report["sites"].items()):
        key = entry["key"]
        yield (f"2/5 switch of {site}: System Settings encrypt_backup is {'on' if entry['switch'] else 'off'}; "
               f"backup key before the trial: {word(entry['key_before'])}")
        yield f"3/5 backup of {site}: bench backup {' '.join(BACKUP_OPTIONS)} {entry['backup']}"
        for part in PARTS:
            checked = entry["parts"].get(part)
            if checked is None:
                yield f"4/5 {part} part of {site}: not in the backup"
                continue
            refused = sum(1 for tried in checked["wrong"] if not tried["opened"] and not tried["bytes"])
            yield (f"4/5 {part} part of {site}: {checked['file']} ({checked['bytes']} bytes); "
                   f"encrypted: {word(checked['encrypted'])}; opens with the key of the site: {word(checked['opened'])}; "
                   f"holds {HOLDS[part]}: {word(checked['form'])}; "
                   f"wrong keys refused: {refused} of {len(checked['wrong'])}")
        for other in entry["others"]:
            yield (f"      other file {other['file']} (mode {other['mode']}): "
                   f"{len(other['holds'])} secrets in plain text")
        yield (f"      key of {site}: in site_config.json: {word(key['present'])}; Fernet key: {word(key['valid'])}; "
               f"begins with -: {word(key['dash'])}; file mode {key['mode']}; "
               f"in common_site_config.json: {word(key['common'])}; shared with another site: {word(key['shared'])}")
    yield f"5/5 clean-up: the folder of the trial is {'still there' if report['left'] else 'removed'}"
    for finding in report["findings"]:
        yield f"FINDING {finding['kind']}: {finding['site']}: {finding['what']}"
    yield f"findings: {len(report['findings'])}"
    yield "FAIL" if report["findings"] else "PASS"


def main(argv=None):
    root = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--project", required=True, help="compose project, for example atonota-<environment>")
    root.add_argument("--docker", default="docker", help='docker command, for example "docker --context colima-factory"')
    arguments = root.parse_args(argv)
    try:
        report = run_trial(Docker(shlex.split(arguments.docker)), arguments.project)
    except TrialError as error:
        print(f"backup-encryption: {error}", file=sys.stderr)
        return 2
    print("\n".join(lines(report)))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
