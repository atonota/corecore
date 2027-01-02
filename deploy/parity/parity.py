#!/usr/bin/env python3
"""Open and close the live-like local environment (AJA-6574, decision of AJA-6558).

The environment runs compose/stack.yaml, the file a server runs, with the override compose.yaml:
the same tenant image (pinned in release.env), the production Caddy files with local
certificates, reserved .test host names and a local mail catcher. Nothing here reaches a server
or changes a DNS record. Design and limits: README.md in this folder.

Usage:
  parity.py build [--pin]     build the tenant image; --pin writes its digest into release.env
  parity.py up                open the environment (creates the site on the first run)
  parity.py test              run the tests of tests/ against the open environment
  parity.py trial <name>      run one live trial of ../live against the open environment
  parity.py status            list the containers
  parity.py down [--volumes]  close the environment; --volumes also deletes its data

Python 3.9+, standard library only.
"""

import argparse
import json
import os
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

PARITY = Path(__file__).resolve().parent
DEPLOY = PARITY.parent
BACKEND = DEPLOY.parent
STATE = PARITY / ".state"
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "remote"))
sys.path.insert(0, str(PARITY))

import settings  # noqa: E402
import source_inventory  # noqa: E402
from brand import load_brand  # noqa: E402

ENV = "parity"
PROJECT = "fs-parity"
# Two checkouts that build under one tag take the pinned image from each other: the older image
# loses its only name and Docker removes it (AJA-6575). PARITY_LOCAL_TAG gives a checkout its own tag.
LOCAL_TAG = os.environ.get("PARITY_LOCAL_TAG") or "fs-parity-tenant:local"
# Services of stack.yaml that run here. Press is off in alpha (environments/alpha.env), and the
# identity services wait for their own work (README.md, "Eksikler").
STACK_SERVICES = [
    "tenant-db", "tenant-redis-cache", "tenant-redis-queue",
    "tenant-web", "tenant-socket", "tenant-worker", "tenant-worker-long", "tenant-frontend",
]
EXTRA_SERVICES = ["caddy", "mailpit"]
# sites/apps.txt of the trial image, in install order (images/tenant.Dockerfile, then images/tenant-trial.Dockerfile).
APPS = [
    "frappe", "erpnext", "tr_localization", "platform_core", "wiki", "suite", "telephony", "helpdesk", "raven", "insights",
]
# Apps of the image that cannot be installed yet, each with the issue that tracks the reason,
# for example {"some_app": "AJA-1"}. tests/test_live.py expects the list without these apps.
NOT_INSTALLED = {}
LISTS = DEPLOY / "settings"
# The live check runs with the rules of alpha: the live trials run there first.
CHECK_ENV = settings.ENVIRONMENTS[0]
LOCK_FOLDER = ".cache/frappesetup-test-kilidi"


class ParityError(RuntimeError):
    """The environment cannot open; the message says what to do."""


def pins():
    return {key: str(pinned) for key, pinned in settings.parse_env(PARITY / "release.env").items()}


def hosts():
    """Host names as release.py builds them, under the reserved .test names (RFC 6761)."""
    brand = load_brand()
    base = f"{ENV}.{brand['BRAND_DOMAIN'].rsplit('.', 1)[0]}.test"
    id_base = f"{ENV}.{brand['IDENTITY_DOMAIN'].rsplit('.', 1)[0]}.test"
    return {
        "ATONOTA_ENV": ENV,
        "ATONOTA_BASE_HOST": base,
        "ATONOTA_ID_BASE_HOST": id_base,
        "ATONOTA_ID_HOST": f"pass.{id_base}",
        "ATONOTA_ID_API_HOST": f"api.{id_base}",
        "ATONOTA_PRESS_HOST": f"press.{base}",
        "ATONOTA_TENANT_ZONE": f"app.{base}",
        "ATONOTA_TENANT_SITES": f"demo.app.{base}",
        "ATONOTA_SECURITY_CONTACT": f"mailto:security@{base}",
        "PRODUCT_NAME": brand["PRODUCT_NAME"],
    }


def sites():
    return hosts()["ATONOTA_TENANT_SITES"].split()


def caddyfile():
    """The production global file. Only difference: Caddy signs with its own local authority."""
    lines = (DEPLOY / "compose/Caddyfile").read_text(encoding="utf-8").splitlines()
    start = lines.index("{")
    lines.insert(start + 1, "\tlocal_certs")
    return "\n".join(lines) + "\n"


