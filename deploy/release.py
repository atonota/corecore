#!/usr/bin/env python3
"""Release manifest and promotion rules of the Jenkins delivery line.

A release is built once. The manifest pins every image by digest and the web bundle by
SHA-256. Every environment runs the same manifest; nothing is rebuilt between environments.
Design: docs/dagitim/ortamlar.md. Python 3.9+, standard library only.
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent
# The command runs with -I. Import only this checkout's helper, never the working directory.
sys.path.insert(0, str(DEPLOY))
from brand import BRAND_FILE, LABEL, check_domain, load_brand  # noqa: E402

ORDER = ("alpha", "beta", "rc", "prod")
# The first environment is filled from main only. The last one serves the customers: its names
# carry no environment label and it alone may hold more than one tenant site (plan AJA-6767, H-9).
FIRST, LAST = ORDER[0], ORDER[-1]
# The tenant of the one site of every environment before the last (plan AJA-6767, section 4).
DEMO_TENANT = "demo"
REQUIRED = {
    "backend": ("tenant", "keycloak", "identity-sync", "press"),
    "web": ("panel",),
}
# Environments that may run Press (ATONOTA_PRESS_ENABLED=1). remote/backup, remote/restore and
# remote/apply cover the Press site (CC-P176, CC-P181). rc and prod stay closed until the project
# owner and the DevOps owner decide (blocker E-2).
PRESS_ENVIRONMENTS = ("alpha", "beta")
ENV_KEYS = {
    "ATONOTA_ENV",
    "ATONOTA_PREVIOUS_ENV",
    "ATONOTA_SSH_HOST",
    "ATONOTA_SSH_USER",
    "ATONOTA_HOST_LABEL",
    "ATONOTA_PRESS_ENABLED",
    "ATONOTA_REQUIRE_ALL_COMPONENTS",
    "ATONOTA_REQUIRE_OFFSITE_BACKUP",
    "ATONOTA_AUTO_RESTORE_ON_FAILURE",
}
# Settings an environment file may leave out, with the value it then gets. beta, rc and prod do not
# name them, so their files stay as they are (AJA-6699).
#   ATONOTA_TENANTLESS=1            the Frappe site runs on Press. The server runs only keycloak,
#                                   keycloak-db, identity-sync and the edge (stack.tenantless.yaml).
#   ATONOTA_REGISTRATION_ALLOWED    "false" closes self registration in the sign-in product.
#   ATONOTA_EDGE_MODE               how the edge proxy is reached (AJA-6832):
#                                   "public"    it holds ports 80 and 443 and gets the certificates
#                                   "loopback"  another proxy of the server holds those ports; the
#                                               edge listens on ATONOTA_EDGE_PORT of 127.0.0.1
#   ATONOTA_EDGE_PORT               inner port of the edge in the mode "loopback"
OPTIONAL_ENV_KEYS = {
    "ATONOTA_TENANTLESS": "0",
    "ATONOTA_REGISTRATION_ALLOWED": "true",
    "ATONOTA_EDGE_MODE": "public",
    "ATONOTA_EDGE_PORT": "",
    "ATONOTA_SECURITY_CONTACT": "",
}
# One settings example per environment (AJA-7096, plan AJA-6767 section 21). It shows where each value
# comes from: the environment name from environments/<env>.env, both domains from brand.env and
# the mail sender from the keycloak.env file of the environment on the server.
EXAMPLE_KEYS = ("ATONOTA_ENV", "BRAND_DOMAIN", "IDENTITY_DOMAIN", "ATONOTA_SMTP_FROM")
# One mail address: a plain local part, "@" and a DNS name. remote/settings.py has the same rule.
MAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?=.{1,253}$)" + LABEL.pattern + r"(?:\." + LABEL.pattern + r")+")
SECURITY_HTTPS_CONTACT = re.compile(
    r"https://(?=.{1,253}(?:/|$))[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,63}"
    r"(?:/[A-Za-z0-9._~:/?\[\]@!$&'()*+,;=%-]*)?"
)
# The file for the proxy of the server. It is not part of a release (host_proxy_text).
HOST_PROXY_TEMPLATE = DEPLOY / "host" / "edge-proxy.caddy.template"
EDGE_MODES = ("public", "loopback")
EDGE_PORT = re.compile(r"[1-9][0-9]{3,4}")
# compose/Caddyfile.inner keeps the admin address of the edge on this port.
EDGE_ADMIN_PORT = 2019
# A tenantless backend release must carry these images. It may carry no other one that runs.
TENANTLESS_COMPONENTS = ("keycloak", "identity-sync")
SECRET_KEY = re.compile(r"(?:^|_)(?:SECRET|PASSWORD|TOKEN|KEY)(?:_|$)")
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
WEB_FILE = re.compile(r"atonota-web-[0-9a-f]{12}\.tar\.gz")
# Remote scripts put the release id into paths and commands, so it holds only these characters.
RELEASE_ID = re.compile(r"(?:backend|web)-[0-9a-f]{12}-b[1-9][0-9]*")


class ReleaseError(ValueError):
    """A manifest, an environment file or a promotion breaks a delivery rule."""


def parse_env_file(path):
    settings = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in ENV_KEYS | OPTIONAL_ENV_KEYS.keys() or key in settings:
            raise ReleaseError(f"{path}:{number}: unknown setting {key!r}")
        settings[key] = value
    return settings


def load_environments(folder=DEPLOY / "environments", brand_file=BRAND_FILE):
    brand = load_brand(brand_file)
    environments = {}
    for name in ORDER:
        settings = parse_env_file(Path(folder) / f"{name}.env")
        missing = ENV_KEYS - settings.keys()
        if missing or settings["ATONOTA_ENV"] != name:
            raise ReleaseError(f"{name}.env is incomplete: {sorted(missing)}")
        for key, default in OPTIONAL_ENV_KEYS.items():
            settings.setdefault(key, default)
        if settings["ATONOTA_TENANTLESS"] not in ("0", "1"):
            raise ReleaseError(f"{name}.env: ATONOTA_TENANTLESS must be 0 or 1")
        if settings["ATONOTA_REGISTRATION_ALLOWED"] not in ("true", "false"):
            raise ReleaseError(f"{name}.env: ATONOTA_REGISTRATION_ALLOWED must be true or false")
        if settings["ATONOTA_TENANTLESS"] == "1" and settings["ATONOTA_PRESS_ENABLED"] == "1":
            raise ReleaseError(f"{name}.env: ATONOTA_TENANTLESS=1 has no Press; ATONOTA_PRESS_ENABLED must be 0")
        if settings["ATONOTA_TENANTLESS"] == "1" and settings["ATONOTA_REQUIRE_ALL_COMPONENTS"] == "1":
            raise ReleaseError(f"{name}.env: ATONOTA_TENANTLESS=1 is refused where every component is required")
        check_edge_settings(name, settings)
        if settings["ATONOTA_PRESS_ENABLED"] not in ("0", "1"):
            raise ReleaseError(f"{name}.env: ATONOTA_PRESS_ENABLED must be 0 or 1")
        if settings["ATONOTA_PRESS_ENABLED"] == "1" and name not in PRESS_ENVIRONMENTS:
            raise ReleaseError(f"{name}.env: ATONOTA_PRESS_ENABLED=1 is refused; the project owner has not opened Press there (E-2)")
        label = settings["ATONOTA_HOST_LABEL"]
        if label != ("" if name == LAST else name) or (label and not LABEL.fullmatch(label)):
            raise ReleaseError(f"{name}.env: ATONOTA_HOST_LABEL must match the environment")
        settings.update(host_names(label, brand))
        check_tenant_sites(name, settings["ATONOTA_TENANT_SITES"].split(), settings["ATONOTA_TENANT_ZONE"])
        settings["PRODUCT_NAME"] = brand["PRODUCT_NAME"]
        contact_uri = settings["ATONOTA_SECURITY_CONTACT"] or f"mailto:security@{brand['BRAND_DOMAIN']}"
        settings["ATONOTA_SECURITY_CONTACT"] = check_security_contact(contact_uri, f"{name}.env")
        environments[name] = settings
    return environments


def host_names(label, brand):
    """The names of one environment, built from its label and the two domains of brand.env.

    Platform names live under BRAND_DOMAIN. Sign-in names live under IDENTITY_DOMAIN only (AJA-4396,
    plan AJA-6767 H-10). No name is written out in the repository."""
    prefix = f"{label}." if label else ""
    base = prefix + brand["BRAND_DOMAIN"]
    id_base = prefix + brand["IDENTITY_DOMAIN"]
    return {
        "ATONOTA_BASE_HOST": base,
        "ATONOTA_ID_BASE_HOST": id_base,
        "ATONOTA_ID_HOST": f"pass.{id_base}",
        "ATONOTA_ID_API_HOST": f"api.{id_base}",
        "ATONOTA_PRESS_HOST": f"press.{base}",
        "ATONOTA_TENANT_ZONE": f"app.{base}",
        "ATONOTA_TENANT_SITES": f"{DEMO_TENANT}.app.{base}",
    }


def check_tenant_sites(name, sites, zone):
    """Every environment before the last has one site, the demo tenant (plan AJA-6767, H-9).

    No customer gets a site there. The last environment holds the customer sites of its zone."""
    if name != LAST:
        if list(sites) != [f"{DEMO_TENANT}.{zone}"]:
            raise ReleaseError(f"{name} has one site, the {DEMO_TENANT} tenant; customer sites belong to {LAST}")
        return
    if not sites or any(not site.endswith(f".{zone}") or not LABEL.fullmatch(site[:-len(zone) - 1])
                        for site in sites):
        raise ReleaseError(f"{name}: every site is a tenant name under {zone}")


def check_sender(sender, where):
    """The mail sender is one address. An empty setting stops the deployment (AJA-7096)."""
    if not MAIL_ADDRESS.fullmatch(sender or ""):
        raise ReleaseError(f"{where}: ATONOTA_SMTP_FROM must be one mail address")
    return sender


def check_security_contact(contact, where):
    """The security.txt contact is one team mailto: or https:// URI without person names (CC-P236)."""
    if not contact or any(ch.isspace() for ch in contact) or "<" in contact or ">" in contact:
        raise ReleaseError(f"{where}: ATONOTA_SECURITY_CONTACT must be one mailto: or https:// URI")
    if contact.startswith("mailto:") and MAIL_ADDRESS.fullmatch(contact[len("mailto:") :]):
        return contact
    if "#" not in contact and SECURITY_HTTPS_CONTACT.fullmatch(contact):
        return contact
    raise ReleaseError(f"{where}: ATONOTA_SECURITY_CONTACT must be one mailto: or https:// URI")


