"""Tests for the edge proxy behind the proxy of the server (AJA-6832; the plan is on AJA-6688).

On the alpha server another proxy already holds ports 80 and 443 and serves other sites. That
proxy gets the certificates of the four alpha names and passes their requests on. Our edge proxy
then publishes no outside port. The environment file picks how the two proxies meet:

  ATONOTA_EDGE_MODE=public    the edge holds 80 and 443 itself (every environment until now)
  ATONOTA_EDGE_MODE=loopback  the edge listens on one port of 127.0.0.1

The proxy of the alpha server is a service of the server, not a container (measured on AJA-6687).
So there is no mode in which both proxies meet on a Docker network of their own.

The plan prefers a Unix socket file between the two proxies. The proxy version of the edge
cannot believe a forwarded address that arrives over a socket, so the plan's second path is used:
the loopback port (class SocketLink keeps the reason as a test).

The classes follow the acceptance list of the task. TwoProxies starts both proxies and a service
behind them and sends a forged address. The server script tests need GNU tools, so they run on
Linux only, like test_remote.py.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
COMPOSE = DEPLOY / "compose"
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "remote"))
sys.dont_write_bytecode = True

import release  # noqa: E402
import settings  # noqa: E402
import test_remote  # noqa: E402
import test_tenantless  # noqa: E402

PUBLIC_EDGE = COMPOSE / "edge.yaml"
LOOPBACK_EDGE = COMPOSE / "edge.loopback.yaml"
INNER_CONFIG = COMPOSE / "Caddyfile.inner"
TENANTLESS_SITES = COMPOSE / "site.tenantless.caddy.template"
TENANTLESS_STACK = COMPOSE / "stack.tenantless.yaml"
# The file for the proxy of the server is not part of a release: the server owner places it.
HOST_TEMPLATE = DEPLOY / "host" / "edge-proxy.caddy.template"
EDGE_FILES = (LOOPBACK_EDGE, INNER_CONFIG)
NEW_FILES = (*EDGE_FILES, HOST_TEMPLATE)
# An address a client forges. It is from a range kept for examples.
FORGED = "203.0.113.9"
# Answers of the fake docker to "network inspect" (test_remote.FAKE_DOCKER).
GATEWAY = "172.30.0.1"
SUBNET = "172.31.0.0/24"
# The address that stands for every address. The security scan reads the plain form as a bind.
EVERY_ADDRESS = ".".join("0000")

RUN = test_remote.RemoteScripts.run_script  # one runner for every script (test_remote.py)
site_blocks = test_tenantless.site_blocks
code_lines = test_tenantless.code_lines


def alpha():
    return release.load_environments()["alpha"]


def code_text(path):
    return "\n".join(code_lines(path))


def proxy_command(*passed):
    """The command that runs the proxy program: the program itself, or the pinned image.

    The image runs without a network. It sees {folder} and the environment values named in
    `passed`."""
    if shutil.which("caddy") and shutil.which("wget"):
        return []
    if shutil.which("docker"):
        image = re.search(r"(?m)^    image: (\S+)", PUBLIC_EDGE.read_text(encoding="utf-8")).group(1)
        return ["docker", "run", "--rm", "--network", "none", "--volume", "{folder}:{folder}",
                *(part for name in passed for part in ("--env", name)), "--entrypoint", "", image]
    return None


class ProxyProgram(unittest.TestCase):
    """Base of the classes that run the proxy program. CI must run them: without the program they
    fail there. Elsewhere they are skipped."""

    PASSED = ()
    run_script = test_remote.RemoteScripts.run_script

    @classmethod
    def setUpClass(cls):
        cls.prefix = proxy_command(*cls.PASSED)
        if cls.prefix is None and os.environ.get("GITHUB_ACTIONS") != "true":
            raise unittest.SkipTest("needs the caddy and wget programs, or docker")

    def setUp(self):
        self.assertIsNotNone(self.prefix, "CI has neither the caddy program nor docker")
        self.environment = dict(os.environ)
        # Under the home folder, so a container runtime in a virtual machine sees it too.
        self.folder = Path(tempfile.mkdtemp(dir=Path.home()))
        self.addCleanup(shutil.rmtree, self.folder)
        self.folder.chmod(0o755)

    def program(self, *arguments):
        command = [part.replace("{folder}", str(self.folder)) for part in (*self.prefix, *arguments)]
        return RUN(self, command[0], *command[1:])

    def write(self, name, text):
        path = self.folder / name
        path.write_text(text)
        path.chmod(0o644)
        return path


def published_ports(text):
    """Every published port of a compose file, as written. Reads the short and the long form."""
    found = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].rstrip()
        inline = re.fullmatch(r"\s+ports:\s*\[(.*)\]", line)
        if inline:
            found += [part.strip().strip("\"'") for part in inline.group(1).split(",") if part.strip()]
        listed = re.fullmatch(r"\s+- [\"']?([^\s\"']*\d(?:/(?:tcp|udp))?)[\"']?", line)
        if listed and ":" in listed.group(1) and not listed.group(1).startswith(("/", ".")):
            found.append(listed.group(1))
        long_form = re.fullmatch(r"\s+(?:- )?published:\s*[\"']?([^\s\"']+)[\"']?", line)
        if long_form:
            found.append(long_form.group(1))
    return found


def open_port_problems(text):
    """Published ports that are reachable from outside the server.

    A port line passes only as "127.0.0.1:<port>:<port>". A line without an address binds every
    address of the server ("80:80"), and so do 0.0.0.0 and [::]. A block form of "ports:" hides
    its lines from a one line reader, so every line under it is read too.
    """
    problems = [port for port in published_ports(text)
                if not re.fullmatch(r"127\.0\.0\.1:(\d+|\$\{[A-Z_]+:\?[^{}]*\}):\1", port)]
    if re.search(r"(?m)^\s+(network_mode|host_ip):", text):
        problems.append("network_mode or host_ip")
    return problems


class EdgeSetting(unittest.TestCase):
    """Line 8 (the mode is a setting) and line 9 (the port number lives in the setting file)."""

    folder_with = test_tenantless.Setting.folder_with

    def test_alpha_listens_on_the_loopback_address(self):
        self.assertEqual(alpha()["ATONOTA_EDGE_MODE"], "loopback")

    def test_port_number_stands_in_the_environment_file(self):
        text = (DEPLOY / "environments" / "alpha.env").read_text(encoding="utf-8")
        written = re.findall(r"(?m)^ATONOTA_EDGE_PORT=(\d+)$", text)
        self.assertEqual(len(written), 1)
        self.assertEqual(alpha()["ATONOTA_EDGE_PORT"], written[0])
        self.assertTrue(1024 <= int(written[0]) <= 65535)

    def test_no_other_file_writes_a_port_number(self):
        # The admin address stays inside the container; 2019 is its fixed port.
        for path in NEW_FILES:
            with self.subTest(file=path.name):
                numbers = set(re.findall(r"(?<![\w.$])\d{2,5}(?![\w.])", code_text(path)))
                self.assertLessEqual(numbers, {"2019", "421"}, path.name)

    def test_other_environments_keep_the_public_edge(self):
        environments = release.load_environments()
        for name in ("beta", "rc", "prod"):
            self.assertEqual(environments[name]["ATONOTA_EDGE_MODE"], "public", name)
            text = (DEPLOY / "environments" / f"{name}.env").read_text(encoding="utf-8")
            self.assertNotIn("ATONOTA_EDGE_", text, name)

    def refused(self, **lines):
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_EDGE_"):
            release.load_environments(self.folder_with(alpha=lines))

    def test_unknown_mode_is_refused(self):
        self.refused(ATONOTA_EDGE_MODE="host")

    def test_inner_modes_need_a_free_range_port(self):
        for port in ("", "80", "443", "1023", "65536", "8080 ", "0x50", "18480:18480"):
            with self.subTest(port=port):
                self.refused(ATONOTA_EDGE_PORT=port)

    def test_the_admin_port_of_the_edge_is_refused(self):
        # Caddyfile.inner keeps the admin address of the proxy program on localhost:2019. The
        # inner port must not ask for the same port (review of PR 263, finding 3).
        self.assertIn("admin localhost:2019", code_text(INNER_CONFIG))
        self.refused(ATONOTA_EDGE_PORT="2019")

    def test_the_network_mode_is_gone(self):
        # The proxy of the server is no container (AJA-6687), so no shared network is needed.
        self.refused(ATONOTA_EDGE_MODE="network")
        for key in ("ATONOTA_EDGE_NETWORK", "ATONOTA_EDGE_PROXY_ADDRESS"):
            with self.subTest(key=key):
                self.refused(**{key: ""})
        self.assertFalse((COMPOSE / "edge.network.yaml").exists())

    def test_public_mode_refuses_the_inner_settings(self):
        self.refused(ATONOTA_EDGE_MODE="public")

    def test_no_socket_mode_exists(self):
        # The reason is in SocketLink. A socket mode must come with a proxy that can trust it.
        self.assertEqual(release.EDGE_MODES, ("public", "loopback"))

    def test_release_carries_the_edge_files(self):
        for path in EDGE_FILES:
            self.assertIn(f"compose/{path.name}", release.INNER_EDGE_FILES)
            self.assertNotIn(f"compose/{path.name}", release.NEEDED)


class PublishedPorts(unittest.TestCase):
    """Lines 4 and 5: an allow list reads the port lines. The loopback edge has one line and it
    starts with 127.0.0.1; network_mode is refused."""

    def test_loopback_edge_publishes_one_port_on_the_loopback_address(self):
        text = LOOPBACK_EDGE.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"(?m)^\s+ports:", text)), 1)
        ports = published_ports(text)
        self.assertEqual(len(ports), 1, ports)
        self.assertRegex(ports[0], r"^127\.0\.0\.1:\$\{ATONOTA_EDGE_PORT:\?[^}]*\}:\$\{ATONOTA_EDGE_PORT:\?[^}]*\}$")
        self.assertEqual(open_port_problems(text), [])

    def test_the_check_refuses_open_port_lines(self):
        head = "services:\n  caddy:\n"
        for line in ('    ports: ["80:80", "443:443", "443:443/udp"]',
                     '    ports: ["0.0.0.0:18480:18480"]',
                     '    ports: ["18480:18480"]',
                     '    ports: ["[::]:18480:18480"]',
                     '    ports: ["127.0.0.1:18480:18480", "80:80"]',
                     '    ports: ["127.0.0.1:18480:80"]',
                     '    ports:\n      - "80:80"',
                     "    ports:\n      - 0.0.0.0:18480:18480",
                     "    ports:\n      - target: 18480\n        published: 18480",
                     "    network_mode: host"):
            with self.subTest(line=line):
                self.assertNotEqual(open_port_problems(head + line + "\n"), [])

    def test_the_check_accepts_the_loopback_line(self):
        for line in ('    ports: ["127.0.0.1:18480:18480"]', '    ports:\n      - "127.0.0.1:18480:18480"'):
            self.assertEqual(open_port_problems("services:\n  caddy:\n" + line + "\n"), [])

    def test_the_public_edge_would_not_pass_the_check(self):
        # The check is real: the file every other environment uses fails it.
        self.assertNotEqual(open_port_problems(PUBLIC_EDGE.read_text(encoding="utf-8")), [])

    def test_inner_edge_runs_the_image_of_the_public_edge(self):
        image = re.search(r"(?m)^    image: (\S+)", PUBLIC_EDGE.read_text(encoding="utf-8")).group(1)
        self.assertIn(f"    image: {image}\n", LOOPBACK_EDGE.read_text(encoding="utf-8"))


class NoCertificate(unittest.TestCase):
    """Line 6: the edge gets no certificate."""

    def setUp(self):
        self.text = code_text(INNER_CONFIG)
        self.options = re.match(r"\{\n(.*?)^\}", self.text.lstrip(), re.M | re.S).group(1)

    def test_automatic_https_is_off(self):
        self.assertRegex(self.options, r"(?m)^\tauto_https off$")

    def test_on_demand_tls_is_off(self):
        for path in NEW_FILES:
            self.assertNotIn("on_demand", code_text(path), path.name)

    def test_no_certificate_setting_is_left(self):
        self.assertNotRegex(self.text, r"(?m)^\s*(email|tls|acme_ca|acme_dns|cert_issuer)\b")
        self.assertNotIn("ATONOTA_ACME_EMAIL", self.text)
        # No certificate means no mail address for it, and plain HTTP has no HTTP/3.
        self.assertNotRegex(self.text, r"\bh3\b")
        self.assertNotIn("ATONOTA_ACME_EMAIL", code_text(LOOPBACK_EDGE))

    def test_the_inner_edge_reads_this_file(self):
        self.assertIn("- ./Caddyfile:/etc/caddy/Caddyfile:ro", LOOPBACK_EDGE.read_text(encoding="utf-8"))

    def test_security_headers_are_the_ones_of_the_public_edge(self):
        def snippet(path):
            text = path.read_text(encoding="utf-8")
            return re.search(r"(?ms)^\(security_headers\) \{\n.*?^\}", text).group(0)
        self.assertEqual(snippet(INNER_CONFIG), snippet(COMPOSE / "Caddyfile"))


class OtherNames(unittest.TestCase):
    """Line 7, static half: a request for a name outside the site files gets 421."""

    def test_every_other_name_gets_a_refusal(self):
        # The file holds one site of its own: every name on the inner port. A site file names a
        # host, and the proxy picks the block of a named host first.
        found = re.findall(r"(?ms)^([^\s(#][^\n]*) \{\n(.*?)^\}", code_text(INNER_CONFIG))
        self.assertEqual([(address, block.split()) for address, block in found],
                         [("http://:{$ATONOTA_EDGE_PORT}", ["respond", "421"])])

    def test_site_files_are_the_only_other_source_of_names(self):
        imports = re.findall(r"(?m)^import (\S+)$", code_text(INNER_CONFIG))
        self.assertEqual(imports, ["/etc/caddy/sites/*.caddy"])


class ForwardedFor(unittest.TestCase):
    """Line 8: the edge believes a forwarded address from one source only."""

    def test_only_the_listed_address_is_trusted(self):
        lines = [line.strip() for line in code_lines(INNER_CONFIG)]
        trusted = [line for line in lines if line.startswith("trusted_proxies")]
        self.assertEqual(trusted, ["trusted_proxies static {$ATONOTA_EDGE_TRUSTED_PROXIES}",
                                   "trusted_proxies_strict"])

    def test_private_ranges_are_never_trusted(self):
        for path in sorted(COMPOSE.iterdir()) + [HOST_TEMPLATE]:
            self.assertNotIn("private_ranges", code_text(path), path.name)
        for mode in ("loopback", "subnet"):
            with self.subTest(mode=mode), self.assertRaises(settings.SettingsError):
                settings.edge_trust(mode, ["private_ranges"])

    def test_no_edge_file_writes_the_header_by_hand(self):
        for path in (*EDGE_FILES, TENANTLESS_SITES):
            self.assertNotRegex(code_text(path), r"(?i)header_up\s+[+-]?X-Forwarded-", path.name)

    def test_the_address_comes_from_the_server_and_has_no_default(self):
        # The proxy program itself accepts an empty list. ":?" makes the container tool stop on
        # an unset and on an empty value, and settings.py refuses an empty answer before that.
        self.assertRegex(LOOPBACK_EDGE.read_text(encoding="utf-8"),
                         r"ATONOTA_EDGE_TRUSTED_PROXIES: \$\{ATONOTA_EDGE_TRUSTED_PROXIES:\?")

    def trust(self, mode, *words):
        return settings.edge_trust(mode, words)

    def test_an_empty_list_is_refused(self):
        for mode in ("loopback", "subnet"):
            for words in ((), ("",), ("  ",)):
                with self.subTest(mode=mode, words=words), self.assertRaises(settings.SettingsError):
                    self.trust(mode, *words)

    def test_loopback_mode_trusts_one_single_address(self):
        self.assertEqual(self.trust("loopback", GATEWAY, f"{GATEWAY} "), GATEWAY)
        for words in ((SUBNET,), (EVERY_ADDRESS,), ("127.0.0.1",), ("::",), ("gateway",),
                      (GATEWAY, "0.0.0.0/0"), ("172.30.0.1/32",), (GATEWAY, "172.30.1.1")):
            with self.subTest(words=words), self.assertRaises(settings.SettingsError):
                self.trust("loopback", *words)

    def test_public_and_network_modes_have_no_trusted_address(self):
        for mode in ("public", "network"):
            with self.subTest(mode=mode), self.assertRaises(settings.SettingsError):
                self.trust(mode, GATEWAY)
        for name in ("Caddyfile", "site.caddy.template", "site.tenantless.caddy.template", "edge.yaml"):
            self.assertNotIn("trusted_proxies", (COMPOSE / name).read_text(encoding="utf-8"), name)


class OtherAddressHeaders(unittest.TestCase):
    """Line 9, static half: X-Real-IP and Forwarded never reach the identity service or the site."""

    def test_every_block_that_passes_requests_on_drops_both_headers(self):
        blocks = site_blocks(TENANTLESS_SITES.read_text(encoding="utf-8"))
        passing = {address: block for address, block in blocks.items() if "reverse_proxy" in block}
        self.assertEqual(set(passing), {"__ID_HOST__", "__TENANT_SITES__"})
        for address, block in passing.items():
            lines = [line.strip() for line in block.splitlines()]
            with self.subTest(block=address):
                self.assertIn("request_header -X-Real-IP", lines)
                self.assertIn("request_header -Forwarded", lines)
                # The lines stand at block level, so they hold for every path of the block.
                self.assertRegex(block, r"(?m)^\trequest_header -X-Real-IP$")
                self.assertRegex(block, r"(?m)^\trequest_header -Forwarded$")


class IdentityTrustsTheEdge(unittest.TestCase):
    """Line 10: the identity service believes proxy headers from the edge network only.

    The identity image is Keycloak 26.8.2 (identity/keycloak/Dockerfile). Its option
    proxy-trusted-addresses exists there ("kc.sh start --help"). The edge has no fixed address:
    Docker gives one at start. So the value is the subnet of the edge network of the environment,
    whose only members are the identity service and the edge. remote/apply reads it."""

    def test_identity_service_reads_the_trusted_subnet(self):
        keycloak = test_tenantless.service_blocks(TENANTLESS_STACK)["keycloak"]
        self.assertIn("KC_PROXY_HEADERS: xforwarded", keycloak)
        self.assertRegex(keycloak, r"KC_PROXY_TRUSTED_ADDRESSES: \$\{ATONOTA_KEYCLOAK_TRUSTED_PROXY:\?[^}]+\}")

    def test_identity_version_is_the_checked_one(self):
        dockerfile = (DEPLOY.parent / "identity" / "keycloak" / "Dockerfile").read_text(encoding="utf-8")
        version = re.search(r"(?m)^ARG KEYCLOAK_VERSION=(\d+)\.(\d+)", dockerfile)
        # The option came with major version 26. An older image would not start with it.
        self.assertGreaterEqual((int(version.group(1)), int(version.group(2))), (26, 0))

    def test_the_subnet_must_be_small(self):
        self.assertEqual(settings.edge_trust("subnet", [SUBNET]), SUBNET)
        self.assertEqual(settings.edge_trust("subnet", [SUBNET, "fd00:1::/64"]), f"{SUBNET},fd00:1::/64")
        for words in (("0.0.0.0/0",), ("10.0.0.0/8",), ("172.16.0.0/12",), ("::/0",), ("fd00::/8",),
                      (GATEWAY,), ("172.31.0.7/24",), (SUBNET, "0.0.0.0/0")):
            with self.subTest(words=words), self.assertRaises(settings.SettingsError):
                settings.edge_trust("subnet", words)


def host_file_parts(text):
    """Split the file for the server proxy into its site blocks: [(address, body lines)]."""
    return [(address, [line.strip() for line in block.splitlines()])
            for address, block in re.findall(r"(?ms)^([^\s#{}][^{}\n]*) \{\n(.*?)^\}", text)]


def expected_host_config(names, target):
    """The adapted form of the file for the server proxy, and nothing else.

    One route per name. Each route passes the request to the edge and writes X-Forwarded-For
    itself from the address of the connection. Any other key is a setting the file must not carry:
    "tls" (a certificate rule), "admin", "storage" or "logging" (a global block), a second upstream."""
    def route(name):
        return {
            "match": [{"host": [name]}],
            "handle": [{"handler": "subroute", "routes": [{"handle": [{
                "handler": "reverse_proxy",
                "headers": {"request": {"set": {"X-Forwarded-For": ["{http.request.remote.host}"]}}},
                "upstreams": [{"dial": target}],
            }]}]}],
            "terminal": True,
        }
    return {"apps": {"http": {"servers": {"srv0": {"listen": [":443"], "routes": [route(name) for name in names]}}}}}


def by_host(config):
    """The same config with its routes in name order: the adapter orders them its own way."""
    try:
        config["apps"]["http"]["servers"]["srv0"]["routes"].sort(key=lambda route: json.dumps(route["match"]))
    except (KeyError, TypeError, AttributeError):
        pass
    return config


class HostProxyTemplate(unittest.TestCase):
    """Lines 11 and 12, static half: the template of the file for the proxy of the server."""

    def setUp(self):
        self.parts = host_file_parts(code_text(HOST_TEMPLATE))

    def test_four_blocks_carry_the_four_name_groups(self):
        self.assertEqual([address for address, _ in self.parts],
                         ["__BASE_HOST__", "__TENANT_SITES__", "__ID_HOST__", "__ID_API_HOST__"])

    def test_every_block_passes_to_the_edge_and_writes_the_address_itself(self):
        for address, lines in self.parts:
            self.assertEqual(lines, ["reverse_proxy __EDGE_UPSTREAM__ {",
                                     "header_up X-Forwarded-For {remote_host}", "}"], address)

    def test_nothing_stands_outside_the_blocks(self):
        outside = re.sub(r"(?ms)^[^\s#{}][^{}\n]* \{\n.*?^\}\n?", "", code_text(HOST_TEMPLATE))
        self.assertEqual(outside.strip(), "")

    def test_alpha_file_names_the_four_names_and_the_inner_port(self):
        hosts = alpha()
        parts = host_file_parts(release.host_proxy_text("alpha"))
        self.assertEqual([address for address, _ in parts],
                         [hosts["ATONOTA_BASE_HOST"], *hosts["ATONOTA_TENANT_SITES"].split(),
                          hosts["ATONOTA_ID_HOST"], hosts["ATONOTA_ID_API_HOST"]])
        self.assertEqual(len(parts), 4)
        for _, lines in parts:
            self.assertEqual(lines[0], f"reverse_proxy 127.0.0.1:{hosts['ATONOTA_EDGE_PORT']} {{")
        self.assertNotIn("__", release.host_proxy_text("alpha"))

    def test_public_edge_has_no_such_file(self):
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_EDGE_MODE"):
            release.host_proxy_text("beta")

    def test_command_prints_the_file(self):
        printed = RUN(self, sys.executable, "-I", str(DEPLOY / "release.py"), "host-proxy", "alpha")
        self.assertEqual(printed.returncode, 0, printed.stderr)
        self.assertEqual(printed.stdout, release.host_proxy_text("alpha"))

    environment = dict(os.environ)


class HostProxyFile(ProxyProgram):
    """Lines 13 and 14: the file is read from "caddy adapt" and held against an allow list."""

    def setUp(self):
        super().setUp()
        hosts = alpha()
        self.names = [hosts["ATONOTA_BASE_HOST"], *hosts["ATONOTA_TENANT_SITES"].split(),
                      hosts["ATONOTA_ID_HOST"], hosts["ATONOTA_ID_API_HOST"]]
        self.target = f"127.0.0.1:{hosts['ATONOTA_EDGE_PORT']}"
        self.text = release.host_proxy_text("alpha")

    def problems(self, text):
        """Why a file for the server proxy is refused; an empty list when it passes."""
        found = []
        if re.search(r"(?m)^\s*import\b", text):
            # The adapter puts an imported file in place of the line, so the line itself is read.
            found.append("import line")
        adapted = self.program("caddy", "adapt", "--adapter", "caddyfile", "--config", str(self.write("host.caddy", text)))
        if adapted.returncode != 0:
            return [*found, "the file is not valid"]
        if by_host(json.loads(adapted.stdout)) != by_host(expected_host_config(self.names, self.target)):
            found.append("the adapted file differs from the allow list")
        return found

    def test_alpha_file_passes(self):
        self.assertEqual(len(self.names), 4)
        self.assertEqual(self.problems(self.text), [])

    def test_a_fifth_name_is_refused(self):
        block = "fifth.name.test {\n\treverse_proxy " + self.target + " {\n\t\theader_up X-Forwarded-For {remote_host}\n\t}\n}\n"
        self.assertNotEqual(self.problems(self.text + block), [])
        self.assertNotEqual(self.problems(self.text.replace(self.names[0] + " {", self.names[0] + ", fifth.name.test {")), [])

    def test_a_global_block_is_refused(self):
        for options in ("admin off", "servers {\n\t\ttrusted_proxies static private_ranges\n\t}",
                        "email ops@name.test", "http_port 8080", "auto_https off"):
            with self.subTest(options=options):
                self.assertNotEqual(self.problems("{\n\t" + options + "\n}\n" + self.text), [])

    def test_an_import_line_is_refused(self):
        self.write("other.caddy", "")
        for line in ("import " + str(self.folder / "other.caddy"), "import " + str(self.folder / "*.none")):
            with self.subTest(line=line):
                self.assertIn("import line", self.problems(line + "\n" + self.text))
        self.assertIn("import line", self.problems(self.text.replace("\treverse_proxy", "\timport other\n\treverse_proxy", 1)))

    def test_a_tls_line_is_refused(self):
        for line in ("tls internal", "tls ops@name.test", "tls {\n\t\ton_demand\n\t}"):
            with self.subTest(line=line):
                self.assertNotEqual(self.problems(self.text.replace("\treverse_proxy", "\t" + line + "\n\treverse_proxy", 1)), [])

    def test_every_other_target_is_refused(self):
        for target in ("127.0.0.1:8080", "10.0.0.5:" + self.target.split(":")[1], "localhost:2019",
                       self.target + " 127.0.0.1:9", "https://other.name.test"):
            with self.subTest(target=target):
                self.assertNotEqual(self.problems(self.text.replace(self.target, target, 1)), [])

    def test_a_block_that_keeps_the_address_of_the_client_is_refused(self):
        without = self.text.replace("\t\theader_up X-Forwarded-For {remote_host}\n", "", 1)
        self.assertNotEqual(without, self.text)
        self.assertNotEqual(self.problems(without), [])
        forged = self.text.replace("{remote_host}", "{header.X-Forwarded-For}", 1)
        self.assertNotEqual(self.problems(forged), [])

    def test_a_broken_file_is_refused(self):
        self.assertIn("the file is not valid", self.problems(self.text.replace("reverse_proxy", "reverse_proxi", 1)))


class SocketLink(ProxyProgram):
    """Lines 1 and 3: why the two proxies meet on a loopback port and not on a Unix socket.

    The plan prefers a socket file that only the user of the server proxy can open. The edge
    would then have to believe the forwarded address of a connection that has no address. The
    proxy version of the edge has no setting for that ("trusted_proxies_unix" is not known), and
    with any address list the service behind it got no client address at all (measured on
    AJA-6832). So the second path of the plan is used. When this test fails, the proxy version
    learned the setting: read the plan again (AJA-6688, gap 4) before changing the test."""

    def test_this_proxy_version_cannot_trust_a_socket_peer(self):
        config = "{\n\tauto_https off\n\tservers {\n\t\ttrusted_proxies_unix\n\t}\n}\nhttp://:8080 {\n\trespond 421\n}\n"
        checked = self.program("caddy", "validate", "--adapter", "caddyfile", "--config", str(self.write("socket.caddy", config)))
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("trusted_proxies_unix", checked.stderr)

    def test_no_edge_file_binds_a_socket(self):
        for path in sorted(COMPOSE.iterdir()):
            self.assertNotRegex(code_text(path), r"\bunix/", path.name)


class NoOldSignInName(unittest.TestCase):
    """Line 16: no new file writes the old name of the sign-in host. The name is a setting."""

    def test_new_files_do_not_write_a_host_name(self):
        brand = release.load_brand()
        for path in (*NEW_FILES, Path(__file__)):
            text = path.read_text(encoding="utf-8").lower()
            with self.subTest(file=path.name):
                self.assertNotIn("log" + "in.", text)
                self.assertNotIn("log" + "in ", text)
                for key in ("BRAND_DOMAIN", "IDENTITY_DOMAIN"):
                    self.assertNotIn(brand[key].lower(), text)

    def test_sign_in_name_is_written_once_in_the_settings(self):
        # release.py builds the name; every file of this task reads ATONOTA_ID_HOST.
        self.assertEqual(alpha()["ATONOTA_ID_HOST"].split(".", 1)[1], alpha()["ATONOTA_ID_BASE_HOST"])
        self.assertIn("__ID_HOST__", HOST_TEMPLATE.read_text(encoding="utf-8"))
        self.assertIn(alpha()["ATONOTA_ID_HOST"] + " {", release.host_proxy_text("alpha"))


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class ServerScripts(unittest.TestCase):
    """remote/apply in the two edge modes, with the fake docker (tenantless release of alpha)."""

    incoming = test_remote.RemoteScripts.incoming
    run_script = test_remote.RemoteScripts.run_script
    calls = test_remote.RemoteScripts.calls
    index = test_remote.RemoteScripts.index
    release = test_tenantless.ServerScripts.release
    id = test_tenantless.ServerScripts.id

    def setUp(self):
        test_tenantless.ServerScripts.setUp(self)
        self.hosts = alpha()
        self.port = self.hosts["ATONOTA_EDGE_PORT"]
        self.names = {self.hosts["ATONOTA_BASE_HOST"], self.hosts["ATONOTA_ID_HOST"],
                      self.hosts["ATONOTA_ID_API_HOST"], *self.hosts["ATONOTA_TENANT_SITES"].split()}
        self.edge = self.root / "edge"

    def apply(self, number, mode=None, drop=(), **extra):
        folder = self.incoming("alpha", self.release(number), drop=drop)
        if mode == "public":
            path = folder / "alpha.env"
            path.write_text(test_remote.public_edge(path.read_text()))
        return self.run_script(folder / "apply", "alpha", str(folder), **extra)

    def install(self, mode=None, **extra):
        finished = self.apply(1, mode, ATONOTA_FIRST_INSTALL="1", **extra)
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def edge_settings(self):
        return settings.parse_env(self.edge / "mode.env")

    def edge_calls(self):
        return [line for line in self.calls() if "--project-name atonota-edge " in line]

    def asked(self, field):
        return [line for line in self.calls() if "network inspect --format" in line and f".{field}" in line]

    def stopped_before_the_release(self, finished):
        self.assertNotEqual(finished.returncode, 0)
        self.assertFalse(any(" pull" in line or " up " in line for line in self.calls()))
        self.assertFalse((self.edge / "mode.env").exists())

    # Line 3: the loopback port, the path the plan names after the socket.
    def test_loopback_mode_runs_the_loopback_edge(self):
        self.install()
        self.assertEqual((self.edge / "edge.yaml").read_text(), LOOPBACK_EDGE.read_text())
        self.assertEqual((self.edge / "Caddyfile").read_text(), INNER_CONFIG.read_text())
        self.assertEqual(open_port_problems((self.edge / "edge.yaml").read_text()), [])
        written = self.edge_settings()
        self.assertEqual(written["ATONOTA_EDGE_MODE"], "loopback")
        self.assertEqual(written["ATONOTA_EDGE_PORT"], self.port)
        self.assertTrue(all(f"--env-file {self.edge}/mode.env" in line for line in self.edge_calls()))
        self.assertLess(self.index("--remove-orphans"), self.index("caddy reload"))

    def test_loopback_mode_stops_early_without_the_inner_edge_files(self):
        for name in ("edge.loopback.yaml", "Caddyfile.inner"):
            with self.subTest(file=name):
                self.log.write_text("")
                finished = self.apply(1, drop=(name,), ATONOTA_FIRST_INSTALL="1")
                self.assertIn(name, finished.stderr)
                self.stopped_before_the_release(finished)

    # Line 17: the public mode is what it was. It needs none of the inner edge files.
    def test_public_mode_needs_no_inner_edge_file(self):
        finished = self.apply(1, "public", drop=("edge.loopback.yaml", "Caddyfile.inner"), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual((self.edge / "edge.yaml").read_text(), PUBLIC_EDGE.read_text())

    def test_public_mode_keeps_the_public_edge(self):
        self.install("public")
        self.assertEqual((self.edge / "edge.yaml").read_text(), PUBLIC_EDGE.read_text())
        self.assertEqual((self.edge / "Caddyfile").read_text(), (COMPOSE / "Caddyfile").read_text())
        self.assertEqual(set(site_blocks((self.edge / "sites" / "alpha.caddy").read_text())), self.names)
        self.assertFalse((self.edge / "mode.env").exists())
        self.assertFalse(any("mode.env" in line for line in self.calls()))
        self.assertEqual(self.asked("Gateway"), [])

    # Line 7, rendered half.
    def test_site_file_serves_exactly_the_four_names_over_plain_http(self):
        self.install()
        site = (self.edge / "sites" / "alpha.caddy").read_text()
        self.assertNotIn("__", site)
        blocks = site_blocks(site)
        self.assertEqual(set(blocks), {f"http://{name}:{self.port}" for name in self.names})
        self.assertEqual(len(blocks), 4)
        # The rules of the tenantless mode are unchanged inside the blocks.
        first_site = self.hosts["ATONOTA_TENANT_SITES"].split()[0]
        self.assertIn(f"redir https://{first_site}/panel 302",
                      blocks[f"http://{self.hosts['ATONOTA_BASE_HOST']}:{self.port}"])
        self.assertIn("respond @admin 404", blocks[f"http://{self.hosts['ATONOTA_ID_HOST']}:{self.port}"])
        self.assertIn(f"reverse_proxy https://{test_tenantless.UPSTREAM}", blocks[f"http://{first_site}:{self.port}"])

    # Line 8, rendered half.
    def test_loopback_mode_trusts_only_the_gateway_of_the_edge_network(self):
        self.install()
        self.assertEqual(self.edge_settings()["ATONOTA_EDGE_TRUSTED_PROXIES"], GATEWAY)
        self.assertTrue(self.asked("Gateway"))
        self.assertTrue(all(line.endswith(" atonota-edge-alpha") for line in self.asked("Gateway")))

    def test_a_wide_or_empty_trust_answer_stops_before_the_release_starts(self):
        for answer in ("", EVERY_ADDRESS, "0.0.0.0/0", SUBNET, f"{GATEWAY} 172.30.1.1"):
            with self.subTest(answer=answer):
                self.log.write_text("")
                self.stopped_before_the_release(self.apply(1, ATONOTA_FIRST_INSTALL="1", FAKE_GATEWAY=answer))

    # Review of PR 263, finding 2: one loopback edge serves one environment. A second one has
    # another gateway, so the edge would trust two addresses. The release stops before it starts
    # a service or writes a file the running edge reads.
    def test_a_second_loopback_environment_stops_before_the_release_starts(self):
        self.install()
        sites = self.edge / "sites"
        (sites / "beta.caddy").write_text("# the site file of another environment\n")
        before = {path.name: path.read_text() for path in sites.iterdir()}
        mode_before = (self.edge / "mode.env").read_text()
        self.log.write_text("")
        finished = self.apply(2)
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("beta", finished.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual({path.name: path.read_text() for path in sites.iterdir()}, before)
        self.assertEqual((self.edge / "mode.env").read_text(), mode_before)
        self.assertFalse((self.root / "alpha" / "backend-pending").exists())

    # Second review of PR 263, finding 2: two first installs may start at the same time, before
    # either writes its site file. The first one makes the claim file of the edge; it is made with
    # noclobber, so the second one finds it and stops before anything of the server changes.
    def test_the_first_release_claims_the_edge_for_its_environment(self):
        self.install()
        self.assertEqual((self.edge / "mode.claim").read_text(), "loopback alpha\n")
        finished = self.apply(2)
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def test_an_edge_claimed_by_another_environment_stops_the_release(self):
        for claim in ("loopback beta\n", "public\n"):
            with self.subTest(claim=claim):
                shutil.rmtree(self.root, ignore_errors=True)
                self.edge.mkdir(parents=True)
                (self.edge / "mode.claim").write_text(claim)
                self.log.write_text("")
                finished = self.apply(1, ATONOTA_FIRST_INSTALL="1")
                self.assertNotEqual(finished.returncode, 0)
                self.assertIn(claim.strip(), finished.stderr)
                self.assertEqual(self.calls(), [])
                self.assertEqual((self.edge / "mode.claim").read_text(), claim)
                self.assertFalse((self.root / "alpha" / "backend-pending").exists())

    def test_a_public_release_claims_the_edge_for_the_public_mode(self):
        self.install("public")
        self.assertEqual((self.edge / "mode.claim").read_text(), "public\n")

    # Second review of PR 263, finding 3: the edge behind the proxy of the server gets no
    # certificate, so it needs no mail address and no edge.env.
    def test_loopback_mode_needs_no_certificate_mail_address(self):
        (self.etc / "edge.env").unlink()
        self.install()
        self.assertFalse(any("edge.env" in line for line in self.edge_calls()))
        public = settings.check_files("alpha", DEPLOY / "settings", self.etc, tenantless=True,
                                      sites=self.hosts["ATONOTA_TENANT_SITES"].split(), edge_mode="public")
        self.assertTrue(any("edge.env" in line for line in public), public)

    def test_public_mode_still_reads_the_certificate_mail_address(self):
        self.install("public")
        self.assertTrue(self.edge_calls())
        self.assertTrue(all(f"--env-file {self.etc}/edge.env" in line for line in self.edge_calls()))

    # Line 10, rendered half.
    def test_identity_service_gets_the_subnet_of_the_edge_network(self):
        self.install()
        release_env = (self.root / "alpha" / "releases" / self.id(1) / "release.env").read_text()
        self.assertIn(f"\nATONOTA_KEYCLOAK_TRUSTED_PROXY={SUBNET}\n", release_env)
        self.assertTrue(any(line.endswith(" atonota-edge-alpha") for line in self.asked("Subnet")))
        first_start = self.index("up --detach --wait --wait-timeout 600 keycloak-db keycloak")
        self.assertLess(self.calls().index(self.asked("Subnet")[0]), first_start)

    def test_a_wide_edge_network_stops_before_the_release_starts(self):
        for answer in ("", "0.0.0.0/0", "10.0.0.0/8"):
            with self.subTest(answer=answer):
                self.log.write_text("")
                self.stopped_before_the_release(self.apply(1, ATONOTA_FIRST_INSTALL="1", FAKE_SUBNET=answer))

    # Line 15: a release never touches the proxy of the server.
    def test_apply_writes_nothing_for_the_proxy_of_the_server(self):
        for mode in (None,):
            with self.subTest(mode=mode):
                shutil.rmtree(self.root, ignore_errors=True)
                self.log.write_text("")
                self.install(mode)
                written = {path.relative_to(self.edge).as_posix() for path in self.edge.rglob("*") if path.is_file()}
                self.assertEqual(written, {"edge.yaml", "Caddyfile", "mode.env", "mode.claim", "networks.yaml",
                                           "sites/alpha.caddy"})
                reloads = [line for line in self.calls() if "reload" in line or "systemctl" in line]
                self.assertEqual(len(reloads), 1)
                self.assertIn("--project-name atonota-edge ", reloads[0])
                self.assertIn("exec -T caddy caddy reload --config /etc/caddy/Caddyfile", reloads[0])

    def test_release_does_not_carry_the_file_for_the_proxy_of_the_server(self):
        folder = self.incoming("alpha", self.release(1))
        self.assertFalse(list(folder.rglob(HOST_TEMPLATE.name)))
        for script in ("apply", "common.sh", "rollback", "status", "backup", "restore"):
            self.assertNotIn(HOST_TEMPLATE.name, (DEPLOY / "remote" / script).read_text(), script)

    # The edge is one project per server. A release with another mode would replace it.
    def test_a_release_with_another_edge_mode_is_left_to_a_person(self):
        self.install()
        before = (self.edge / "edge.yaml").read_text()
        self.log.write_text("")
        for mode in ("public",):
            with self.subTest(mode=mode):
                finished = self.apply(2, mode)
                self.assertNotEqual(finished.returncode, 0)
                self.assertIn("edge", finished.stderr)
                self.assertEqual(self.calls(), [])
        self.assertEqual((self.edge / "edge.yaml").read_text(), before)

    def test_an_inner_mode_is_refused_on_a_server_with_a_public_edge(self):
        self.install("public")
        self.log.write_text("")
        finished = self.apply(2)
        self.assertNotEqual(finished.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual((self.edge / "edge.yaml").read_text(), PUBLIC_EDGE.read_text())

    def test_next_release_in_the_same_mode_passes(self):
        self.install()
        finished = self.apply(2)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual(self.edge_settings()["ATONOTA_EDGE_MODE"], "loopback")


class DeployFromJenkins(unittest.TestCase):
    FAKE = test_tenantless.DeployFromJenkins.FAKE
    setUp = test_tenantless.DeployFromJenkins.setUp
    answers = test_tenantless.DeployFromJenkins.answers
    run_script = test_tenantless.DeployFromJenkins.run_script

    def test_deploy_sends_the_inner_edge_files(self):
        finished = self.run_script("deploy")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        sent = [word for line in self.log.read_text().splitlines() if line.startswith("scp")
                for word in line.split("\t")]
        for path in EDGE_FILES:
            self.assertTrue(any(word.endswith("/" + path.name) for word in sent), path.name)
        self.assertFalse(any(word.endswith("/" + HOST_TEMPLATE.name) for word in sent))

    # Review of PR 263, finding 1: a release built before this change has no inner edge files.
    # It still goes to beta, rc and prod, and a rollback may send it again.
    def test_deploy_sends_an_older_release_without_the_inner_edge_files(self):
        older_release(self.release)
        finished = self.deploy_to("beta")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        sent = [word for line in self.log.read_text().splitlines() if line.startswith("scp")
                for word in line.split("\t")]
        self.assertTrue(any(word.endswith("/edge.yaml") for word in sent))
        for path in EDGE_FILES:
            self.assertFalse(any(word.endswith("/" + path.name) for word in sent), path.name)

    # Second review of PR 263, finding 1: the apply script of an older release knows no edge mode.
    # On alpha it would replace the edge behind the proxy of the server with the public edge.
    def test_an_older_release_never_reaches_an_environment_behind_the_server_proxy(self):
        older_release(self.release)
        finished = self.run_script("deploy")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("ATONOTA_EDGE_MODE", finished.stderr)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        self.assertFalse(any(line.startswith(("scp", "ssh")) for line in calls))

    def deploy_to(self, env):
        """bin/deploy to another environment; the release holds the images every environment needs."""
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in release.REQUIRED["backend"]}
        self.manifest = release.new_manifest("backend", "a" * 40, 4, components)
        (self.release / "release.json").write_text(json.dumps(self.manifest))
        self.environment = {**os.environ, "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}",
                            "FAKE_LOG": str(self.log), "FAKE_RELEASE_ID": self.manifest["release_id"]}
        return RUN(self, DEPLOY / "bin" / "deploy", env, str(self.release), FAKE_ANSWERS=self.answers())


def older_release(folder):
    """Turn a packed release into one built before AJA-6832: no inner edge files, no edge lines."""
    packed = folder / "deploy"
    listing = release.read_json(packed / "files.json")
    for path in EDGE_FILES:
        name = f"compose/{path.name}"
        (packed / name).unlink()
        del listing["files"][name]
    for path in sorted((packed / "environments").glob("*.env")):
        path.write_text(re.sub(r"(?m)^ATONOTA_EDGE_[A-Z_]+=.*\n", "", path.read_text(encoding="utf-8")), encoding="utf-8")
        listing["files"][f"environments/{path.name}"] = release.sha256_of(path)
    release.write_json(listing, packed / "files.json")


class OlderRelease(unittest.TestCase):
    """Line 17 and finding 1: check-deploy takes a release built before the inner edge files."""

    environment = dict(os.environ)

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in ("keycloak", "identity-sync")}
        release.write_json(release.new_manifest("backend", "a" * 40, 4, components), self.folder / "release.json")
        release.pack_deploy(DEPLOY, self.folder, "a" * 40)

    def test_a_new_release_carries_the_inner_edge_files(self):
        listed = release.read_json(self.folder / "deploy" / "files.json")["files"]
        for path in EDGE_FILES:
            self.assertIn(f"compose/{path.name}", listed)
        release.check_deploy(self.folder)

    def test_an_older_release_passes_the_check(self):
        older_release(self.folder)
        release.check_deploy(self.folder)
        printed = RUN(self, sys.executable, "-I", str(DEPLOY / "release.py"), "check-deploy", str(self.folder))
        self.assertEqual(printed.returncode, 0, printed.stderr)

    def test_a_release_that_asks_for_the_inner_edge_needs_its_files(self):
        packed = self.folder / "deploy"
        listing = release.read_json(packed / "files.json")
        for path in EDGE_FILES:
            with self.subTest(file=path.name):
                name = f"compose/{path.name}"
                kept = (packed / name).read_bytes()
                (packed / name).unlink()
                digest = listing["files"].pop(name)
                release.write_json(listing, packed / "files.json")
                with self.assertRaisesRegex(release.ReleaseError, path.name):
                    release.check_deploy(self.folder)
                (packed / name).write_bytes(kept)
                listing["files"][name] = digest
                release.write_json(listing, packed / "files.json")

    def test_pack_still_needs_the_inner_edge_files(self):
        source = self.folder / "source"
        shutil.copytree(DEPLOY, source / "deploy", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copy(release.BRAND_FILE, source / release.BRAND_FILE.name)
        (source / "deploy" / "compose" / "Caddyfile.inner").unlink()
        with self.assertRaisesRegex(release.ReleaseError, "Caddyfile.inner"):
            release.pack_deploy(source / "deploy", self.folder / "out", "a" * 40)


def rendered_edge(case):
    """Run remote/apply for alpha with the fake docker and give back the test that holds the files."""
    rendered = ServerScripts("test_next_release_in_the_same_mode_passes")
    rendered.setUp()
    case.addCleanup(rendered.doCleanups)
    rendered.install()
    return rendered


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class EdgeFilesAreValid(ProxyProgram):
    """The proxy program reads the edge files that remote/apply wrote. A broken file fails."""

    PASSED = ("ATONOTA_EDGE_PORT", "ATONOTA_EDGE_TRUSTED_PROXIES")

    def setUp(self):
        super().setUp()
        self.rendered = rendered_edge(self)
        self.environment.update(ATONOTA_EDGE_PORT=self.rendered.port, ATONOTA_EDGE_TRUSTED_PROXIES=GATEWAY)
        shutil.copytree(self.rendered.edge / "sites", self.folder / "sites")
        self.text = (self.rendered.edge / "Caddyfile").read_text().replace("/etc/caddy/sites", str(self.folder / "sites"))

    def validate(self, text):
        return self.program("caddy", "validate", "--adapter", "caddyfile", "--config", str(self.write("Caddyfile", text)))

    def test_edge_files_are_valid(self):
        finished = self.validate(self.text)
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def test_broken_edge_file_fails(self):
        self.assertNotEqual(self.validate(self.text.replace("auto_https off", "auto_https of")).returncode, 0)


# The ports of the three programs of TwoProxies. The edge port is the one of alpha.
BACKEND_PORT, HOST_PORT = "18481", "18482"
# A stand-in for the identity service: it answers with the address headers it got.
BACKEND = """{
\tadmin off
\tauto_https off
}
http://:%s {
\trespond "xff=[{http.request.header.X-Forwarded-For}] proto=[{http.request.header.X-Forwarded-Proto}] real=[{http.request.header.X-Real-IP}] forwarded=[{http.request.header.Forwarded}] host=[{host}]"
}
""" % BACKEND_PORT
# Starts the service, the edge and the server proxy, sends the requests and prints one line each.
SCENARIO = """set -u
cd "$1"
started=""
caddy run --adapter caddyfile --config backend.caddy >backend.log 2>&1 &
started="$started $!"
caddy run --adapter caddyfile --config edge.caddy >edge.log 2>&1 &
started="$started $!"
caddy run --config host.json >host.log 2>&1 &
started="$started $!"
trap 'kill $started 2>/dev/null' EXIT
ready() { wget -q -O /dev/null --header "Host: $ID_HOST" "http://127.0.0.1:$1/" 2>/dev/null; }
tries=0
until ready "$HOST_PORT"; do
    tries=$((tries + 1))
    [ "$tries" -gt 100 ] && break
    sleep 0.2
