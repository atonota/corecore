#!/usr/bin/env python3
"""Live trial of G-112: a secret stays in its own file (AJA-6575, decision of AJA-6558).

The trial runs on the server of an environment. It reads and asks; it changes
no setting. It writes only two refused sign-in attempts with made-up words into the site.
The same steps run against the live-like local environment (deploy/parity/README.md).

Usage:
  secret_files.py --project atonota-<environment> --secret-folder /etc/atonota/<environment>
  secret_files.py --project fs-parity --secret-folder deploy/parity/.state --docker "docker --context colima-factory"

Steps:
  1. Find the running containers of the compose project.
  2. Read the secret files of the folder. Each file must be closed to other accounts (mode 0600).
  3. Ask every site for a sign-in with a made-up password and a made-up token. Both are
     secrets from then on. Ask for the files of the site over HTTP; none may be served.
  4. Read the files of every tenant container: sites, logs, home, temporary and shared memory
     folders. A secret may be only in its own file: site_config.json of its site, closed to others.
     Only two whole paths are left out: the code and the Python of the bench (SKIPPED_FOLDERS).
     A folder name alone leaves nothing out; the record names each folder that was not read.
     A link opens its target to the search, also inside those two paths: sites/assets/<app> is
     a link to the public folder of an app, and the site serves that folder to anybody.
     A file that the bench account cannot read counts as a finding when the account can write
     its folder. A folder that the account cannot read counts as a finding when the account can
     write the folder above it; the record names every folder that was closed.
  5. Read the arguments and the environment of the running programs of those containers.
  6. Read the output and the configuration of every container of the project.

The trial prints names and places, never a secret. It ends with PASS (exit 0) or FAIL (exit 1).
Python 3.9+, standard library only.
"""

import argparse
import json
import re
import secrets
import shlex
import stat
import subprocess
import sys
import urllib.parse
from pathlib import Path

# A key with one of these words holds a secret. site_config.json and the env files use them.
# The X sign-in key is the one secret whose name ends in "client_id" (keycloak.production.env.example).
NAME_RULE = r"password|passwd|secret|token|hmac|credential|(^|_)key($|_)|_x_client_id$"
# A shorter text would also match ordinary words of a log.
SHORTEST = 8
# Folders of a tenant container that the trial reads; it writes nothing into them.
# /dev/shm is memory that every account can write (QA of AJA-6575, AJA-6761).
SEARCHED_FOLDERS = ["/home/frappe", "/tmp", "/var/tmp", "/var/log", "/run", "/dev/shm"]
# Whole paths the search leaves out: the application code and the Python of the bench. Both come
# with the image. A folder with the same name anywhere else is read (QA of AJA-6575: a secret
# under sites/<site>/public/files/assets was served to anybody while the trial said PASS).
SKIPPED_FOLDERS = ["/home/frappe/frappe-bench/apps", "/home/frappe/frappe-bench/env"]
BENCH_PYTHON = "/home/frappe/frappe-bench/env/bin/python"
# Files of a site that a browser must never get.
CLOSED_PATHS = [
    "/site_config.json", "/private/site_config.json", "/logs/database.log", "/private/backups/",
    "/files/..%2fsite_config.json", "/files/../site_config.json", "/private/files/",
]