def read_environment_example(path):
    """Read a settings example of deploy/environments/examples (AJA-7096, plan AJA-6767 section 21).

    It holds the four keys of EXAMPLE_KEYS and nothing else, so no secret can stand in it."""
    path = Path(path)
    values = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, written = line.partition("=")
        if not separator or key not in EXAMPLE_KEYS or key in values:
            raise ReleaseError(f"{path}:{number}: unknown setting {key!r}")
        values[key] = written.strip()
    missing = set(EXAMPLE_KEYS) - values.keys()
    if missing:
        raise ReleaseError(f"{path}: missing {sorted(missing)}")
    if path.name != f"{values['ATONOTA_ENV']}.env.example" or values["ATONOTA_ENV"] not in ORDER:
        raise ReleaseError(f"{path}: ATONOTA_ENV must name the environment of the file")
    try:
        for key in ("BRAND_DOMAIN", "IDENTITY_DOMAIN"):
            check_domain(path, key, values[key])
    except ValueError as error:
        raise ReleaseError(str(error)) from error
    if values["IDENTITY_DOMAIN"].lower().endswith("." + values["BRAND_DOMAIN"].lower()):
        raise ReleaseError(f"{path}: IDENTITY_DOMAIN must not be a name under BRAND_DOMAIN")
    # The repository holds no real mail address (dev/tests/test_release_residue.py). An example
    # writes the domain part as a mark that stands for a domain of the same example.
    for key in ("BRAND_DOMAIN", "IDENTITY_DOMAIN"):
        values["ATONOTA_SMTP_FROM"] = values["ATONOTA_SMTP_FROM"].replace(f"<{key}>", values[key])
    check_sender(values["ATONOTA_SMTP_FROM"], path)
    return values