def site_caddy():
    """The production site template, filled the way remote/apply fills it."""
    values = hosts()
    text = (DEPLOY / "compose/site.caddy.template").read_text(encoding="utf-8")
    for mark, host in (
        ("__ENV__", ENV),
        ("__BASE_HOST__", values["ATONOTA_BASE_HOST"]),
        ("__ID_HOST__", values["ATONOTA_ID_HOST"]),
        ("__ID_API_HOST__", values["ATONOTA_ID_API_HOST"]),
        ("__PRESS_HOST__", values["ATONOTA_PRESS_HOST"]),
        ("__FIRST_SITE__", sites()[0]),
        ("__TENANT_SITES__", ", ".join(sites())),
    ):
        text = text.replace(mark, host)
    return text


def site_settings(site, secret):
    """Made-up values for the required keys of settings/tenant-site.production.env.example.

    secret(size) returns a random text of that size. A new required key without a rule here
    stops the run, so the list and this environment cannot drift apart silently.
    """
    values = hosts()
    client = "site-" + site.split(".", 1)[0]
    rules = {
        "keycloak_public_url": lambda: f"https://{values['ATONOTA_ID_HOST']}",
        "keycloak_client_id": lambda: client,
        "keycloak_client_secret": lambda: secret(48),
        "keycloak_service_client_id": lambda: f"{client}-service",
        "keycloak_service_client_secret": lambda: secret(48),
        # CC-P180: the company of the site. A made-up id; the parity site signs in only Administrator.
        "keycloak_organization_id": lambda: f"parity-org-{site.split('.', 1)[0]}",
        "platform_panel_url": lambda: f"https://{site}/panel",
        "host_name": lambda: f"https://{site}",
        "kimlik_deletion_hmac_key": lambda: secret(48),
        "mobile_cursor_key": lambda: secret(48),
        # G-51: at most two PDFs render at once, the same value as production.
        "chromium_max_concurrent": lambda: "2",
    }
    made_up = {}
    for entry in settings.parse_list(LISTS / "tenant-site.production.env.example"):
        if entry.optional:
            continue
        if entry.key not in rules:
            raise ParityError(f"no made-up value for the required site setting {entry.key}")
        made_up[entry.key] = rules[entry.key]()
    return made_up


def installable_apps():
    return [app for app in APPS if app not in NOT_INSTALLED]


def docker_command():
    if os.environ.get("DOCKER_HOST"):
        return ["docker"]
    return ["docker", "--context", os.environ.get("PARITY_DOCKER_CONTEXT", "colima-factory")]


def compose_files():
    return ["-f", str(DEPLOY / "compose/stack.yaml"), "-f", str(PARITY / "compose.yaml")]


def state_files():
    return {"tenant": str(STATE / "tenant.env"), "tenant-db": str(STATE / "tenant-db.env")}


def compose_environment(env_files=None):
    env_files = env_files or state_files()
    environment = dict(os.environ)
    environment.update(hosts())
    environment.update({
        "COMPOSE_PROJECT_NAME": PROJECT,
        "ATONOTA_IMAGE_TENANT": pins()["ATONOTA_IMAGE_TENANT"],
        # Compose reads these names even for services that never start here.
        "ATONOTA_IMAGE_KEYCLOAK": "unset",
        "ATONOTA_IMAGE_IDENTITY_SYNC": "unset",
        "ATONOTA_HEALTH_SITE": sites()[0],
        # Offline config, ps and down must also work when the network is absent.
        "ATONOTA_EDGE_SUBNET": "127.0.0.1/32",
        "ATONOTA_ACME_EMAIL": f"ops@{hosts()['ATONOTA_BASE_HOST']}",
        "PARITY_TENANT_ENV": env_files["tenant"],
        "PARITY_TENANT_DB_ENV": env_files["tenant-db"],
        "PARITY_CADDYFILE": caddyfile(),
        "PARITY_SITE_CADDY": site_caddy(),
    })
    environment.pop("COMPOSE_PROFILES", None)
    return environment


def docker(*arguments, check=True, capture=True, text_input=None, environment=None):
    return subprocess.run(
        [*docker_command(), *arguments], check=check, capture_output=capture, text=True,
        input=text_input, env=environment)


def compose(*arguments, check=True, capture=False, text_input=None, extra=None):
    environment = compose_environment()
    environment.update(extra or {})
    if arguments[0] not in ("down", "ps"):
        network = f"atonota-edge-{ENV}"
        subnet = docker("network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", network)
        environment["ATONOTA_EDGE_SUBNET"] = settings.edge_trust("frontend", subnet.stdout.split())
    return docker("compose", *compose_files(), *arguments, check=check, capture=capture,
                  text_input=text_input, environment=environment)


def run_python(service, code, *arguments, extra=None):
    """Run code with the bench Python inside a running service; the code goes in on stdin."""
    names = [argument for name in (extra or {}) for argument in ("-e", name)]
    finished = compose("exec", "-T", "--user", "frappe", *names, service, "/home/frappe/frappe-bench/env/bin/python",
                     "-I", "-", *arguments, capture=True, text_input=code, extra=extra)
    return finished.stdout


