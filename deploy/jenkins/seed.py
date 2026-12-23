# SPDX-License-Identifier: MIT
"""Seed job of the operations folder (AJA-7351, plan AJA-6767 sections 6, 7 and 14).

The seed job reads commands.yaml of one main commit and does three things:
  - it plans one Jenkins job for each command and each environment the command names
  - it publishes the list as JSON, because the bot reads no YAML
  - it records the commit, and every planned job reads its job file from that commit

So a change merged to main does nothing until the owner runs the seed job again.

Rules of the plan:
  - every job stays under corecore-ops/, and no job can take the place of the seed job
  - a broken list is not planned (command_list.check_command_list)
  - the commit is a full commit id, never a branch name
  - the job file of a command is deploy/jenkins/ops/<id>.Jenkinsfile and must exist in the commit
  - a parameter cannot take the name of a variable a job trusts
The seed job creates no folder. The folders hold keys, and creating a folder again would reset it.

Nothing here names a command of the list. A new command changes only commands.yaml and adds its
job file (H-2).

Subcommands, every value from an environment variable:
  request  check the signed request of the seed job itself (request_check.py)
  checks   refuse a commit whose GitHub checks are not green (OPS_CHECKS_FILE)
  plan     write seed-plan.json, commands.json and seed.json to OPS_OUT
Only plan needs PyYAML. The rest uses the standard library.
"""

import itertools
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import command_list  # noqa: E402
import request_check  # noqa: E402

ROOT = "corecore-ops"
SEED_JOB = f"{ROOT}/seed"
REPOSITORY = "https://github.com/atonota/corecore.git"
JOB_FILE = "deploy/jenkins/ops/{id}.Jenkinsfile"
REQUIRED_CHECK = "build-and-test"
PASSED = ("success", "skipped", "neutral")
MAX_CHECK_RUNS = 100

COMMIT = re.compile(r"[0-9a-f]{40}")
SEGMENT = re.compile(r"[a-z0-9][a-z0-9-]*")
# A job parameter becomes an environment variable of the job. These names would replace a
# variable the shared step or the shell trusts.
RESERVED_NAMES = frozenset({
    "REQUEST", "MODE", "PATH", "HOME", "SHELL", "USER", "IFS", "BASH_ENV", "TMPDIR",
    "JOB_NAME", "JOB_BASE_NAME", "JOB_URL", "WORKSPACE", "NODE_NAME", "EXECUTOR_NUMBER",
})
RESERVED_PREFIXES = ("OPS_", "JENKINS_", "HUDSON_", "BUILD_", "GIT_", "LD_", "DYLD_", "PYTHON")

# The seed job always asks for a confirmation (plan section 6). It is not in the list, because
# it must run before any list is published.
SEED_COMMAND = {
    "id": "seed",
    "job": SEED_JOB,
    "risk": "change",
    "params": {},
    "confirm": "always",
}


class SeedError(ValueError):
    """The list, the commit or a job breaks a rule of the plan."""


def job_path_problem(path):
    """Return why a job path is refused, or None. The path must stay under corecore-ops/."""
    if not isinstance(path, str):
        return "the job path is not text"
    segments = path.split("/")
    if segments[0] != ROOT or len(segments) < 2:
        return f"the job must stay under {ROOT}/"
    if not all(SEGMENT.fullmatch(segment) for segment in segments[1:]):
        return "a part of the job path is not a plain name"
    if path == SEED_JOB:
        return "the job would replace the seed job"
    return None


def _reserved(name):
    return name in RESERVED_NAMES or name.startswith(RESERVED_PREFIXES)


def _parameters(command, fixed):
    """Parameters of one job. A value the folder fixes is the only choice the job offers."""
    entries = [
        {"name": "REQUEST", "kind": "text", "default": ""},
        {"name": "MODE", "kind": "choice", "values": list(request_check.MODES)},
    ]
    for name, param in command["params"].items():
        if param["type"] == "enum":
            values = sorted(param["values"])
            if name in fixed:
                values = [fixed[name]]
            elif "default" in param:
                values.remove(param["default"])
                values.insert(0, param["default"])
            entries.append({"name": name, "kind": "choice", "values": values})
        else:
            entries.append({"name": name, "kind": "text", "default": param.get("default", "")})
    return entries


def _jobs_of(command):
    """One job for each combination of the enum values the job path names."""
    names = command_list.PLACEHOLDER.findall(command["job"])
    choices = [command["params"][name]["values"] for name in names]
    for combination in itertools.product(*choices):
        fixed = dict(zip(names, combination))
        path = command_list.PLACEHOLDER.sub(lambda match: fixed[match.group(1)], command["job"])
        yield path, fixed