def example_names(path):
    """The names and the mail sender that the settings of one example give."""
    values = read_environment_example(path)
    name = values["ATONOTA_ENV"]
    names = host_names("" if name == LAST else name, values)
    check_tenant_sites(name, names["ATONOTA_TENANT_SITES"].split(), names["ATONOTA_TENANT_ZONE"])
    return {**names, "ATONOTA_ENV": name, "ATONOTA_SMTP_FROM": values["ATONOTA_SMTP_FROM"]}


def check_edge_settings(name, settings):
    """The edge mode and the settings that belong to it (AJA-6832)."""
    mode, port = settings["ATONOTA_EDGE_MODE"], settings["ATONOTA_EDGE_PORT"]
    if mode not in EDGE_MODES:
        raise ReleaseError(f"{name}.env: ATONOTA_EDGE_MODE must be one of {', '.join(EDGE_MODES)}")
    if mode == "public":
        if port:
            raise ReleaseError(f"{name}.env: ATONOTA_EDGE_PORT belongs to the mode loopback; ATONOTA_EDGE_MODE is public")
        return
    # Ports below 1024 belong to the system. 80 and 443 are the ports this mode leaves alone.
    if not EDGE_PORT.fullmatch(port) or not 1024 <= int(port) <= 65535:
        raise ReleaseError(f"{name}.env: ATONOTA_EDGE_PORT must be a port number from 1024 to 65535")
    if int(port) == EDGE_ADMIN_PORT:
        raise ReleaseError(f"{name}.env: ATONOTA_EDGE_PORT {port} is the admin port of the edge; choose another port")