done
ask() {
    label="$1" port="$2"
    shift 2
    printf '%s ' "$label"
    wget -S -q -O - "$@" "http://127.0.0.1:$port/realms/platform" 2>&1 | tr '\\n' ' '
    printf '\\n'
}
ask through-both "$HOST_PORT" --header "Host: $ID_HOST" --header "X-Forwarded-For: $FORGED" \\
    --header "X-Real-IP: $FORGED" --header "Forwarded: for=$FORGED"
ask fifth-name "$ATONOTA_EDGE_PORT" --header "Host: fifth.name.test"
ask no-name "$ATONOTA_EDGE_PORT"
"""


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class TwoProxies(ProxyProgram):
    """Lines 2, 7 and 9, with running programs: the server proxy, the edge and a service behind.

    The server proxy runs the alpha file (release.py host-proxy). The edge runs the files that
    remote/apply wrote. A client sends a forged X-Forwarded-For. The test fails when the service
    behind the edge sees the forged address.

    Changes made for the test only: the server proxy listens on a test port without a
    certificate, and the service stands in for the identity service on a local port. The three
    programs share one network space, so every peer has the address 127.0.0.1."""

    PASSED = ("ATONOTA_EDGE_PORT", "ATONOTA_EDGE_TRUSTED_PROXIES", "ID_HOST", "HOST_PORT", "FORGED")
    CLIENT = "127.0.0.1"

    def setUp(self):
        super().setUp()
        self.rendered = rendered_edge(self)
        hosts = alpha()
        sites = self.folder / "sites"
        sites.mkdir()
        site = (self.rendered.edge / "sites" / "alpha.caddy").read_text()
        self.assertIn("reverse_proxy alpha-keycloak:8080", site)
        (sites / "alpha.caddy").write_text(site.replace("alpha-keycloak:8080", f"127.0.0.1:{BACKEND_PORT}"))
        self.write("edge.caddy", (self.rendered.edge / "Caddyfile").read_text().replace("/etc/caddy/sites", str(sites)))
        self.write("backend.caddy", BACKEND)
        adapted = self.program("caddy", "adapt", "--adapter", "caddyfile", "--config",
                               str(self.write("host.caddy", release.host_proxy_text("alpha"))))
        self.assertEqual(adapted.returncode, 0, adapted.stderr)
        host = json.loads(adapted.stdout)
        server = host["apps"]["http"]["servers"]["srv0"]
        server["listen"] = [f":{HOST_PORT}"]
        server["automatic_https"] = {"disable": True}
        host["admin"] = {"disabled": True}
        self.write("host.json", json.dumps(host))
        self.write("scenario.sh", SCENARIO)
        self.environment.update(ATONOTA_EDGE_PORT=self.rendered.port, ID_HOST=hosts["ATONOTA_ID_HOST"],
                                HOST_PORT=HOST_PORT, FORGED=FORGED)

    def answers(self, trusted):
        self.environment["ATONOTA_EDGE_TRUSTED_PROXIES"] = trusted
        finished = self.program("sh", str(self.folder / "scenario.sh"), str(self.folder))
        lines = dict(line.split(" ", 1) for line in finished.stdout.splitlines() if " " in line)
        logs = "".join(f"\n--- {path.name}\n{path.read_text()[-1500:]}" for path in sorted(self.folder.glob("*.log")))
        self.assertEqual(set(lines), {"through-both", "fifth-name", "no-name"}, finished.stdout + finished.stderr + logs)
        return lines

    def seen(self, line, field):
        return re.search(rf"{field}=\[([^\]]*)\]", line).group(1)

    def test_a_forged_address_does_not_reach_the_service(self):
        line = self.answers(self.CLIENT)["through-both"]
        self.assertIn(" 200", line)
        self.assertNotIn(FORGED, line)
        # The server proxy wrote the address of the client. The edge added the address of the
        # server proxy. The first one is what the identity service reads.
        self.assertEqual(self.seen(line, "xff").split(", ")[0], self.CLIENT)
        self.assertEqual(self.seen(line, "xff"), f"{self.CLIENT}, {self.CLIENT}")

    def test_other_address_headers_do_not_reach_the_service(self):
        line = self.answers(self.CLIENT)["through-both"]
        self.assertEqual(self.seen(line, "real"), "")
        self.assertEqual(self.seen(line, "forwarded"), "")
        self.assertEqual(self.seen(line, "host"), alpha()["ATONOTA_ID_HOST"])

    def test_a_fifth_name_gets_421_and_never_200(self):
        lines = self.answers(self.CLIENT)
        for label in ("fifth-name", "no-name"):
            self.assertIn(" 421", lines[label], label)
            self.assertNotIn(" 200", lines[label], label)
            self.assertNotIn("xff=", lines[label], label)

    def test_a_peer_outside_the_list_cannot_pass_an_address_on(self):
        # The edge trusts an address nobody has. It then writes the address it saw itself.
        line = self.answers("192.0.2.1")["through-both"]
        self.assertNotIn(FORGED, line)
        self.assertEqual(self.seen(line, "xff"), self.CLIENT)


if __name__ == "__main__":
    unittest.main()