# Runs inside a tenant container with the bench Python; the task comes in on stdin as JSON.
# It prints one JSON report. Secrets of the site go back to the caller, who never prints them.
FILE_PROBE = r"""
import json, os, re, stat, sys, urllib.parse
task = json.load(sys.stdin)
bench = "/home/frappe/frappe-bench"
sites_folder = os.environ.get("ATONOTA_SITES_PATH", bench + "/sites")
name_rule = re.compile(task["name_rule"], re.I)
# Whole paths only. A folder name alone must never keep a file from the search.
skipped_paths = {os.path.normpath(path) for path in task.get("skipped", [])}
homes, findings, site_secrets, short, needles = [], [], {}, [], []

def forms(text):
    return sorted({text.encode(), urllib.parse.quote(text, safe="").encode(), json.dumps(text)[1:-1].encode()})

def mode_of(path):
    return oct(stat.S_IMODE(os.stat(path).st_mode))

configs = [("common", sites_folder + "/common_site_config.json")]
sites = sorted(name for name in os.listdir(sites_folder)
               if os.path.isfile(os.path.join(sites_folder, name, "site_config.json")))
configs += [(site, os.path.join(sites_folder, site, "site_config.json")) for site in sites]
for label, path in configs:
    if not os.path.isfile(path):
        continue
    with open(path, encoding="utf-8") as stream:
        held = json.load(stream)
    names = sorted(key for key, text in held.items() if isinstance(text, str) and text and name_rule.search(key))
    if names:
        homes.append({"path": path, "mode": mode_of(path), "secrets": names})
    for key in names:
        if len(held[key]) < task["shortest"]:
            short.append(f"{label}:{key}")
            continue
        site_secrets[f"{label}:{key}"] = held[key]
        needles.append((f"{label}:{key}", forms(held[key]), path))
for name, text in task["secrets"].items():
    needles.append((name, forms(text), None))
keep = max([len(form) for _, found_forms, _ in needles for form in found_forms] or [1])

def held_in(path):
    found, tail = set(), b""
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1 << 20)
            if not block:
                return found
            window = tail + block
            for name, found_forms, _ in needles:
                if name not in found and any(form in window for form in found_forms):
                    found.add(name)
            tail = window[-keep:]

def inside(path, folders):
    return any(path == folder or path.startswith(folder.rstrip("/") + "/") for folder in folders)

# The walk does not enter a link. A link to a place outside the searched folders would hide that
# place, so its target joins the roots. That holds for a target inside a left-out path too: the
# site serves apps/<app>/<app>/public through the link sites/assets/<app> (AJA-6761).
# The kernel folders hold no file of the site; /dev/shm is a root of its own.
kernel = ["/proc", "/sys", "/dev"]
files, unreadable, logs, skipped, closed = 0, [], [], [], []
roots = [os.path.realpath(root) for root in task["roots"]]
# Targets of links inside a left-out path; the walk reads them although it leaves the path out.
opened = []

def walked(target):
    return inside(target, opened) or (inside(target, roots) and not inside(target, skipped_paths))

def closed_folder(error):
    # A folder of the image that the bench account can neither read nor replace is no place for
    # a secret of this site. A closed folder in a folder it can write is. A missing root is neither.
    if not isinstance(error, PermissionError):
        return
    path = error.filename
    closed.append(path)
    if os.access(os.path.dirname(path), os.W_OK):
        try:
            mode = mode_of(path)
        except OSError:
            mode = ""
        findings.append({"kind": "unreadable folder", "name": "-", "where": path, "mode": mode})

for root in roots:
    for folder, folders, names in os.walk(root, onerror=closed_folder):
        left_out = [name for name in folders if os.path.normpath(os.path.join(folder, name)) in skipped_paths]
        skipped += [os.path.normpath(os.path.join(folder, name)) for name in left_out]
        folders[:] = [name for name in folders if name not in left_out]
        for name in folders + names:
            path = os.path.join(folder, name)
            if os.path.islink(path):
                target = os.path.realpath(path)
                if os.path.isdir(target) and not walked(target) and not inside(target, kernel):
                    roots.append(target)
                    if inside(target, skipped_paths):
                        opened.append(target)
        for name in names:
            path = os.path.join(folder, name)
            try:
                if os.path.islink(path):
                    # A link to a file that the walk reads at its own place is not read twice.
                    target = os.path.realpath(path)
                    if walked(target) or inside(target, kernel):
                        continue
                if not stat.S_ISREG(os.stat(path).st_mode):
                    continue
                found = held_in(path)
            except OSError:
                # A file of the image that the bench account can neither read nor replace is no
                # place for a secret of this site. A closed file in a folder it can write is.
                unreadable.append(path)
                if os.access(folder, os.W_OK):
                    findings.append({"kind": "unreadable file", "name": "-", "where": path, "mode": ""})
                continue
            files += 1
            if re.search(r"\.log(\.\d+)?$", name):
                logs.append(path)
            homes_of = {name: home for name, _, home in needles}
            for secret in sorted(found):
                if homes_of[secret] != path:
                    findings.append({"kind": "file", "name": secret, "where": path, "mode": mode_of(path)})
for home in homes:
    if home["mode"] != "0o600":
        findings.append({"kind": "open secret file", "name": ",".join(home["secrets"]),
                         "where": home["path"], "mode": home["mode"]})

programs = 0
for entry in sorted(os.listdir("/proc") if os.path.isdir("/proc") else []):
    if not entry.isdigit() or int(entry) == os.getpid():
        continue
    # Without this line a program with a closed cmdline would carry the name of the one before it.
    command = "unnamed program"
    for part in ("cmdline", "environ"):
        try:
            with open(f"/proc/{entry}/{part}", "rb") as stream:
                text = stream.read()
        except OSError:
            continue
        if part == "cmdline":
            programs += 1
            command = text.split(b"\0")[0].decode("utf-8", "replace")
        for name, found_forms, _ in needles:
            if any(form in text for form in found_forms):
                findings.append({"kind": "program " + ("arguments" if part == "cmdline" else "environment"),
                                 "name": name, "where": f"{command} (pid {entry})", "mode": ""})
print(json.dumps({"sites": sites, "homes": homes, "findings": findings, "site_secrets": site_secrets,
                  "short": short, "files": files, "unreadable": len(unreadable), "logs": sorted(logs),
                  "processes": programs, "skipped": sorted(skipped), "closed": sorted(closed)}))
"""