def host_proxy_text(name, folder=None):
    """The site blocks for the proxy of the server of one environment (AJA-6832).

    Only an environment whose edge stands behind another proxy has such a file. The names and
    the inner target come from the settings, so the file never writes them out in the repository."""
    settings = (load_environments(folder) if folder else load_environments())[name]
    mode = settings["ATONOTA_EDGE_MODE"]
    if mode == "public":
        raise ReleaseError(f"{name}.env: ATONOTA_EDGE_MODE is public; the edge holds the ports itself")
    filled = {
        "__ENV__": name,
        "__BASE_HOST__": settings["ATONOTA_BASE_HOST"],
        "__TENANT_SITES__": ", ".join(settings["ATONOTA_TENANT_SITES"].split()),
        "__ID_HOST__": settings["ATONOTA_ID_HOST"],
        "__ID_API_HOST__": settings["ATONOTA_ID_API_HOST"],
        "__EDGE_UPSTREAM__": f"127.0.0.1:{settings['ATONOTA_EDGE_PORT']}",
    }
    text = HOST_PROXY_TEMPLATE.read_text(encoding="utf-8")
    for mark, written in filled.items():
        text = text.replace(mark, written)
    return text


def approver_group(environments, name):
    """Return the Jenkins group that approves a change in this environment.

    A deploy user is in the docker group, so it can reach every environment on its server.
    An environment that shares the prod server therefore needs the prod approvers (HZ-42).
    """
    prod_host = environments["prod"]["ATONOTA_SSH_HOST"]
    if name == "prod" or environments[name]["ATONOTA_SSH_HOST"] == prod_host:
        return "atonota-release-managers"
    return "atonota-deployers"


