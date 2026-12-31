# SPDX-License-Identifier: MIT
"""Shared harness of the deploy/remote script tests (test_remote.py).

A fake docker writes every call to a log and runs nothing. RemoteHarness holds the
temporary server folders and the helpers; the case modules hold the tests.
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))

import release  # noqa: E402

DOMAIN = release.load_brand()["BRAND_DOMAIN"]
IDENTITY_DOMAIN = release.load_brand()["IDENTITY_DOMAIN"]
SITE = f"demo.app.alpha.{DOMAIN}"
# G-97: a failed job keeps the personal data in its arguments this many seconds at most.
RQ_JOB_FAILURE_TTL_LIMIT = 60 * 60
import test_settings  # noqa: E402

FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_LOG"
# Read what a pipe sends, as the real command would; otherwise the writer gets SIGPIPE.
cat >/dev/null
if [[ -n "${FAKE_FAIL:-}" && "$*" == *"$FAKE_FAIL"* ]]; then
    exit 1
fi
case "$*" in
*" config --services"*) printf '%s\n' ${FAKE_SERVICES:-tenant-web keycloak identity-sync} ;;
*" ps --all --format"*) printf '%b' "${FAKE_PS:-tenant-web running healthy\nkeycloak running healthy\nidentity-sync running \n}" ;;
*"tar -C"*"-cf -"*)
    # The backup of one site: empty files with the names Frappe gives the parts.
    parts="$(mktemp -d)"
    for name in ${FAKE_BACKUP_FILES-stamp-database.sql.gz stamp-files.tar stamp-private-files.tar}; do
        : >"$parts/$name"
    done
    tar -C "$parts" -cf - .
    rm -rf "$parts" ;;
*"site-settings-probe"*) printf '%s\n' "$FAKE_SITE_KEYS" ;;
*"execute frappe.db.get_single_value"*) printf '%s\n' "${FAKE_SCHEDULER-1}" ;;
# Addresses of a Docker network, for the edge behind the proxy of the server (AJA-6832).
*"network inspect --format"*".Gateway"*) printf '%s\n' "${FAKE_GATEWAY-172.30.0.1}" ;;
*"network inspect --format"*".Subnet"*) printf '%s\n' "${FAKE_SUBNET-172.31.0.0/24}" ;;
*"pg_dump"*) printf 'dump\n' ;;
*"cat /tmp/backup.sqlite3"*) printf 'sqlite\n' ;;
esac
exit 0
"""


FAKE_GPG = r"""#!/usr/bin/env bash
output=""
while (($#)); do
    if [[ "$1" == --output ]]; then output="$2"; shift; fi
    shift
done
{ printf 'fake-gpg\n'; cat; } >"${output:?}"
"""


def gnu_tools():
    probe = subprocess.run(["mv", "--version"], capture_output=True, text=True)
    return probe.returncode == 0 and "GNU" in probe.stdout


def commit(number):
    return f"{number:040x}"


def public_edge(text):
    """An environment file with the edge settings of every environment but alpha (AJA-6832)."""
    text = re.sub(r"(?m)^ATONOTA_EDGE_MODE=.*$", "ATONOTA_EDGE_MODE=public", text)
    return re.sub(r"(?m)^ATONOTA_EDGE_PORT=.*$", "ATONOTA_EDGE_PORT=", text)