# Runs inside tenant-frontend; asks the web server of the container as a browser behind the edge would.
HTTP_PROBE = r"""
import http.client, json, os, re, sys, urllib.parse
task = json.load(sys.stdin)
sites_folder = os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites")
name_rule = re.compile(task["name_rule"], re.I)

def ask(site, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=30)
    sent = {"Host": site, "X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https", **(headers or {})}
    if body is not None:
        body = urllib.parse.urlencode(body)
        sent["Content-Type"] = "application/x-www-form-urlencoded"
    connection.request(method, path, body=body, headers=sent)
    reply = connection.getresponse()
    answer = reply.status, reply.read()
    connection.close()
    return answer

def message(body):
    try:
        return json.loads(body).get("message")
    except (ValueError, AttributeError):
        return None

report = {}
for site in task["sites"]:
    with open(os.path.join(sites_folder, site, "site_config.json"), encoding="utf-8") as stream:
        held = json.load(stream)
    texts = [text.encode() for key, text in held.items()
             if isinstance(text, str) and len(text) >= task["shortest"] and name_rule.search(key)]
    entry = {}
    if task.get("sign_in"):
        status, body = ask(site, "POST", "/api/method/login",
                           {"usr": task["sign_in"]["user"], "pwd": task["sign_in"]["password"]})
        entry["sign_in"] = [status, message(body)]
    status, _ = ask(site, "POST", "/api/method/login", {"usr": "Administrator", "pwd": task["canary_password"]})
    entry["refused_sign_in"] = status
    status, _ = ask(site, "GET", "/api/method/frappe.auth.get_logged_user",
                    headers={"Authorization": "token trial:" + task["canary_token"]})
    entry["refused_header"] = status
    entry["served"] = []
    for path in task["paths"]:
        status, body = ask(site, "GET", path)
        entry["served"].append({"path": path, "status": status, "leaks": any(text in body for text in texts)})
    report[site] = entry
print(json.dumps(report))
"""


class TrialError(RuntimeError):
    """The trial cannot run; the message says why."""


class Docker:
    """Runs docker with argument lists and no shell."""

    def __init__(self, command=("docker",)):
        self.command = list(command)

    def run(self, *arguments, text_input=None):
        finished = subprocess.run([*self.command, *arguments], capture_output=True, text=True,
                                  input=text_input, check=False, errors="replace")
        if finished.returncode != 0:
            raise TrialError(f"docker {' '.join(arguments[:2])} failed: {finished.stderr.strip()[-400:]}")
        return finished

    def run_bytes(self, *arguments, bytes_input):
        """Run docker and return the bytes that it printed: no line end and no byte is changed."""
        finished = subprocess.run([*self.command, *arguments], capture_output=True, input=bytes_input,
                                  check=False)
        if finished.returncode != 0:
            complaint = finished.stderr.decode("utf-8", "replace").strip()[-400:]
            raise TrialError(f"docker {' '.join(arguments[:2])} failed: {complaint}")
        return finished.stdout

    def python(self, container, code, task):
        """Run code with the bench Python of a container; the task goes in on stdin, not as an argument."""
        return json.loads(self.run("exec", "-i", container, BENCH_PYTHON, "-I", "-c", code,
                                   text_input=json.dumps(task)).stdout)


def is_secret_name(name):
    return re.search(NAME_RULE, name, re.I) is not None


def forms(text):
    """The ways one secret may be written into a file: plain, in a URL and in JSON."""
    return sorted({text, urllib.parse.quote(text, safe=""), json.dumps(text)[1:-1]})