def container(service):
    return compose("ps", "-q", service, capture=True).stdout.strip()


def ensure_state():
    """Write the made-up secrets of this checkout once. Git ignores the folder."""
    STATE.mkdir(mode=0o700, exist_ok=True)
    STATE.chmod(0o700)
    fixed = settings.parse_list(LISTS / "tenant.production.env.example")
    files = {
        "tenant.env": "".join(f"{entry.key}={entry.value}\n" for entry in fixed),
        "tenant-db.env": f"MARIADB_ROOT_PASSWORD={secrets.token_urlsafe(36)}\n",
        "site.env": f"ADMIN_PASSWORD={secrets.token_urlsafe(24)}\n",
    }
    for name, text in files.items():
        path = STATE / name
        if not path.exists():
            path.touch(mode=0o600)
            path.write_text(text, encoding="utf-8")
        path.chmod(0o600)


def state_value(name, key):
    return str(settings.parse_env(STATE / name)[key])


def lock_folder():
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / LOCK_FOLDER


def under_lock(arguments):
    """Run this script again inside the shared heavy-test lock (two places, macOS lockf)."""
    lockf = "/usr/bin/lockf"
    if (os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("AGIR_TEST_YER")
            or not os.access(lockf, os.X_OK)):
        return None
    folder = lock_folder()
    folder.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-I", str(Path(__file__).resolve()), *arguments]
    while True:
        for place in ("yer-1", "yer-2"):
            finished = subprocess.run(
                [lockf, "-k", "-s", "-t", "0", str(folder / place), *command],
                env={**os.environ, "AGIR_TEST_YER": place})
            if finished.returncode != 75:  # 75: another run holds this place
                return finished.returncode
        print("Test sırası bekleniyor", flush=True)
        time.sleep(15)


def image_id(reference):
    inspected = docker("image", "inspect", "--format", "{{.Id}}", reference, check=False)
    return inspected.stdout.strip() if inspected.returncode == 0 else ""


def build(pin):
    # The AGPL source record must match the pinned commits before an image is built (SU-13).
    missing = source_inventory.problems(BACKEND)
    if missing:
        raise ParityError("; ".join(missing))
    environment = {**os.environ, "DOCKER_BUILDKIT": "1"}
    release_tag = f"{LOCAL_TAG}-release"
    docker("build", "--file", str(DEPLOY / "images/tenant.Dockerfile"), "--tag", release_tag,
           str(BACKEND), capture=False, environment=environment)
    # The trial apps go on top of the release image; the release image itself never holds them (CC-P385).
    docker("build", "--file", str(DEPLOY / "images/tenant-trial.Dockerfile"), "--build-arg",
           f"TENANT_IMAGE={release_tag}", "--tag", LOCAL_TAG, str(BACKEND), capture=False,
           environment=environment)
    built = image_id(LOCAL_TAG)
    if not pin:
        if built != pins()["ATONOTA_IMAGE_TENANT"]:
            print(f"built {built}; release.env pins another image. Run: parity.py build --pin")
        return
    versions = docker(
        "run", "--rm", "--entrypoint", "/home/frappe/frappe-bench/env/bin/python", built, "-c",
        "import frappe, erpnext; print(frappe.__version__, erpnext.__version__)").stdout.split()
    platform = docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", built).stdout.strip()
    text = (PARITY / "release.env").read_text(encoding="utf-8")
    for key, recorded in (
        ("ATONOTA_IMAGE_TENANT", built),
        ("PARITY_FRAPPE_VERSION", versions[0]),
        ("PARITY_ERPNEXT_VERSION", versions[1]),
        ("PARITY_IMAGE_PLATFORM", platform),
    ):
        text = re.sub(rf"(?m)^{key}=.*$", f"{key}={recorded}", text)
    (PARITY / "release.env").write_text(text, encoding="utf-8")
    print(f"release.env pins {built}")


def site_exists(site):
    checked = compose(
        "run", "--rm", "--no-deps", "-T", "--entrypoint", "test", "tenant-web", "-f",
        f"/home/frappe/frappe-bench/sites/{site}/site_config.json", check=False, capture=True)
    return checked.returncode == 0


def create_site(site):
    made_up = site_settings(site, lambda size: secrets.token_urlsafe(size)[:size])
    extra = {
        "MARIADB_ROOT_PASSWORD": state_value("tenant-db.env", "MARIADB_ROOT_PASSWORD"),
        "ADMIN_PASSWORD": state_value("site.env", "ADMIN_PASSWORD"),
        "PARITY_SITE_SETTINGS": json.dumps(made_up),
    }
    names = [argument for name in extra for argument in ("-e", name)]
    compose("run", "--rm", "--no-deps", "-T", *names, "--entrypoint",
            "/home/frappe/frappe-bench/env/bin/python", "tenant-web", "-I", "-", site, *installable_apps()[1:],
            text_input=(PARITY / "site_setup.py").read_text(encoding="utf-8"), extra=extra)


