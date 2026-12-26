# SPDX-License-Identifier: MIT
"""CC-P353: obtain TLS certificates on demand only for verified custom domains.

Exercises the real edge configuration (`deploy/compose/Caddyfile`,
`deploy/compose/site.caddy.template`, `deploy/compose/site.tenantless.caddy.template`,
`deploy/remote/apply`) and runs an isolated local Docker Compose stack (`fs-cc-p353-*`) with:
- a fake ACME certificate authority (`acme_server` in the pinned Caddy 2.10.2 image) so no test
  ever contacts a public ACME server;
- a tenant container running the real `platform_core` custom domain verification and internal
  `/_internal/tls-domain` permission check (`platform_core.net.site_routing` and
  `platform_core.net.tls_domain`);
- the pinned Caddy 2.10.2 edge container serving `Caddyfile` and `site.caddy.template`.

Uses Compose `configs` from environment variables and an isolated project volume (just like
`deploy/parity/compose.yaml`) so the stack runs identically on Colima VMs without host folder
mounts and on Linux CI runners.

CC-P353-A: a verified custom domain is opened over HTTPS for the first time -> the edge asks the
           internal endpoint (200), obtains a certificate from the fake ACME server on demand,
           completes the TLS handshake with a certificate for that domain, and serves the site.
CC-P353-B: an unverified custom domain is opened over HTTPS -> the edge asks the internal
           endpoint (404), refuses the TLS handshake, and sends zero certificate order requests
           to the fake ACME server.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
COMPOSE = DEPLOY / "compose"
PLATFORM_APP = REPO / "apps" / "platform_core"
IDENTITY_DOCKERFILE = REPO / "identity" / "identity_sync" / "Dockerfile"
TENANT_DOCKERFILE = DEPLOY / "images" / "tenant.Dockerfile"

sys.dont_write_bytecode = True
if str(PLATFORM_APP) not in sys.path:
    sys.path.insert(0, str(PLATFORM_APP))


def pinned_image(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    if match is None:
        raise AssertionError(f"Could not find pinned image in {path}")
    return match.group(1)


CADDY_IMAGE = pinned_image(COMPOSE / "edge.yaml", r"^\s*image:\s*(caddy:\S+)$")
TENANT_BASE_IMAGE = pinned_image(TENANT_DOCKERFILE, r"^FROM\s+(frappe/erpnext:\S+)$")
PYTHON_SLIM_IMAGE = pinned_image(IDENTITY_DOCKERFILE, r"^FROM\s+(python@sha256:[0-9a-f]{64})$")


def allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def render_edge_caddyfile(acme_directory_url: str, acme_root_cert: str) -> str:
    """Render deploy/compose/Caddyfile with only the fake ACME CA injected for the trial."""
    lines = (COMPOSE / "Caddyfile").read_text(encoding="utf-8").splitlines()
    brace_index = lines.index("{")
    injected = [
        f"\tacme_ca {acme_directory_url}",
        f"\tacme_ca_root {acme_root_cert}",
    ]
    lines[brace_index + 1 : brace_index + 1] = injected
    return "\n".join(lines) + "\n"


def render_site_caddy(env_name: str, hosts: dict[str, str]) -> str:
    """Render deploy/compose/site.caddy.template identically to remote/apply."""
    rendered = (COMPOSE / "site.caddy.template").read_text(encoding="utf-8")
    replacements = (
        ("__ENV__", env_name),
        ("__BASE_HOST__", hosts["base"]),
        ("__ID_HOST__", hosts["id"]),
        ("__ID_API_HOST__", hosts["id_api"]),
        ("__PRESS_HOST__", hosts["press"]),
        ("__FIRST_SITE__", hosts["first_site"]),
        ("__TENANT_SITES__", hosts["first_site"]),
    )
    for token, host_name in replacements:
        rendered = rendered.replace(token, host_name)
    return rendered


def verify_custom_domain_in_sites(sites_dir: Path, site_name: str, custom_domain: str) -> None:
    """Run the real CC-74 DomainOwnership request + confirm flow to bind a custom domain."""
    from platform_core.tests import test_cc_74 as cc74

    case = cc74.DomainSiteCase("run")
    case.setUp()
    try:
        shutil.rmtree(sites_dir, ignore_errors=True)
        shutil.copytree(case.sites.path, sites_dir)
        site_folder = sites_dir / site_name
        site_folder.mkdir(parents=True, exist_ok=True)
        (site_folder / "site_config.json").write_text(
            json.dumps({"db_name": "_cc_p353"}),
            encoding="utf-8",
        )
        case.sites.path = sites_dir
        case.frappe.local.sites_path = sites_dir
        case.frappe.local.site = site_name

        challenge = case.endpoints.request_domain_verification(domain=custom_domain)
        if challenge.get("bound"):
            raise AssertionError("Fresh custom domain must not start bound")
        case.dns.txt[challenge["record_name"]] = [challenge["record_value"]]
        binding = case.endpoints.confirm_domain_verification(domain=custom_domain)
        if binding != {"domain": custom_domain, "bound": True}:
            raise AssertionError(f"Unexpected domain binding response: {binding!r}")
    finally:
        case.doCleanups()


def prepare_unverified_sites(
    sites_dir: Path, site_name: str, pending_domain: str
) -> dict[str, object]:
    """Create a tenant site and start (without confirming) a TXT challenge for pending_domain."""
    from platform_core.tests import test_cc_74 as cc74

    case = cc74.DomainSiteCase("run")
    case.setUp()
    try:
        shutil.rmtree(sites_dir, ignore_errors=True)
        shutil.copytree(case.sites.path, sites_dir)
        site_folder = sites_dir / site_name
        site_folder.mkdir(parents=True, exist_ok=True)
        (site_folder / "site_config.json").write_text(
            json.dumps({"db_name": "_cc_p353_b"}),
            encoding="utf-8",
        )
        case.sites.path = sites_dir
        case.frappe.local.sites_path = sites_dir
        case.frappe.local.site = site_name
        return case.endpoints.request_domain_verification(domain=pending_domain)
    finally:
        case.doCleanups()


def pack_tenant_bundle(sites_dir: Path) -> str:
    """Pack platform_core/net modules and bench sites into a base64 tar archive."""
    buffer = io.BytesIO()
    net_root = PLATFORM_APP / "platform_core" / "net"
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        init_info = tarfile.TarInfo("src/platform_core/__init__.py")
        init_bytes = b""
        init_info.size = 0
        archive.addfile(init_info, io.BytesIO(init_bytes))

        for net_file in ("__init__.py", "site_routing.py", "tls_domain.py"):
            source_bytes = (net_root / net_file).read_bytes()
            tar_entry = tarfile.TarInfo(f"src/platform_core/net/{net_file}")
            tar_entry.size = len(source_bytes)
            archive.addfile(tar_entry, io.BytesIO(source_bytes))

        for path in sorted(sites_dir.rglob("*")):
            if not path.is_file():
                continue
            rel_path = path.relative_to(sites_dir).as_posix()
            raw_bytes = path.read_bytes()
            tar_entry = tarfile.TarInfo(f"sites/{rel_path}")
            tar_entry.size = len(raw_bytes)
            archive.addfile(tar_entry, io.BytesIO(raw_bytes))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


TENANT_SERVER_SCRIPT = """\
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import types
from types import SimpleNamespace
from urllib.parse import parse_qsl
from wsgiref.simple_server import WSGIRequestHandler, make_server