def held_in(text, known):
    """Names of the secrets that the text holds."""
    return sorted(name for name, secret in known.items() if any(form in text for form in forms(secret)))


def read_env(path):
    pairs = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, text = line.partition("=")
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1]
        pairs[key.strip()] = text
    return pairs


def read_secret_folder(folder):
    """Secrets of the env files of one environment, the state of each file, and the too short ones."""
    folder = Path(folder)
    if not folder.is_dir():
        raise TrialError(f"the secret folder {folder} does not exist")
    known, files, short, findings = {}, [], [], []
    for path in sorted(folder.glob("*.env")):
        mode = oct(stat.S_IMODE(path.stat().st_mode))
        names = []
        for key, text in read_env(path).items():
            if not is_secret_name(key) or not text or re.fullmatch(r"<[^<>]*>", text):
                continue
            if len(text) < SHORTEST:
                short.append(f"{path.name}:{key}")
                continue
            names.append(key)
            known[f"{path.name}:{key}"] = text
        files.append({"name": path.name, "mode": mode, "secrets": names})
        if mode != "0o600":
            findings.append({"kind": "open secret file", "name": ",".join(names) or "-",
                             "where": str(path), "mode": mode})
    if not files:
        raise TrialError(f"the secret folder {folder} holds no .env file")
    return known, files, short, findings


def containers(docker, project):
    """Running containers of the compose project: {service: {"id": ..., "image": ...}}."""
    listed = docker.run("ps", "--filter", f"label=com.docker.compose.project={project}", "--format",
                        '{{.ID}} {{.Label "com.docker.compose.service"}}').stdout.split("\n")
    found = {}
    for line in filter(None, listed):
        identifier, service = line.split()
        image = docker.run("inspect", "--format", "{{.Image}}", identifier).stdout.strip()
        found[service] = {"id": identifier, "image": image}
    if "tenant-web" not in found or "tenant-frontend" not in found:
        raise TrialError(f"the project {project} runs no tenant-web and tenant-frontend container")
    return found


def configuration_findings(service, inspected, env_secrets, other_secrets):
    """A secret may be in the configuration only as the variable of its own env file."""
    config = inspected["Config"]
    findings = []
    for entry in config.get("Env") or []:
        key = entry.partition("=")[0]
        for name in held_in(entry, {**env_secrets, **other_secrets}):
            stem, _, variable = name.partition(".env:")
            own = name in env_secrets and variable == key and (service == stem or service.startswith(stem + "-"))
            if not own:
                findings.append({"kind": "container environment", "name": name,
                                 "where": f"{service}: variable {key}", "mode": ""})
    rest = json.dumps([config.get("Cmd"), config.get("Entrypoint"), config.get("Labels"),
                       inspected.get("Args"), inspected.get("Path")])
    for name in held_in(rest, {**env_secrets, **other_secrets}):
        findings.append({"kind": "container configuration", "name": name,
                         "where": f"{service}: command or labels", "mode": ""})
    return findings


def run_trial(docker, project, secret_folder, sign_in=None):
    """Run the six steps and return the report. The report holds names and places, no secret."""
    running = containers(docker, project)
    env_secrets, secret_files, short, findings = read_secret_folder(secret_folder)
    canaries = {"canary:sign-in": "Pw-" + secrets.token_urlsafe(24), "canary:api-header": secrets.token_urlsafe(24)}
    web = running["tenant-web"]
    tenant = sorted(service for service, entry in running.items() if entry["image"] == web["image"])

    first = docker.python(web["id"], FILE_PROBE, {
        "name_rule": NAME_RULE, "shortest": SHORTEST, "secrets": {}, "roots": []})
    sites = first["sites"]
    if not sites:
        raise TrialError("the tenant bench has no site")
    requests = docker.python(running["tenant-frontend"]["id"], HTTP_PROBE, {
        "name_rule": NAME_RULE, "shortest": SHORTEST, "sites": sites, "paths": CLOSED_PATHS,
        "sign_in": sign_in, "canary_password": canaries["canary:sign-in"],
        "canary_token": canaries["canary:api-header"]})
    for site, entry in requests.items():
        for served in entry["served"]:
            if served["status"] == 200 or served["leaks"]:
                findings.append({"kind": "served file", "name": "-", "mode": "",
                                 "where": f"{site}{served['path']} answered {served['status']}"})

    outside = {**env_secrets, **canaries}
    file_checks, homes, site_secrets = {}, [], {}
    for service in tenant:
        probe = docker.python(running[service]["id"], FILE_PROBE, {
            "name_rule": NAME_RULE, "shortest": SHORTEST, "secrets": outside,
            "roots": SEARCHED_FOLDERS, "skipped": SKIPPED_FOLDERS})
        site_secrets.update(probe.pop("site_secrets"))
        short += [name for name in probe.pop("short") if name not in short]
        homes = probe.pop("homes")
        for finding in probe.pop("findings"):
            finding["where"] = f"{service}:{finding['where']}"
            if finding not in findings:
                findings.append(finding)
        file_checks[service] = probe

    others = {**site_secrets, **canaries}
    checked = {}
    for service, entry in sorted(running.items()):
        output = docker.run("logs", entry["id"])
        text = output.stdout + output.stderr
        for name in held_in(text, {**env_secrets, **others}):
            findings.append({"kind": "container output", "name": name, "where": service, "mode": ""})
        inspected = json.loads(docker.run("inspect", entry["id"]).stdout)[0]
        findings += configuration_findings(service, inspected, env_secrets, others)
        checked[service] = {"log_lines": text.count("\n")}

    return {
        "project": project, "sites": sites, "containers": checked, "file_checks": file_checks,
        "secret_files": secret_files, "homes": homes, "requests": requests, "short": sorted(short),
        "secrets": sorted([*env_secrets, *site_secrets, *canaries]), "findings": findings,
    }