def environment_text(settings, quoted=True):
    """Render Compose literals, or raw lines for readers that never execute the values."""
    lines = []
    for key, value in settings.items():
        if quoted and key == "PRODUCT_NAME":
            value = json.dumps(value.replace("$", "$$"), ensure_ascii=False)
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def release_id(kind, commit, build):
    return f"{kind}-{commit[:12]}-b{build}"


def check_build(build):
    # bool is a subclass of int in Python; a JSON true must not pass as build 1.
    if type(build) is not int or build < 1:
        raise ReleaseError("build must be a positive Jenkins build number")


def new_manifest(kind, commit, build, components):
    if kind not in REQUIRED:
        raise ReleaseError(f"unknown release kind {kind!r}")
    if not COMMIT.fullmatch(commit or ""):
        raise ReleaseError("commit must be a full 40 character Git hash")
    check_build(build)
    return {
        "schema": 1,
        "kind": kind,
        "release_id": release_id(kind, commit, build),
        "commit": commit,
        "build": build,
        "components": components,
    }


def check_component(kind, name, component):
    if kind == "backend":
        if set(component) != {"image"} or not IMAGE.fullmatch(component["image"]):
            raise ReleaseError(f"{name}: image must be pinned by digest (name@sha256:...)")
    elif set(component) != {"file", "sha256"} or not (
        WEB_FILE.fullmatch(component["file"]) and SHA256.fullmatch(component["sha256"])
    ):
        raise ReleaseError(f"{name}: web bundle needs a file name and its SHA-256")


def check_manifest(manifest, environment):
    if environment not in ORDER:
        raise ReleaseError(f"unknown environment {environment!r}")
    if manifest.get("schema") != 1 or manifest.get("kind") not in REQUIRED:
        raise ReleaseError("unknown manifest schema or kind")
    kind = manifest["kind"]
    if not COMMIT.fullmatch(str(manifest.get("commit", ""))):
        raise ReleaseError("commit must be a full 40 character Git hash")
    check_build(manifest.get("build"))
    if manifest.get("release_id") != release_id(kind, manifest["commit"], manifest["build"]):
        raise ReleaseError("release_id does not match commit and build")
    if not RELEASE_ID.fullmatch(manifest["release_id"]):
        raise ReleaseError("release_id has an unexpected form")
    components = manifest.get("components")
    if not isinstance(components, dict) or not components:
        raise ReleaseError("manifest has no component")
    unknown = set(components) - set(REQUIRED[kind])
    if unknown:
        raise ReleaseError(f"unknown components: {sorted(unknown)}")
    for name, component in components.items():
        check_component(kind, name, component)
    settings = load_environments()[environment]
    strict = settings["ATONOTA_REQUIRE_ALL_COMPONENTS"] == "1"
    missing = [name for name in REQUIRED[kind] if name not in components]
    if strict and missing:
        raise ReleaseError(f"{environment} needs every component; missing: {', '.join(missing)}")
    if kind == "backend" and settings["ATONOTA_TENANTLESS"] == "1":
        missing = [name for name in TENANTLESS_COMPONENTS if name not in components]
        if missing:
            raise ReleaseError(f"{environment} runs tenantless and needs: {', '.join(missing)}")


def health_record(manifest, environment):
    return {
        "environment": environment,
        "kind": manifest["kind"],
        "release_id": manifest["release_id"],
        "healthy": True,
    }


def check_promotion(manifest, target, source_record):
    """Allow only the release that is current and healthy in the previous environment."""
    if target not in ORDER or target == FIRST:
        raise ReleaseError(f"{FIRST} is filled from main only; promotion targets are {', '.join(ORDER[1:])}")
    source = load_environments()[target]["ATONOTA_PREVIOUS_ENV"]
    if source_record.get("environment") != source:
        raise ReleaseError(f"{target} takes releases only from {source}")
    if source_record.get("kind") != manifest["kind"]:
        raise ReleaseError("source record belongs to another release kind")
    if source_record.get("release_id") != manifest["release_id"]:
        raise ReleaseError(
            f"{source} runs release {source_record.get('release_id')!r}, not {manifest['release_id']!r}"
        )
    if source_record.get("healthy") is not True:
        raise ReleaseError(f"{source} health check has not passed for this release")
    check_manifest(manifest, target)