RUNTIME_DIR = Path("/tmp/cc-p353-runtime")
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
BUNDLE_BYTES = base64.b64decode(os.environ["TENANT_BUNDLE_B64"])
with tarfile.open(fileobj=io.BytesIO(BUNDLE_BYTES), mode="r:gz") as archive:
    archive.extractall(RUNTIME_DIR, filter="data")

PLATFORM_ROOT = RUNTIME_DIR / "src"
SITES_DIR = RUNTIME_DIR / "sites"
ASK_LOG = Path("/shared/ask-requests.jsonl")
DEFAULT_SITE = os.environ["FIRST_SITE"]

sys.path.insert(0, str(PLATFORM_ROOT))

try:
    import frappe  # type: ignore
except ImportError:
    frappe = types.ModuleType("frappe")
    frappe.local = types.SimpleNamespace()
    sys.modules["frappe"] = frappe

try:
    from werkzeug.datastructures import MultiDict
    from werkzeug.exceptions import HTTPException
except ImportError:
    class MultiDict(dict):  # type: ignore[no-redef]
        def __init__(self, pairs=()):
            super().__init__()
            self._pairs = list(pairs)
            for key, entry in self._pairs:
                if key not in self:
                    self[key] = entry

        def getlist(self, key):
            return [entry for pair_key, entry in self._pairs if pair_key == key]

    class Response:
        def __init__(self, response=b"", status=200, content_type="text/plain; charset=utf-8"):
            if isinstance(response, str):
                self.body = response.encode("utf-8")
            else:
                self.body = bytes(response or b"")
            self.status_code = int(status)
            self.content_type = content_type

    class HTTPException(Exception):  # type: ignore[no-redef]
        def __init__(self, response=None):
            super().__init__()
            self.response = response

    class NotFound(HTTPException):
        def __init__(self):
            super().__init__(Response(b"", status=404))

    werkzeug_mod = types.ModuleType("werkzeug")
    exceptions_mod = types.ModuleType("werkzeug.exceptions")
    exceptions_mod.HTTPException = HTTPException
    exceptions_mod.NotFound = NotFound
    wrappers_mod = types.ModuleType("werkzeug.wrappers")
    wrappers_mod.Response = Response
    sys.modules["werkzeug"] = werkzeug_mod
    sys.modules["werkzeug.exceptions"] = exceptions_mod
    sys.modules["werkzeug.wrappers"] = wrappers_mod