class RemoteHarness:
    """Temporary server folders, fake commands and release helpers for one test."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.root = self.folder / "srv"
        self.etc = self.folder / "etc"
        self.log = self.folder / "docker.log"
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        (fake_bin / "docker").write_text(FAKE_DOCKER)
        (fake_bin / "docker").chmod(0o755)
        # remote/backup encrypts the identity files when offsite.env names a key (CC-P182).
        # deploy/tests/test_cc_p182.py runs the real gpg; here a stand-in marks the data.
        (fake_bin / "gpg").write_text(FAKE_GPG)
        (fake_bin / "gpg").chmod(0o755)
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "ATONOTA_ROOT": str(self.root),
            "ATONOTA_ETC": str(self.etc),
            # The tenant image reports every site with every required setting (site-probe.py).
            "FAKE_SITE_KEYS": json.dumps({
                site: {"set": sorted(test_settings.required("tenant-site") | {"identity_keycloak_only"}),
                       "differs": []}
                for settings in release.load_environments().values()
                for site in settings["ATONOTA_TENANT_SITES"].split()
            }),
        }
        # The DevOps owner wrote every secret file of every environment (blocker E-4).
        for env in release.ORDER:
            test_settings.fill_server(self.etc, env, press=True)
            keycloak = self.etc / env / "keycloak.env"
            keycloak.write_text(re.sub(r"(?m)^IDENTITY_BRAND_NAME=.*\n?", "", keycloak.read_text()))

    def incoming(self, env, manifest, bundle=None, drop=()):
        folder = self.folder / f"incoming-{env}-{manifest['release_id']}"
        # Jenkins sends the files again on every attempt.
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        release.pack_deploy(DEPLOY, folder, manifest["commit"])
        packed = folder / "deploy"
        (folder / "release.json").write_text(json.dumps(manifest))
        shutil.copy(packed / "environments" / f"{env}.env", folder)
        # bin/deploy sends every compose file of the release.
        for path in (packed / "compose").iterdir():
            shutil.copy(path, folder)
        for script in (packed / "remote").iterdir():
            if script.is_file():
                shutil.copy(script, folder)
        for listing in (packed / "settings").glob("*.production.env.example"):
            shutil.copy(listing, folder)
        if bundle:
            name, payload = bundle
            (folder / name).write_bytes(payload)
        for name in drop:
            (folder / name).unlink()
        return folder

    def run_script(self, path, *arguments, **extra):
        return subprocess.run(
            [str(path), *arguments],
            env={**self.environment, **extra},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    def apply(self, env, manifest, bundle=None, drop=(), press_enabled=None, tenantless="0", add_sites=(),
              **extra):
        folder = self.incoming(env, manifest, bundle, drop)
        if add_sites:
            # A later release may list a newly provisioned site beside the running ones.
            env_file = folder / f"{env}.env"
            env_file.write_text(re.sub(r"(?m)^(ATONOTA_TENANT_SITES=)(.*)$",
                                       lambda match: f"{match[1]}{match[2]} {' '.join(add_sites)}",
                                       env_file.read_text()))
        # These tests cover the full stack. alpha runs tenantless (test_tenantless.py), so the
        # release file of a test turns the switch off unless the test asks for it.
        mode_file = folder / f"{env}.env"
        mode_file.write_text(re.sub(r"(?m)^ATONOTA_TENANTLESS=.*$", f"ATONOTA_TENANTLESS={tenantless}",
                                    mode_file.read_text()))
        # They also cover the public edge. alpha runs its edge behind the proxy of the server
        # (test_edge_behind_host_proxy.py), so the release file of a test names the public mode.
        mode_file.write_text(public_edge(mode_file.read_text()))
        if press_enabled is not None:
            # The environment file comes with the release; a test may turn its Press switch.
            env_file = folder / f"{env}.env"
            env_file.write_text(re.sub(r"(?m)^ATONOTA_PRESS_ENABLED=.*$",
                                       f"ATONOTA_PRESS_ENABLED={press_enabled}", env_file.read_text()))
        return self.run_script(folder / "apply", env, str(folder), **extra)

    def release_env(self, env, number):
        return (self.root / env / "releases" / f"backend-{commit(number)[:12]}-b{number}" / "release.env").read_text()

    def press_backend(self, number, env="alpha"):
        manifest = self.backend(number, env)
        manifest["components"]["press"] = {"image": f"ghcr.io/karacaismail/atonota-press@sha256:{number:064x}"}
        return manifest

    def run_remote(self, env, script, *arguments, **extra):
        # Server copies: backend scripts in <env>/bin, web scripts in web/<env>/bin.
        kind = arguments[0] if arguments else ""
        scripts = self.root / "web" / env / "bin" if kind.startswith("web") else self.root / env / "bin"
        return self.run_script(scripts / script, env, *arguments, **extra)

    def backend(self, number, env="alpha"):
        components = {
            name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{number:064x}"}
            for name in ("tenant", "keycloak", "identity-sync")
        }
        if env in ("rc", "prod"):
            components["press"] = {"image": f"ghcr.io/karacaismail/atonota-press@sha256:{number:064x}"}
        return release.new_manifest("backend", commit(number), number, components)

    def web(self, number, vite_manifest=True, entry=None, chunk=None, extra=None, files=()):
        buffer = io.BytesIO()
        entry = entry or f"assets/index-{number}.js"
        files = [("index.html", b"<!doctype html>"), (f"assets/index-{number}.js", b"1"), *files]
        if vite_manifest:
            # The /panel page reads this file (E-3). Vite writes it with build.manifest.
            vite = {"index.html": {"file": entry, "isEntry": True, **(chunk or {})}, **(extra or {})}
            files.append((".vite/manifest.json", json.dumps(vite).encode()))
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, payload in files:
                member = tarfile.TarInfo(name)
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))
        payload = buffer.getvalue()
        name = f"atonota-web-{commit(number)[:12]}.tar.gz"
        manifest = release.new_manifest(
            "web", commit(number), number, {"panel": {"file": name, "sha256": hashlib.sha256(payload).hexdigest()}}
        )
        return manifest, (name, payload)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def index(self, fragment, start=0):
        for number, line in enumerate(self.calls()[start:], start):
            if fragment in line:
                return number
        self.fail(f"no docker call with {fragment!r}")

    def link(self, env, name):
        return os.readlink(self.root / env / name)

    def first_install(self, env="alpha"):
        outcome = self.apply(env, self.backend(1, env), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.log.unlink()


    def release_link(self, number):
        return f"releases/backend-{commit(number)[:12]}-b{number}"

    def release_id(self, number):
        return f"backend-{commit(number)[:12]}-b{number}"


    def resume(self, env, **extra):
        return self.run_script(self.root / env / "backend-pending" / "bin" / "apply", env, "--resume", **extra)

    def folder_phase(self, env, number):
        return (self.root / env / "releases" / self.release_id(number) / "phase").read_text().strip()