def check_same_release(archived, server):
    """The copy on a server must equal the copy Jenkins archived when it built the release."""
    if archived != server:
        raise ReleaseError("the server copy of the release differs from the Jenkins archive")


# Files a release carries beside its manifest (review 2, finding Ö8). Promotion sends exactly
# these copies, so rc and prod run the compose files and scripts of the release commit, not the
# newest main. Paths are relative to deploy.
DEPLOY_PATTERNS = (
    "compose/stack.yaml",
    "compose/stack.tenantless.yaml",
    "compose/edge.yaml",
    "compose/Caddyfile",
    "compose/edge.loopback.yaml",
    "compose/Caddyfile.inner",
    "compose/security.txt",
    "compose/site.caddy.template",
    "compose/site.tenantless.caddy.template",
    "environments/*.env",
    "remote/*",
    "settings/*.production.env.example",
)
# Production setting lists (blocker E-4). remote/apply checks the server against them.
SETTING_LISTS = (
    "tenant", "tenant-db", "tenant-site", "keycloak", "keycloak-db", "identity-sync", "press",
    "press-backup", "press-site", "offsite", "edge", "site-upstream", "keycloak-db-replica",
)
NEEDED = (
    "compose/stack.yaml",
    "compose/stack.tenantless.yaml",
    "compose/edge.yaml",
    "compose/Caddyfile",
    "compose/security.txt",
    "compose/site.caddy.template",
    "compose/site.tenantless.caddy.template",
    "remote/apply",
    "remote/common.sh",
    "remote/backup",
    "remote/identity-backup",
    "remote/binlog-backup",
    "remote/restore",
    "remote/status",
    "remote/rollback",
    "remote/settings.py",
    "remote/site-probe.py",
) + tuple(f"environments/{name}.env" for name in ORDER) + tuple(
    f"settings/{name}.production.env.example" for name in SETTING_LISTS
)
# The edge behind the proxy of the server (AJA-6832). Every new release carries these files. A
# release built before them has none, and it must still go to the next environment and serve a
# rollback. So check_deploy needs them only when an environment file of the release asks for
# the edge behind the proxy of the server.
IDENTITY_HA_FILES = ("remote/identity-backup", "settings/keycloak-db-replica.production.env.example")
BINLOG_BACKUP_FILES = ("remote/binlog-backup",)
SECURITY_TXT_FILES = ("compose/security.txt",)

INNER_EDGE_FILES = (
    "compose/edge.loopback.yaml",
    "compose/Caddyfile.inner",
)
INNER_EDGE_MODE = re.compile(r"(?m)^ATONOTA_EDGE_MODE=(?!public$)\S")


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pack_deploy(source, release_folder, commit):
    """Copy the deploy files of one checkout into <release folder>/deploy with a checksum list."""
    if not COMMIT.fullmatch(commit):
        raise ReleaseError(f"bad commit: {commit}")
    source = Path(source)
    environments = load_environments(source / "environments", source.parent / "brand.env")
    out = Path(release_folder) / "deploy"
    if out.exists():
        raise ReleaseError(f"{out} already exists")
    files = {}
    for pattern in DEPLOY_PATTERNS:
        for path in sorted(source.glob(pattern)):
            if path.is_file():
                name = path.relative_to(source).as_posix()
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                target = out / name
                if name.startswith("environments/"):
                    target.write_text(environment_text(environments[path.stem]), encoding="utf-8")
                else:
                    shutil.copy2(path, target)
                if name == "settings/keycloak.production.env.example":
                    # The source is a symlink owned by the identity team. Only the packaged
                    # contract changes: Compose supplies this key from the release's host.env.
                    text = target.read_text(encoding="utf-8")
                    text = re.sub(r"(?m)^IDENTITY_BRAND_NAME=.*\n?", "", text)
                    target.write_text(text, encoding="utf-8")
                files[name] = sha256_of(target)
    product = environments["prod"]["PRODUCT_NAME"]
    tenant_list = out / "settings/tenant-site.production.env.example"
    if tenant_list.is_file():
        text = tenant_list.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^identity_brand_name=.*$", lambda _: f"# [sabit]\nidentity_brand_name={product}", text)
        tenant_list.write_text(text, encoding="utf-8")
        files["settings/tenant-site.production.env.example"] = sha256_of(tenant_list)
    missing = [name for name in NEEDED + INNER_EDGE_FILES if name not in files]
    if missing:
        raise ReleaseError(f"deploy files missing in {source}: {', '.join(missing)}")
    write_json({"commit": commit, "files": files}, out / "files.json")