def lines(report):
    """The report as text for the trial record."""
    checks = report["file_checks"]
    yield "G-112 live trial: a secret stays in its own file"
    yield f"project: {report['project']}; sites: {', '.join(report['sites'])}"
    yield f"1/6 containers: {len(report['containers'])} running ({', '.join(sorted(report['containers']))})"
    yield (f"2/6 secret files: {len(report['secret_files'])} files, modes "
           f"{sorted({entry['mode'] for entry in report['secret_files']})}; "
           f"{len(report['secrets'])} secrets known by name")
    for name in report["secrets"]:
        yield f"      secret {name}"
    for site, entry in sorted(report["requests"].items()):
        closed = ", ".join(f"{served['path']} {served['status']}" for served in entry["served"])
        yield (f"3/6 requests to {site}: made-up password {entry['refused_sign_in']}, "
               f"made-up token {entry['refused_header']}; closed paths: {closed}")
    yield (f"4/6 container files: {sum(check['files'] for check in checks.values())} files read in "
           f"{len(checks)} containers ({', '.join(sorted(checks))}); "
           f"{sum(check['unreadable'] for check in checks.values())} files of the image are closed "
           f"to the bench account and lie in folders it cannot write")
    for home in report["homes"]:
        yield f"      own file {home['path']} mode {home['mode']} holds {len(home['secrets'])} secrets"
    for path in sorted({path for check in checks.values() for path in check["skipped"]}):
        yield f"      not read {path}"
    for path in sorted({path for check in checks.values() for path in check["closed"]}):
        yield f"      closed to the bench account {path}"
    for path in sorted({path for check in checks.values() for path in check["logs"]}):
        yield f"      log read {path}"
    yield f"5/6 programs: {sum(check['processes'] for check in checks.values())} running programs read"
    yield (f"6/6 container output and configuration: "
           f"{sum(entry['log_lines'] for entry in report['containers'].values())} lines in "
           f"{len(report['containers'])} containers")
    for name in report["short"]:
        yield f"NOT SEARCHED (shorter than {SHORTEST} characters): {name}"
    for finding in report["findings"]:
        mode = f" (mode {finding['mode']})" if finding["mode"] else ""
        yield f"FINDING {finding['kind']}: secret {finding['name']} in {finding['where']}{mode}"
    yield f"findings: {len(report['findings'])}"
    yield "FAIL" if report["findings"] else "PASS"


def main(argv=None):
    root = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--project", required=True, help="compose project, for example atonota-<environment>")
    root.add_argument("--secret-folder", required=True, help="folder of the env files, for example /etc/atonota/<environment>")
    root.add_argument("--docker", default="docker", help='docker command, for example "docker --context colima-factory"')
    arguments = root.parse_args(argv)
    try:
        report = run_trial(Docker(shlex.split(arguments.docker)), arguments.project, arguments.secret_folder)
    except TrialError as error:
        print(f"secret-files: {error}", file=sys.stderr)
        return 2
    print("\n".join(lines(report)))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