from platform_core.net import site_routing, tls_domain  # noqa: E402


class QuietWsgiHandler(WSGIRequestHandler):
    def log_message(self, fmt, *args):
        return


def resolve_open_site(raw_host: str) -> str:
    normalized = site_routing.normalize_host(raw_host) or ""
    if normalized and site_routing.is_site_folder(SITES_DIR, normalized):
        return normalized
    owner = tls_domain.BenchDomainRegistry(SITES_DIR).owner_site(normalized)
    return owner or DEFAULT_SITE


def extract_headers(environ: dict) -> dict[str, str]:
    collected: dict[str, str] = {}
    for env_key, env_val in environ.items():
        if env_key.startswith("HTTP_"):
            header_name = "-".join(part.capitalize() for part in env_key[5:].split("_"))
            collected[header_name] = env_val
    return collected


def wsgi_app(environ, start_response):
    headers = extract_headers(environ)
    host_header = headers.get("Host", "")
    path_info = environ.get("PATH_INFO", "/")
    method = environ.get("REQUEST_METHOD", "GET")
    query_pairs = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
    remote_addr = environ.get("REMOTE_ADDR", "")

    req = SimpleNamespace(
        host=host_header,
        path=path_info,
        method=method,
        args=MultiDict(query_pairs),
        headers=headers,
        remote_addr=remote_addr,
    )
    open_site = resolve_open_site(host_header)
    frappe.local = SimpleNamespace(
        sites_path=SITES_DIR,
        site=open_site,
        request=req,
        cookie_manager=None,
    )

    status_code = 200
    content_type = "application/json"
    body_bytes = b""
    try:
        site_routing.pin_request_site()
        payload = {
            "site": frappe.local.request_site,
            "host": host_header,
            "path": path_info,
            "request_id": headers.get("X-Request-Id", ""),
        }
        body_bytes = json.dumps(payload).encode("utf-8")
    except HTTPException as http_stop:
        resp = getattr(http_stop, "response", None)
        if resp is None:
            status_code = int(getattr(http_stop, "code", 404) or 404)
            content_type = "text/plain; charset=utf-8"
            body_bytes = b""
        else:
            status_code = int(resp.status_code)
            content_type = getattr(resp, "content_type", None) or getattr(
                resp, "mimetype", "text/plain; charset=utf-8"
            )
            if hasattr(resp, "get_data"):
                body_bytes = resp.get_data()
            else:
                body_bytes = resp.body

    if path_info.startswith("/_internal"):
        record = {
            "method": method,
            "path": path_info,
            "query": dict(query_pairs),
            "host": host_header,
            "forwarded_for": headers.get("X-Forwarded-For", ""),
            "remote_addr": remote_addr,
            "status": status_code,
        }
        with ASK_LOG.open("a", encoding="utf-8") as log_stream:
            log_stream.write(json.dumps(record) + "\\n")

    reason = {200: "200 OK", 404: "404 Not Found"}.get(status_code, f"{status_code} Status")
    start_response(
        reason,
        [("Content-Type", content_type), ("Content-Length", str(len(body_bytes)))],
    )
    return [body_bytes]


if __name__ == "__main__":
    server = make_server("0.0.0.0", 8080, wsgi_app, handler_class=QuietWsgiHandler)
    server.serve_forever()