def check_deploy(release_folder):
    """Refuse deploy files that differ from the list written at build time."""
    folder = Path(release_folder) / "deploy"
    listing_path = folder / "files.json"
    if not listing_path.is_file():
        raise ReleaseError(f"the release has no deploy files ({listing_path}); build it again")
    listing = read_json(listing_path)
    files = listing.get("files", {})
    missing = [
        name
        for name in NEEDED
        if name not in files
        and name not in IDENTITY_HA_FILES
        and name not in BINLOG_BACKUP_FILES
        and name not in SECURITY_TXT_FILES
    ]
    if missing:
        raise ReleaseError(f"deploy files are not listed: {', '.join(missing)}")
    for name, digest in files.items():
        path = folder / name
        if ".." in Path(name).parts or not path.is_file():
            raise ReleaseError(f"deploy file is missing: {name}")
        if sha256_of(path) != digest:
            raise ReleaseError(f"deploy file differs from the build: {name}")
    present = {
        path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()
    } - {"files.json"}
    extra = sorted(present - set(files))
    if extra:
        raise ReleaseError(f"extra deploy files: {', '.join(extra)}")
    inner = [name for name in files if name.startswith("environments/")
             and INNER_EDGE_MODE.search((folder / name).read_text(encoding="utf-8"))]
    missing = [name for name in INNER_EDGE_FILES if inner and name not in files]
    if missing:
        raise ReleaseError(f"{', '.join(inner)} ask for the edge behind the proxy of the server; "
                           f"deploy files are not listed: {', '.join(missing)}")
    if any("  keycloak-db-replica:" in (folder / name).read_text(encoding="utf-8")
           for name in ("compose/stack.yaml", "compose/stack.tenantless.yaml")):
        missing = [name for name in IDENTITY_HA_FILES if name not in files]
        if missing:
            raise ReleaseError(f"identity HA deploy files are not listed: {', '.join(missing)}")
    if "--log-bin=" in (folder / "compose/stack.yaml").read_text(encoding="utf-8"):
        missing = [name for name in BINLOG_BACKUP_FILES if name not in files]
        if missing:
            raise ReleaseError(f"binlog backup deploy files are not listed: {', '.join(missing)}")
    if "(security_txt)" in (folder / "compose/Caddyfile").read_text(encoding="utf-8"):
        missing = [name for name in SECURITY_TXT_FILES if name not in files]
        if missing:
            raise ReleaseError(f"security.txt deploy files are not listed: {', '.join(missing)}")
    manifest = read_json(Path(release_folder) / "release.json")
    # A backend release and its deploy files come from one commit. A web release comes from the
    # atonota-web repository; its deploy files come from this repository at build time.
    if manifest.get("kind") == "backend" and listing.get("commit") != manifest.get("commit"):
        raise ReleaseError(
            f"deploy files are from commit {listing.get('commit')}, the release from {manifest.get('commit')}"
        )


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ReleaseError(f"cannot read {path}: {error}") from error