def plan(listing, commit, job_files):
    """Return the jobs to create. job_files are the file paths that exist in the commit."""
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise SeedError("the commit must be a full commit id")
    found = command_list.check_command_list(listing)
    if found:
        raise SeedError("the command list breaks a rule: " + "; ".join(found))

    jobs = {}
    for command in listing["commands"]:
        script = JOB_FILE.format(id=command["id"])
        if script not in job_files:
            raise SeedError(f"the job file of {command['id']} is missing: {script}")
        for name in command["params"]:
            if _reserved(name):
                raise SeedError(f"{command['id']}: the parameter name {name} is reserved")
        for path, fixed in _jobs_of(command):
            problem = job_path_problem(path)
            if problem:
                raise SeedError(f"{command['id']}: {problem}")
            if path in jobs:
                raise SeedError(f"{command['id']}: the job {path} is planned twice")
            jobs[path] = {
                "path": path,
                "command": command["id"],
                "script": script,
                "parameters": _parameters(command, fixed),
            }
    return {
        "version": 1,
        "commit": commit,
        "repository": REPOSITORY,
        "jobs": [jobs[path] for path in sorted(jobs)],
    }


def published(listing, commit):
    """The list as the bot and the shared step read it."""
    return {"version": 1, "commit": commit, "list": listing}


def checks_problem(listing):
    """Return why the GitHub checks of a commit do not allow a seed run, or None."""
    if not isinstance(listing, dict) or not isinstance(listing.get("check_runs"), list):
        return "the check list cannot be read"
    runs = listing["check_runs"]
    total = listing.get("total_count")
    if not runs or total != len(runs) or total > MAX_CHECK_RUNS:
        return "the check list is empty or incomplete"
    for entry in runs:
        if not isinstance(entry, dict):
            return "the check list cannot be read"
        if entry.get("status") != "completed" or entry.get("conclusion") not in PASSED:
            return f"the check {entry.get('name')!r} is not green"
    required = [entry for entry in runs if entry.get("name") == REQUIRED_CHECK]
    if not required or any(entry.get("conclusion") != "success" for entry in required):
        return f"the check {REQUIRED_CHECK!r} did not pass"
    return None


def read_list(path):
    """Read commands.yaml. A mapping with the same key twice is refused."""
    try:
        import yaml  # noqa: PLC0415
    except ImportError:
        raise SeedError("PyYAML is not installed for this interpreter") from None

    class UniqueKeyLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                if key in seen:
                    raise SeedError(f"the list holds the key {key!r} twice")
                seen.add(key)
            return super().construct_mapping(node, deep=deep)

    loader = UniqueKeyLoader(Path(path).read_text(encoding="utf-8"))
    try:
        return loader.get_single_data()
    except yaml.YAMLError as error:
        raise SeedError(f"the list is not valid YAML: {type(error).__name__}") from None
    finally:
        loader.dispose()


def _write(path, content):
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def write_plan(environ):
    """Write the three files of a seed run. Nothing is written when a rule breaks."""
    listing = read_list(environ.get("OPS_LIST_FILE", ""))
    commit = environ.get("OPS_COMMIT")
    root = Path(environ.get("OPS_REPOSITORY_ROOT", "."))
    job_files = {
        path.relative_to(root).as_posix()
        for path in (root / "deploy/jenkins/ops").glob("*.Jenkinsfile")
    }
    planned = plan(listing, commit, job_files)
    out = Path(environ.get("OPS_OUT", "seed-out"))
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "seed-plan.json", planned)
    _write(out / "commands.json", published(listing, commit))
    _write(out / "seed.json", {
        "version": 1,
        "commit": commit,
        "jobs": [job["path"] for job in planned["jobs"]],
    })
    return planned


def run(arguments, environ):
    try:
        if arguments == ["request"]:
            return request_check.run(["verify"], environ, SEED_COMMAND)
        if arguments == ["checks"]:
            try:
                listing = json.loads(Path(environ.get("OPS_CHECKS_FILE", "")).read_text("utf-8"))
            except (OSError, ValueError):
                listing = None
            problem = checks_problem(listing)
            if problem:
                raise SeedError(problem)
            print("the GitHub checks of the commit are green")
        elif arguments == ["plan"]:
            planned = write_plan(environ)
            print(f"commit {planned['commit']}")
            for job in planned["jobs"]:
                print(f"job {job['path']} reads {job['script']}")
        else:
            print("usage: seed.py request | checks | plan", file=sys.stderr)
            return 2
    except (SeedError, OSError) as error:
        print(f"seed refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], os.environ))