"""


class OnDemandTlsEdgeConfigTest(unittest.TestCase):
    """Static checks of the edge templates and deployment script for CC-P353."""

    def test_global_caddyfile_asks_the_internal_endpoint_before_certificate_issuance(self) -> None:
        caddy_text = (COMPOSE / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("on_demand_tls {", caddy_text)
        self.assertRegex(
            caddy_text,
            r"(?m)^\t\task http://127\.0\.0\.1:2020/_internal/tls-domain$",
        )
        inner_text = (COMPOSE / "Caddyfile.inner").read_text(encoding="utf-8")
        self.assertIn("auto_https off", inner_text)
        self.assertNotIn("on_demand", inner_text)

    def test_site_template_routes_custom_domains_with_on_demand_tls_and_blocks_external_ask(self) -> None:
        template = (COMPOSE / "site.caddy.template").read_text(encoding="utf-8")
        self.assertIn("https:// {", template)
        custom_block = re.search(r"(?ms)^https:// \{\n(.*?)^\}", template)
        self.assertIsNotNone(custom_block)
        custom_body = custom_block.group(1)
        self.assertIn("\timport security_headers\n", custom_body)
        self.assertIn("\trequest_header X-Request-Id {http.request.uuid}\n", custom_body)
        self.assertIn("\timport security_txt __ENV__\n", custom_body)
        self.assertRegex(custom_body, r"(?ms)^\ttls \{\n\t\ton_demand\n\t\}$")
        self.assertIn("@internal_tls path /_internal /_internal/*", custom_body)
        self.assertIn("\treverse_proxy __ENV__-tenant:8080\n", custom_body)

        tenant_block = re.search(r"(?ms)^__TENANT_SITES__ \{\n(.*?)^\}", template)
        self.assertIsNotNone(tenant_block)
        self.assertIn("@internal_tls path /_internal /_internal/*", tenant_block.group(1))

        loopback_ask = re.search(r"(?ms)^http://127\.0\.0\.1:2020 \{\n(.*?)^\}", template)
        self.assertIsNotNone(loopback_ask)
        ask_body = loopback_ask.group(1)
        self.assertIn("\tbind 127.0.0.1\n", ask_body)
        self.assertIn("path /_internal/tls-domain", ask_body)
        self.assertIn("header_up Host __FIRST_SITE__", ask_body)

        tenantless_text = (COMPOSE / "site.tenantless.caddy.template").read_text(encoding="utf-8")
        self.assertNotIn("on_demand", tenantless_text)
        self.assertNotIn("https:// {", tenantless_text)


class OnDemandTlsComposeStackTest(unittest.TestCase):
    """End-to-end Docker Compose stack trial (fs-cc-p353-*) with fake ACME and real platform_core."""

    def find_docker_cli(self) -> list[str] | None:
        configured = os.environ.get("EDGE_TEST_DOCKER")
        if configured:
            candidates = [shlex.split(configured)]
        else:
            docker_bin = shutil.which("docker")
            if docker_bin is None:
                return None
            candidates = [
                [docker_bin, "--context", "colima-factory"],
                [docker_bin, "--context", "colima"],
                [docker_bin],
            ]
        for cli in candidates:
            if not cli:
                continue
            try:
                version_check = subprocess.run(
                    [*cli, "compose", "version"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                daemon_check = subprocess.run(
                    [*cli, "info", "--format", "{{.ServerVersion}}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if version_check.returncode == 0 and daemon_check.returncode == 0:
                return cli
        return None

    def ensure_trial_images(self, docker_cli: list[str]) -> tuple[str, str] | None:
        """Return (tenant_image, python_executable) once Caddy and Python images are available."""
        caddy_present = (
            subprocess.run(
                [*docker_cli, "image", "inspect", CADDY_IMAGE],
                capture_output=True,
                timeout=30,
            ).returncode
            == 0
        )
        if not caddy_present:
            caddy_present = (
                subprocess.run(
                    [*docker_cli, "pull", CADDY_IMAGE],
                    capture_output=True,
                    timeout=300,
                ).returncode
                == 0
            )
        if not caddy_present:
            return None

        if (
            subprocess.run(
                [*docker_cli, "image", "inspect", TENANT_BASE_IMAGE],
                capture_output=True,
                timeout=30,
            ).returncode
            == 0
        ):
            return TENANT_BASE_IMAGE, "/home/frappe/frappe-bench/env/bin/python"

        slim_present = (
            subprocess.run(
                [*docker_cli, "image", "inspect", PYTHON_SLIM_IMAGE],
                capture_output=True,
                timeout=30,
            ).returncode
            == 0
        )
        if not slim_present:
            slim_present = (
                subprocess.run(
                    [*docker_cli, "pull", PYTHON_SLIM_IMAGE],
                    capture_output=True,
                    timeout=300,
                ).returncode
                == 0
            )
        if slim_present:
            return PYTHON_SLIM_IMAGE, "python3"
        return None

    def start_compose_trial(
        self,
        *,
        project_name: str,
        env_name: str,
        hosts: dict[str, str],
        extra_edge_aliases: tuple[str, ...],
        prepare_sites,
    ) -> dict[str, object]:
        docker_cli = self.find_docker_cli()
        images = self.ensure_trial_images(docker_cli) if docker_cli is not None else None
        if docker_cli is None or images is None:
            if os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("CI runner must execute the CC-P353 compose trial")
            self.skipTest("Docker Compose or pinned trial images are unavailable")

        tenant_image, python_bin = images
        work_dir = Path(tempfile.mkdtemp(prefix=f"{project_name}-"))
        self.addCleanup(shutil.rmtree, work_dir, True)

        sites_dir = work_dir / "sites"
        sites_dir.mkdir(parents=True, exist_ok=True)
        prepare_sites(sites_dir)
        tenant_bundle_b64 = pack_tenant_bundle(sites_dir)

        fake_acme_caddy = (
            "{\n"
            "\tadmin off\n"
            "\tlocal_certs\n"
            "}\n"
            "https://fake-acme:8443 {\n"
            "\ttls internal\n"
            "\tlog {\n"
            "\t\toutput file /shared/acme-access.jsonl\n"
            "\t\tformat json\n"
            "\t}\n"
            "\tacme_server\n"
            "}\n"
        )
        fake_acme_start = (
            "set -eu\n"
            "chmod 0777 /shared\n"
            "caddy run --config /etc/caddy/fake-acme.caddy --adapter caddyfile &\n"
            "acme_pid=$!\n"
            "for step in $(seq 1 80); do\n"
            "  if [ -s /data/caddy/pki/authorities/local/root.crt ]; then\n"
            "    cp /data/caddy/pki/authorities/local/root.crt /shared/fake-acme-root.crt\n"
            "    chmod 0644 /shared/fake-acme-root.crt\n"
            "    break\n"
            "  fi\n"
            "  sleep 0.2\n"
            "done\n"
            "wait $acme_pid\n"
        )
        edge_caddyfile = render_edge_caddyfile(
            "https://fake-acme:8443/acme/local/directory",
            "/shared/fake-acme-root.crt",
        )
        site_caddy = render_site_caddy(env_name, hosts)
        security_txt = "Contact: mailto:security@cc-p353.test\nExpires: 2027-12-31T00:00:00Z\n"

        https_port = allocate_loopback_port()
        all_aliases = [
            hosts["base"],
            hosts["id"],
            hosts["id_api"],
            hosts["press"],
            hosts["first_site"],
            *extra_edge_aliases,
        ]
        alias_lines = "\n".join(f"          - {alias_name}" for alias_name in all_aliases)

        compose_file = work_dir / "compose.yaml"
        compose_file.write_text(
            f"services:\n"
            f"  fake-acme:\n"
            f"    image: {CADDY_IMAGE}\n"
            f"    entrypoint: [\"sh\", \"/etc/caddy/fake-acme-start.sh\"]\n"
            f"    configs:\n"
            f"      - source: fake_acme_caddy\n"
            f"        target: /etc/caddy/fake-acme.caddy\n"
            f"      - source: fake_acme_start\n"
            f"        target: /etc/caddy/fake-acme-start.sh\n"
            f"    volumes:\n"
            f"      - shared:/shared\n"
            f"    healthcheck:\n"
            f"      test: [\"CMD\", \"sh\", \"-c\", \"test -s /shared/fake-acme-root.crt\"]\n"
            f"      interval: 1s\n"
            f"      timeout: 3s\n"
            f"      retries: 30\n"
            f"    networks:\n"
            f"      edge:\n"
            f"        aliases:\n"
            f"          - fake-acme\n"
            f"  tenant:\n"
            f"    image: {tenant_image}\n"
            f"    user: \"0:0\"\n"
            f"    entrypoint: [\"{python_bin}\", \"-B\", \"/app/tenant_server.py\"]\n"
            f"    environment:\n"
            f"      FIRST_SITE: {hosts['first_site']}\n"
            f"      TENANT_BUNDLE_B64: ${'{'}CCP353_TENANT_BUNDLE_B64{'}'}\n"
            f"    configs:\n"
            f"      - source: tenant_server\n"
            f"        target: /app/tenant_server.py\n"
            f"    volumes:\n"
            f"      - shared:/shared\n"
            f"    healthcheck:\n"
            f"      test: [\"CMD\", \"{python_bin}\", \"-c\", \"import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8080/', headers={{'Host': '{hosts['first_site']}'}}), timeout=3)\"]\n"
            f"      interval: 1s\n"
            f"      timeout: 3s\n"
            f"      retries: 30\n"
            f"    networks:\n"
            f"      edge:\n"
            f"        aliases:\n"
            f"          - {env_name}-tenant\n"
            f"  caddy:\n"
            f"    image: {CADDY_IMAGE}\n"
            f"    ports:\n"
            f"      - \"127.0.0.1:{https_port}:443\"\n"
            f"    environment:\n"
            f"      ATONOTA_ACME_EMAIL: ops@cc-p353.test\n"
            f"    configs:\n"
            f"      - source: edge_caddyfile\n"
            f"        target: /etc/caddy/Caddyfile\n"
            f"      - source: edge_site\n"
            f"        target: /etc/caddy/sites/{env_name}.caddy\n"
            f"      - source: security_txt\n"
            f"        target: /srv/web/{env_name}/.well-known/security.txt\n"
            f"    volumes:\n"
            f"      - shared:/shared:ro\n"
            f"    depends_on:\n"
            f"      fake-acme:\n"
            f"        condition: service_healthy\n"
            f"      tenant:\n"
            f"        condition: service_healthy\n"
            f"    networks:\n"
            f"      edge:\n"
            f"        aliases:\n"
            f"{alias_lines}\n"
            f"configs:\n"
            f"  fake_acme_caddy:\n"
            f"    environment: CCP353_FAKE_ACME_CADDY\n"
            f"  fake_acme_start:\n"
            f"    environment: CCP353_FAKE_ACME_START\n"
            f"  tenant_server:\n"
            f"    environment: CCP353_TENANT_SERVER\n"
            f"  edge_caddyfile:\n"
            f"    environment: CCP353_EDGE_CADDYFILE\n"
            f"  edge_site:\n"
            f"    environment: CCP353_EDGE_SITE\n"
            f"  security_txt:\n"
            f"    environment: CCP353_SECURITY_TXT\n"
            f"volumes:\n"
            f"  shared:\n"
            f"networks:\n"
            f"  edge: {{}}\n",
            encoding="utf-8",
        )

        compose_env = {
            **os.environ,
            "CCP353_FAKE_ACME_CADDY": fake_acme_caddy,
            "CCP353_FAKE_ACME_START": fake_acme_start,
            "CCP353_TENANT_SERVER": TENANT_SERVER_SCRIPT,
            "CCP353_TENANT_BUNDLE_B64": tenant_bundle_b64,
            "CCP353_EDGE_CADDYFILE": edge_caddyfile,
            "CCP353_EDGE_SITE": site_caddy,
            "CCP353_SECURITY_TXT": security_txt,
        }

        compose_cmd = [*docker_cli, "compose", "-p", project_name, "-f", str(compose_file)]
        self.addCleanup(
            lambda: subprocess.run(
                [*compose_cmd, "down", "--volumes", "--remove-orphans"],
                env=compose_env,
                capture_output=True,
                timeout=60,
            )
        )
        started = subprocess.run(
            [*compose_cmd, "up", "-d", "--wait", "--wait-timeout", "60"],
            env=compose_env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        if started.returncode != 0:
            logs = subprocess.run(
                [*compose_cmd, "logs"],
                env=compose_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.fail(
                f"Compose stack {project_name} failed to start:\n"
                f"{started.stdout}\n{started.stderr}\n{logs.stdout}\n{logs.stderr}"
            )

        root_ca_read = subprocess.run(
            [*compose_cmd, "exec", "-T", "fake-acme", "cat", "/shared/fake-acme-root.crt"],
            env=compose_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(root_ca_read.returncode, 0, root_ca_read.stderr)
        root_ca_file = work_dir / "fake-acme-root.crt"
        root_ca_file.write_text(root_ca_read.stdout, encoding="utf-8")

        # Wait until Caddy has finished obtaining proactive startup certificates for all 5 static hosts
        # so that zero background ACME orders remain in flight before the custom domain test starts.
        static_hosts = (
            hosts["base"],
            hosts["id"],
            hosts["id_api"],
            hosts["press"],
            hosts["first_site"],
        )
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            listed = subprocess.run(
                [*compose_cmd, "exec", "-T", "caddy", "find", "/data/caddy/certificates", "-name", "*.crt"],
                env=compose_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            cert_listing = listed.stdout
            if all(f"/{static_host}.crt" in cert_listing for static_host in static_hosts):
                break
            time.sleep(0.25)
        else:
            logs = subprocess.run(
                [*compose_cmd, "logs"],
                env=compose_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.fail(f"Static host certificates were not issued in time:\n{logs.stdout}\n{logs.stderr}")

        return {
            "compose_cmd": compose_cmd,
            "compose_env": compose_env,
            "https_port": https_port,
            "root_ca": root_ca_file,
        }

    @staticmethod
    def read_shared_jsonl(compose_cmd: list[str], compose_env: dict[str, str], container_path: str) -> list[dict]:
        completed = subprocess.run(
            [*compose_cmd, "exec", "-T", "fake-acme", "sh", "-c", f"cat {shlex.quote(container_path)} 2>/dev/null || true"],
            env=compose_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        entries = []
        for raw_line in completed.stdout.splitlines():
            stripped = raw_line.strip()
            if stripped:
                entries.append(json.loads(stripped))
        return entries

    @classmethod
    def count_acme_new_orders(cls, compose_cmd: list[str], compose_env: dict[str, str]) -> int:
        entries = cls.read_shared_jsonl(compose_cmd, compose_env, "/shared/acme-access.jsonl")
        return sum(
            1
            for entry in entries
            if "/new-order" in str((entry.get("request") or {}).get("uri", ""))
        )

    @staticmethod
    def https_get(
        port: int, server_name: str, path: str, root_ca: Path
    ) -> tuple[int, dict[str, str], str, dict]:
        tls_context = ssl.create_default_context(cafile=str(root_ca))
        with socket.create_connection(("127.0.0.1", port), timeout=15) as tcp_sock:
            with tls_context.wrap_socket(tcp_sock, server_hostname=server_name) as tls_sock:
                peer_cert = tls_sock.getpeercert()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                conn.sock = tls_sock
                conn.request("GET", path, headers={"Host": server_name, "Connection": "close"})
                resp = conn.getresponse()
                body_text = resp.read().decode("utf-8", errors="replace")
                resp_headers = {key.lower(): header_val for key, header_val in resp.getheaders()}
                return resp.status, resp_headers, body_text, peer_cert

    @staticmethod
    def stored_certificates(compose_cmd: list[str], compose_env: dict[str, str]) -> str:
        completed = subprocess.run(
            [*compose_cmd, "exec", "-T", "caddy", "find", "/data/caddy/certificates", "-type", "f"],
            env=compose_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return completed.stdout

    def test_cc_p353_a_verified_custom_domain_obtains_certificate_on_first_visit(self) -> None:
        env_name = "ccp353a"
        first_site = "company-a.app.cc-p353.test"
        verified_domain = "custom.company-a.cc-p353.test"
        hosts = {
            "base": "base-a.cc-p353.test",
            "id": "pass-a.id.cc-p353.test",
            "id_api": "api-a.id.cc-p353.test",
            "press": "press-a.cc-p353.test",
            "first_site": first_site,
        }

        trial = self.start_compose_trial(
            project_name="fs-cc-p353-a",
            env_name=env_name,
            hosts=hosts,
            extra_edge_aliases=(verified_domain,),
            prepare_sites=lambda sites_dir: verify_custom_domain_in_sites(
                sites_dir, first_site, verified_domain
            ),
        )
        compose_cmd = trial["compose_cmd"]
        compose_env = trial["compose_env"]
        https_port = int(trial["https_port"])
        root_ca = Path(trial["root_ca"])

        # Before the first visit, no certificate exists for the verified custom domain.
        self.assertNotIn(verified_domain, self.stored_certificates(compose_cmd, compose_env))
        orders_before = self.count_acme_new_orders(compose_cmd, compose_env)
        self.assertEqual(self.read_shared_jsonl(compose_cmd, compose_env, "/shared/ask-requests.jsonl"), [])

        # CC-P353-A: open the verified custom domain over HTTPS for the first time.
        status_code, resp_headers, body_text, peer_cert = self.https_get(
            https_port, verified_domain, "/panel-check", root_ca
        )

        self.assertEqual(status_code, 200, body_text)
        san_entries = peer_cert.get("subjectAltName", ())
        self.assertIn(("DNS", verified_domain), san_entries)
        self.assertIn("max-age=31536000", resp_headers.get("strict-transport-security", ""))
        self.assertEqual(resp_headers.get("x-content-type-options"), "nosniff")

        payload = json.loads(body_text)
        self.assertEqual(payload["site"], first_site)
        self.assertEqual(payload["host"], verified_domain)
        self.assertRegex(payload["request_id"], r"^[A-Za-z0-9-]{1,128}$")

        # The edge asked the internal endpoint first and obtained a certificate from fake ACME.
        ask_entries = self.read_shared_jsonl(compose_cmd, compose_env, "/shared/ask-requests.jsonl")
        self.assertEqual(len(ask_entries), 1, ask_entries)
        self.assertEqual(ask_entries[0]["path"], "/_internal/tls-domain")
        self.assertEqual(ask_entries[0]["query"], {"domain": verified_domain})
        self.assertEqual(ask_entries[0]["status"], 200)

        orders_after = self.count_acme_new_orders(compose_cmd, compose_env)
        self.assertEqual(orders_after, orders_before + 1)
        self.assertIn(f"/{verified_domain}.crt", self.stored_certificates(compose_cmd, compose_env))

    def test_cc_p353_b_unverified_custom_domain_requests_no_certificate(self) -> None:
        env_name = "ccp353b"
        first_site = "company-b.app.cc-p353.test"
        unverified_domain = "unverified.company-b.cc-p353.test"
        pending_domain = "pending.company-b.cc-p353.test"
        hosts = {
            "base": "base-b.cc-p353.test",
            "id": "pass-b.id.cc-p353.test",
            "id_api": "api-b.id.cc-p353.test",
            "press": "press-b.cc-p353.test",
            "first_site": first_site,
        }

        trial = self.start_compose_trial(
            project_name="fs-cc-p353-b",
            env_name=env_name,
            hosts=hosts,
            # Both domains resolve on the network to Caddy, so fake-acme WOULD validate HTTP-01 if
            # Caddy ever asked for a certificate. Only the internal ask check stops issuance.
            extra_edge_aliases=(unverified_domain, pending_domain),
            prepare_sites=lambda sites_dir: prepare_unverified_sites(
                sites_dir, first_site, pending_domain
            ),
        )
        compose_cmd = trial["compose_cmd"]
        compose_env = trial["compose_env"]
        https_port = int(trial["https_port"])
        root_ca = Path(trial["root_ca"])

        orders_before = self.count_acme_new_orders(compose_cmd, compose_env)

        # CC-P353-B: open both a completely unknown custom domain and an unconfirmed pending domain.
        for candidate in (unverified_domain, pending_domain):
            with self.subTest(domain=candidate):
                with self.assertRaises(ssl.SSLError):
                    self.https_get(https_port, candidate, "/panel-check", root_ca)

        # The internal endpoint answered 404 for both domains, and ZERO ACME orders were sent.
        ask_entries = self.read_shared_jsonl(compose_cmd, compose_env, "/shared/ask-requests.jsonl")
        asked_domains = [(entry["query"].get("domain"), entry["status"]) for entry in ask_entries]
        self.assertIn((unverified_domain, 404), asked_domains)
        self.assertIn((pending_domain, 404), asked_domains)

        orders_after = self.count_acme_new_orders(compose_cmd, compose_env)
        self.assertEqual(
            orders_after,
            orders_before,
            "Fake ACME received a certificate order for an unverified domain",
        )
        certs_after = self.stored_certificates(compose_cmd, compose_env)
        self.assertNotIn(unverified_domain, certs_after)
        self.assertNotIn(pending_domain, certs_after)

        # Public callers cannot probe /_internal/tls-domain through the edge either.
        ext_status, _ext_headers, _ext_body, _ext_cert = self.https_get(
            https_port,
            first_site,
            f"/_internal/tls-domain?domain={unverified_domain}",
            root_ca,
        )
        self.assertEqual(ext_status, 404)
        # The edge refused it directly, so the internal ask log did not grow.
        self.assertEqual(
            len(self.read_shared_jsonl(compose_cmd, compose_env, "/shared/ask-requests.jsonl")),
            len(ask_entries),
        )


if __name__ == "__main__":
    unittest.main()