def check_sites():
    """The check remote/apply runs before a deployment, against the sites of this environment."""
    fixed = json.dumps(settings.site_fixed_values(LISTS, CHECK_ENV))
    probe = compose(
        "run", "--rm", "--no-deps", "-T", "--entrypoint", "/home/frappe/frappe-bench/env/bin/python",
        "tenant-web", "-I", "-", "site-settings-probe", fixed, *sites(), capture=True,
        text_input=(DEPLOY / "remote/site-probe.py").read_text(encoding="utf-8"))
    return settings.check_sites(LISTS, json.loads(probe.stdout), sites(), CHECK_ENV)


def up():
    if shutil.which("docker") is None:
        raise ParityError("docker is not installed")
    pinned = pins()["ATONOTA_IMAGE_TENANT"]
    if image_id(pinned) != pinned:
        raise ParityError(f"the pinned tenant image {pinned} is not on this machine. Run: parity.py build")
    ensure_state()
    network = f"atonota-edge-{ENV}"
    if docker("network", "inspect", network, check=False).returncode != 0:
        docker("network", "create", network)
    compose("up", "--detach", "--wait", "--wait-timeout", "600",
            "tenant-db", "tenant-redis-cache", "tenant-redis-queue", "mailpit")
    # Resolve the local identity hostname before starting the tenant processes.
    compose("up", "--detach", "--no-deps", "caddy")
    for site in sites():
        if not site_exists(site):
            create_site(site)
        # remote/apply writes the brand name before every migration.
        compose("run", "--rm", "--no-deps", "-T", "tenant-web", "bench", "--site", site,
                "set-config", "--", "identity_brand_name", hosts()["PRODUCT_NAME"])
    problems = check_sites()
    if problems:
        raise ParityError("site settings differ from the production list:\n  " + "\n  ".join(problems))
    compose("up", "--detach", "--wait", "--wait-timeout", "600", *STACK_SERVICES, *EXTRA_SERVICES)
    print(f"open: https://{sites()[0]} (inside the network {network}; see README.md for the host port)")


def down_arguments(volumes):
    return ["down", "--remove-orphans", *(["--volumes"] if volumes else [])]


def down(volumes):
    ensure_state()
    compose(*down_arguments(volumes))
    docker("network", "rm", f"atonota-edge-{ENV}", check=False)
    if volumes:
        shutil.rmtree(STATE)


def test():
    return subprocess.run(
        [sys.executable, "-I", "-m", "unittest", "discover", "-s", str(PARITY / "tests"), "-v"],
        env={**os.environ, "PARITY_LIVE": "1"}).returncode


# Live trials of ../live: the steps that run in alpha after the first installation (AJA-6558).
TRIALS = {"backup-encryption": "backup_encryption.py", "desk-policy": "desk_policy.py",
          "secret-files": "secret_files.py", "turkey-defaults": "turkey_defaults.py"}
# Trials that read the env files of the environment.
NEEDS_SECRET_FOLDER = {"secret-files"}


def trial(name):
    """Run a live trial with the project of this environment."""
    folder = ["--secret-folder", str(STATE)] if name in NEEDS_SECRET_FOLDER else []
    return subprocess.run(
        [sys.executable, "-I", str(DEPLOY / "live" / TRIALS[name]), "--project", PROJECT, *folder,
         "--docker", " ".join(docker_command())]).returncode


def parser():
    root = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("--pin", action="store_true")
    commands.add_parser("up")
    commands.add_parser("test")
    commands.add_parser("trial").add_argument("name", choices=sorted(TRIALS))
    commands.add_parser("status")
    commands.add_parser("down").add_argument("--volumes", action="store_true")
    return root


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    arguments = parser().parse_args(argv)
    try:
        if arguments.command in ("build", "up", "test", "trial"):
            locked = under_lock(argv)
            if locked is not None:
                return locked
        if arguments.command == "build":
            build(arguments.pin)
        elif arguments.command == "up":
            up()
        elif arguments.command == "test":
            return test()
        elif arguments.command == "trial":
            return trial(arguments.name)
        elif arguments.command == "status":
            ensure_state()
            compose("ps")
        else:
            down(arguments.volumes)
    except (ParityError, settings.SettingsError) as error:
        print(f"parity: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"parity: {' '.join(error.cmd[:6])} ... failed ({error.returncode})", file=sys.stderr)
        if error.stderr:
            print(error.stderr[-2000:], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