def write_json(data, path):
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="write a release manifest")
    new.add_argument("--kind", required=True, choices=sorted(REQUIRED))
    new.add_argument("--commit", required=True)
    new.add_argument("--build", required=True, type=int)
    new.add_argument("--image", action="append", default=[], help="name=registry/repo@sha256:...")
    new.add_argument("--web-file")
    new.add_argument("--web-sha256")
    new.add_argument("--out", required=True)
    check = commands.add_parser("check", help="validate a manifest for one environment")
    check.add_argument("manifest")
    check.add_argument("--env", required=True)
    record = commands.add_parser("record", help="write the health record after a passed check")
    record.add_argument("manifest")
    record.add_argument("--env", required=True)
    record.add_argument("--out", required=True)
    promote = commands.add_parser("promote-check", help="refuse a promotion that breaks the order")
    promote.add_argument("manifest")
    promote.add_argument("--target", required=True)
    promote.add_argument("--source-record", required=True)
    same = commands.add_parser("same-release", help="refuse a server copy that differs from the archive")
    same.add_argument("archived")
    same.add_argument("server")
    field = commands.add_parser("field", help="print one top level field")
    field.add_argument("manifest")
    field.add_argument("name")
    env_check = commands.add_parser("env-check", help="validate every environment file")
    env_check.add_argument("env", choices=ORDER)
    env_show = commands.add_parser("env-show", help="print resolved non-secret settings as data")
    env_show.add_argument("env", choices=ORDER)
    approvers = commands.add_parser("approvers", help="print the Jenkins group that approves an environment")
    approvers.add_argument("env", choices=ORDER)
    images = commands.add_parser("images", help="print name=image lines")
    images.add_argument("manifest")
    pack = commands.add_parser("pack-deploy", help="copy the deploy files into a release folder")
    pack.add_argument("--from", dest="source", default=str(DEPLOY))
    pack.add_argument("--commit", required=True)
    pack.add_argument("release_folder")
    host_proxy = commands.add_parser("host-proxy", help="print the site blocks for the proxy of the server")
    host_proxy.add_argument("env", choices=ORDER)
    check_files = commands.add_parser("check-deploy", help="refuse changed or missing deploy files")
    check_files.add_argument("release_folder")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "new":
            components = {}
            for item in arguments.image:
                name, _, reference = item.partition("=")
                components[name] = {"image": reference}
            if arguments.web_file:
                components["panel"] = {"file": arguments.web_file, "sha256": arguments.web_sha256 or ""}
            manifest = new_manifest(arguments.kind, arguments.commit, arguments.build, components)
            check_manifest(manifest, FIRST)
            write_json(manifest, arguments.out)
        elif arguments.command == "check":
            check_manifest(read_json(arguments.manifest), arguments.env)
        elif arguments.command == "record":
            manifest = read_json(arguments.manifest)
            check_manifest(manifest, arguments.env)
            write_json(health_record(manifest, arguments.env), arguments.out)
        elif arguments.command == "promote-check":
            check_promotion(
                read_json(arguments.manifest), arguments.target, read_json(arguments.source_record)
            )
        elif arguments.command == "host-proxy":
            sys.stdout.write(host_proxy_text(arguments.env))
        elif arguments.command == "same-release":
            check_same_release(read_json(arguments.archived), read_json(arguments.server))
        elif arguments.command == "field":
            print(read_json(arguments.manifest)[arguments.name])
        elif arguments.command == "env-check":
            load_environments()
        elif arguments.command == "env-show":
            print(environment_text(load_environments()[arguments.env], quoted=False), end="")
        elif arguments.command == "approvers":
            print(approver_group(load_environments(), arguments.env))
        elif arguments.command == "pack-deploy":
            pack_deploy(arguments.source, arguments.release_folder, arguments.commit)
        elif arguments.command == "check-deploy":
            check_deploy(arguments.release_folder)
        elif arguments.command == "images":
            for name, component in sorted(read_json(arguments.manifest)["components"].items()):
                if "image" in component:
                    print(f"{name}={component['image']}")
    except (ValueError, KeyError, OSError) as error:
        print(f"release: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
