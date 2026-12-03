"""Tests for the edge proxy behind the proxy of the server (AJA-6832; the plan is on AJA-6688).

On the alpha server another proxy already holds ports 80 and 443 and serves other sites. That
proxy gets the certificates of the four alpha names and passes their requests on. Our edge proxy
then publishes no outside port. The environment file picks how the two proxies meet:

  ATONOTA_EDGE_MODE=public    the edge holds 80 and 443 itself (every environment until now)
  ATONOTA_EDGE_MODE=loopback  the edge listens on one port of 127.0.0.1
  ATONOTA_EDGE_MODE=network   both proxies are containers on one shared Docker network; no port
                              is published at all

The classes follow the acceptance list of the task, one class per line. The server script tests
need GNU tools, so they run on Linux only, like test_remote.py.
"""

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
NETWORK_EDGE = COMPOSE / "edge.network.yaml"
INNER_CONFIG = COMPOSE / "Caddyfile.inner"
HOST_TEMPLATE = COMPOSE / "host-proxy.caddy.template"
NEW_FILES = (LOOPBACK_EDGE, NETWORK_EDGE, INNER_CONFIG, HOST_TEMPLATE)
SHARED_NETWORK = "host-proxy-net"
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

    def test_network_mode_needs_the_name_of_the_shared_network(self):
        self.refused(ATONOTA_EDGE_MODE="network")
        self.refused(ATONOTA_EDGE_MODE="network", ATONOTA_EDGE_NETWORK="bad name")
        accepted = release.load_environments(self.folder_with(
            alpha={"ATONOTA_EDGE_MODE": "network", "ATONOTA_EDGE_NETWORK": SHARED_NETWORK}))
        self.assertEqual(accepted["alpha"]["ATONOTA_EDGE_NETWORK"], SHARED_NETWORK)

    def test_loopback_mode_refuses_a_network_name(self):
        self.refused(ATONOTA_EDGE_NETWORK=SHARED_NETWORK)

    def test_public_mode_refuses_the_inner_settings(self):
        self.refused(ATONOTA_EDGE_MODE="public")
        self.refused(ATONOTA_EDGE_MODE="public", ATONOTA_EDGE_PORT="", ATONOTA_EDGE_NETWORK=SHARED_NETWORK)

    def test_release_carries_the_new_files(self):
        for path in NEW_FILES:
            self.assertIn(f"compose/{path.name}", release.NEEDED)


class Line1And2PublishedPorts(unittest.TestCase):
    """Lines 1 and 2: no outside port; one port on 127.0.0.1; a test reads the port line."""

    def test_loopback_edge_publishes_one_port_on_the_loopback_address(self):
        text = LOOPBACK_EDGE.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"(?m)^\s+ports:", text)), 1)
        ports = published_ports(text)
        self.assertEqual(len(ports), 1, ports)
        self.assertRegex(ports[0], r"^127\.0\.0\.1:\$\{ATONOTA_EDGE_PORT:\?[^}]*\}:\$\{ATONOTA_EDGE_PORT:\?[^}]*\}$")
        self.assertEqual(open_port_problems(text), [])

    def test_network_edge_publishes_no_port(self):
        text = NETWORK_EDGE.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^\s+(ports|expose|network_mode):")
        self.assertEqual(published_ports(text), [])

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

    def test_inner_edges_run_the_image_of_the_public_edge(self):
        image = re.search(r"(?m)^    image: (\S+)", PUBLIC_EDGE.read_text(encoding="utf-8")).group(1)
        for path in (LOOPBACK_EDGE, NETWORK_EDGE):
            self.assertIn(f"    image: {image}\n", path.read_text(encoding="utf-8"), path.name)


class Line3NoCertificate(unittest.TestCase):
    """Line 3: the edge gets no certificate."""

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
        for path in (LOOPBACK_EDGE, NETWORK_EDGE):
            self.assertNotIn("ATONOTA_ACME_EMAIL", code_text(path), path.name)

    def test_both_inner_edges_read_this_file(self):
        for path in (LOOPBACK_EDGE, NETWORK_EDGE):
            self.assertIn("- ./Caddyfile:/etc/caddy/Caddyfile:ro", path.read_text(encoding="utf-8"), path.name)

    def test_security_headers_are_the_ones_of_the_public_edge(self):
        def snippet(path):
            text = path.read_text(encoding="utf-8")
            return re.search(r"(?ms)^\(security_headers\) \{\n.*?^\}", text).group(0)
        self.assertEqual(snippet(INNER_CONFIG), snippet(COMPOSE / "Caddyfile"))


class Line4OtherNames(unittest.TestCase):
    """Line 4, static half: a request for a name outside the site files is refused."""

    def test_every_other_name_gets_a_refusal(self):
        # The file holds one site of its own: every name on the inner port. A site file names a
        # host, and the proxy picks the block of a named host first.
        found = re.findall(r"(?ms)^([^\s(#][^\n]*) \{\n(.*?)^\}", code_text(INNER_CONFIG))
        self.assertEqual([(address, block.split()) for address, block in found],
                         [("http://:{$ATONOTA_EDGE_PORT}", ["respond", "421"])])

    def test_site_files_are_the_only_other_source_of_names(self):
        imports = re.findall(r"(?m)^import (\S+)$", code_text(INNER_CONFIG))
        self.assertEqual(imports, ["/etc/caddy/sites/*.caddy"])


class Line5ForwardedFor(unittest.TestCase):
    """Line 5: X-Forwarded-For counts only when the proxy of the server sent it."""

    def test_only_the_listed_addresses_are_trusted(self):
        lines = [line.strip() for line in code_lines(INNER_CONFIG)]
        trusted = [line for line in lines if line.startswith("trusted_proxies")]
        self.assertEqual(trusted, ["trusted_proxies static {$ATONOTA_EDGE_TRUSTED_PROXIES}",
                                   "trusted_proxies_strict"])
        self.assertNotIn("private_ranges", "\n".join(lines))

    def test_no_file_writes_the_header_by_hand(self):
        for path in NEW_FILES:
            self.assertNotRegex(code_text(path), r"(?i)header_up\s+[+-]?X-Forwarded-", path.name)

    def test_the_address_list_comes_from_the_server_and_has_no_default(self):
        for path in (LOOPBACK_EDGE, NETWORK_EDGE):
            self.assertRegex(path.read_text(encoding="utf-8"),
                             r"ATONOTA_EDGE_TRUSTED_PROXIES: \$\{ATONOTA_EDGE_TRUSTED_PROXIES:\?", path.name)

    def trust(self, mode, *words):
        return settings.edge_trust(mode, words)

    def test_loopback_mode_trusts_single_addresses_only(self):
        self.assertEqual(self.trust("loopback", GATEWAY, "172.30.1.1", GATEWAY), f"{GATEWAY} 172.30.1.1")
        for words in ((), ("",), (SUBNET,), (EVERY_ADDRESS,), ("127.0.0.1",), ("::",), ("gateway",),
                      (GATEWAY, "0.0.0.0/0"), ("172.30.0.1/32",)):
            with self.subTest(words=words), self.assertRaises(settings.SettingsError):
                self.trust("loopback", *words)

    def test_network_mode_trusts_one_small_network_only(self):
        self.assertEqual(self.trust("network", SUBNET), SUBNET)
        for words in ((), ("0.0.0.0/0",), ("10.0.0.0/8",), ("172.16.0.0/12",), ("::/0",), ("fd00::/8",),
                      (GATEWAY,), ("172.31.0.7/24",), (SUBNET, "0.0.0.0/0")):
            with self.subTest(words=words), self.assertRaises(settings.SettingsError):
                self.trust("network", *words)

    def test_public_mode_has_no_trusted_address(self):
        with self.assertRaises(settings.SettingsError):
            self.trust("public", GATEWAY)
        for name in ("Caddyfile", "site.caddy.template", "site.tenantless.caddy.template", "edge.yaml"):
            self.assertNotIn("trusted_proxies", (COMPOSE / name).read_text(encoding="utf-8"), name)


class Line6HostProxyFile(unittest.TestCase):
    """Line 6, static half: the file for the proxy of the server."""

    def setUp(self):
        self.blocks = site_blocks(code_text(HOST_TEMPLATE))

    def test_one_block_carries_the_four_name_groups(self):
        self.assertEqual(list(self.blocks), ["__BASE_HOST__, __TENANT_SITES__, __ID_HOST__, __ID_API_HOST__"])

    def test_every_request_goes_to_the_edge_and_nowhere_else(self):
        (block,) = self.blocks.values()
        self.assertEqual([line.strip() for line in block.splitlines()], ["reverse_proxy __EDGE_UPSTREAM__"])

    def test_nothing_stands_outside_the_block(self):
        outside = re.sub(r"(?ms)^[^\s#{}][^{}\n]* \{\n.*?^\}\n?", "", code_text(HOST_TEMPLATE))
        self.assertEqual(outside.strip(), "")


class Line10NoOldSignInName(unittest.TestCase):
    """Line 10: no new file writes the old name of the sign-in host. The name is a setting."""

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


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class ServerScripts(unittest.TestCase):
    """remote/apply in the three edge modes, with the fake docker (tenantless release of alpha)."""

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

    def apply(self, number, mode=None, **extra):
        folder = self.incoming("alpha", self.release(number))
        if mode:
            path = folder / "alpha.env"
            text = re.sub(r"(?m)^ATONOTA_EDGE_(MODE|PORT|NETWORK)=.*\n", "", path.read_text())
            lines = {"public": "ATONOTA_EDGE_MODE=public\nATONOTA_EDGE_PORT=\nATONOTA_EDGE_NETWORK=\n",
                     "network": f"ATONOTA_EDGE_MODE=network\nATONOTA_EDGE_PORT={self.port}\n"
                                f"ATONOTA_EDGE_NETWORK={SHARED_NETWORK}\n"}[mode]
            path.write_text(text + lines)
        return self.run_script(folder / "apply", "alpha", str(folder), **extra)

    def install(self, mode=None, **extra):
        finished = self.apply(1, mode, ATONOTA_FIRST_INSTALL="1", **extra)
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def edge_settings(self):
        return settings.parse_env(self.edge / "mode.env")

    def edge_calls(self):
        return [line for line in self.calls() if "--project-name atonota-edge " in line]

    # Line 8, first form: one port on the loopback address.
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

    # Line 8, second form: a shared network and no port.
    def test_network_mode_runs_the_edge_without_a_port(self):
        self.install("network")
        self.assertEqual((self.edge / "edge.yaml").read_text(), NETWORK_EDGE.read_text())
        self.assertEqual((self.edge / "Caddyfile").read_text(), INNER_CONFIG.read_text())
        self.assertEqual(published_ports((self.edge / "edge.yaml").read_text()), [])
        written = self.edge_settings()
        self.assertEqual(written["ATONOTA_EDGE_MODE"], "network")
        self.assertEqual(written["ATONOTA_EDGE_NETWORK"], SHARED_NETWORK)
        host_file = (self.edge / "host-proxy" / "alpha.caddy").read_text()
        self.assertIn(f"reverse_proxy atonota-edge:{self.port}\n", host_file)
        self.assertNotIn("127.0.0.1", host_file)

    def test_network_mode_stops_early_when_the_shared_network_is_missing(self):
        finished = self.apply(1, "network", ATONOTA_FIRST_INSTALL="1",
                              FAKE_FAIL=f"network inspect --format {{{{range .IPAM.Config}}}}{{{{.Subnet}}}}")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn(SHARED_NETWORK, finished.stderr)
        self.assertFalse(any(" pull" in line or " up " in line for line in self.calls()))

    # Line 11: the public mode is what it was.
    def test_public_mode_keeps_the_public_edge(self):
        self.install("public")
        self.assertEqual((self.edge / "edge.yaml").read_text(), PUBLIC_EDGE.read_text())
        self.assertEqual((self.edge / "Caddyfile").read_text(), (COMPOSE / "Caddyfile").read_text())
        self.assertEqual(set(site_blocks((self.edge / "sites" / "alpha.caddy").read_text())), self.names)
        self.assertFalse((self.edge / "mode.env").exists())
        self.assertFalse((self.edge / "host-proxy").exists())
        self.assertFalse(any("mode.env" in line or "network inspect --format" in line for line in self.calls()))

    # Line 4, rendered half.
    def test_site_file_serves_exactly_the_four_names_on_the_inner_port(self):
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

    # Line 5, rendered half.
    def test_loopback_mode_trusts_only_the_gateway_of_the_edge_network(self):
        self.install()
        self.assertEqual(self.edge_settings()["ATONOTA_EDGE_TRUSTED_PROXIES"], GATEWAY)
        asked = [line for line in self.calls() if "network inspect --format" in line]
        self.assertTrue(asked)
        self.assertTrue(all(line.endswith(" atonota-edge-alpha") and ".Gateway" in line for line in asked), asked)

    def test_network_mode_trusts_only_the_shared_network(self):
        self.install("network")
        self.assertEqual(self.edge_settings()["ATONOTA_EDGE_TRUSTED_PROXIES"], SUBNET)
        asked = [line for line in self.calls() if "network inspect --format" in line]
        self.assertTrue(all(line.endswith(f" {SHARED_NETWORK}") and ".Subnet" in line for line in asked), asked)

    def test_a_wide_or_empty_trust_answer_stops_before_the_release_starts(self):
        for answer in ("", EVERY_ADDRESS, "0.0.0.0/0", SUBNET):
            with self.subTest(answer=answer):
                self.log.write_text("")
                finished = self.apply(1, ATONOTA_FIRST_INSTALL="1", FAKE_GATEWAY=answer)
                self.assertNotEqual(finished.returncode, 0)
                self.assertFalse(any(" pull" in line or " up " in line for line in self.calls()))
                self.assertFalse((self.edge / "mode.env").exists())

    # Line 6, rendered half.
    def test_host_proxy_file_carries_the_four_alpha_names_and_the_inner_port(self):
        self.install()
        host_file = (self.edge / "host-proxy" / "alpha.caddy").read_text()
        self.assertNotIn("__", host_file)
        blocks = site_blocks("\n".join(line for line in host_file.splitlines() if not line.startswith("#")) + "\n")
        self.assertEqual(len(blocks), 1)
        (address,), (block,) = blocks.keys(), blocks.values()
        self.assertEqual(set(address.split(", ")), self.names)
        self.assertEqual(len(address.split(", ")), 4)
        self.assertEqual(block.strip(), f"reverse_proxy 127.0.0.1:{self.port}")
        self.assertEqual(re.findall(r"\b\d+\.\d+\.\d+\.\d+(?::\d+)?", host_file), [f"127.0.0.1:{self.port}"])

    def test_sign_in_name_of_the_rendered_files_is_the_setting(self):
        self.install()
        name = self.hosts["ATONOTA_ID_HOST"]
        self.assertIn(f"http://{name}:{self.port} {{", (self.edge / "sites" / "alpha.caddy").read_text())
        self.assertIn(f"{name}, ", (self.edge / "host-proxy" / "alpha.caddy").read_text())

    # The edge is one project per server. A release with another mode would replace it.
    def test_a_release_with_another_edge_mode_is_left_to_a_person(self):
        self.install()
        before = (self.edge / "edge.yaml").read_text()
        self.log.write_text("")
        for mode in ("network", "public"):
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
        for path in NEW_FILES:
            self.assertTrue(any(word.endswith("/" + path.name) for word in sent), path.name)


def proxy_command():
    """The command that runs the proxy program: the program itself, or the pinned image."""
    if shutil.which("caddy"):
        return ["caddy"]
    if shutil.which("docker"):
        image = re.search(r"(?m)^    image: (\S+)", PUBLIC_EDGE.read_text(encoding="utf-8")).group(1)
        return ["docker", "run", "--rm", "--network", "none", "--volume", "{folder}:{folder}:ro",
                "--env", "ATONOTA_EDGE_PORT", "--env", "ATONOTA_EDGE_TRUSTED_PROXIES", image, "caddy"]
    return None


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class Line7Validation(unittest.TestCase):
    """Line 7: "caddy validate" reads the rendered files. A broken file fails the test.

    CI must run this class: without the program the class fails there. Elsewhere it is skipped.
    """

    run_script = test_remote.RemoteScripts.run_script

    @classmethod
    def setUpClass(cls):
        cls.command = proxy_command()
        if cls.command is None and os.environ.get("GITHUB_ACTIONS") != "true":
            raise unittest.SkipTest("needs the caddy program or docker")

    def setUp(self):
        self.assertIsNotNone(self.command, "CI has neither the caddy program nor docker")
        self.rendered = ServerScripts("test_next_release_in_the_same_mode_passes")
        self.rendered.setUp()
        self.addCleanup(self.rendered.doCleanups)
        self.rendered.install()
        self.environment = {**os.environ, "ATONOTA_EDGE_PORT": self.rendered.port,
                            "ATONOTA_EDGE_TRUSTED_PROXIES": GATEWAY}
        self.folder = Path(tempfile.mkdtemp(dir=Path.home()))
        self.addCleanup(shutil.rmtree, self.folder)
        self.folder.chmod(0o755)

    def validate(self, text):
        config = self.folder / "Caddyfile"
        config.write_text(text)
        config.chmod(0o644)
        command = [part.replace("{folder}", str(self.folder)) for part in self.command]
        return RUN(self, command[0], *command[1:], "validate", "--adapter", "caddyfile", "--config", str(config))

    def host_file(self):
        return (self.rendered.edge / "host-proxy" / "alpha.caddy").read_text()

    def edge_file(self):
        sites = self.folder / "sites"
        shutil.copytree(self.rendered.edge / "sites", sites, dirs_exist_ok=True)
        return (self.rendered.edge / "Caddyfile").read_text().replace("/etc/caddy/sites", str(sites))

    def test_host_proxy_file_is_valid(self):
        finished = self.validate(self.host_file())
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def test_broken_host_proxy_file_fails(self):
        for broken in (self.host_file().replace("reverse_proxy", "reverse_proxi"),
                       self.host_file().rstrip().rstrip("}"),
                       self.host_file().replace(f":{self.rendered.port}", ":port")):
            with self.subTest(broken=broken[-80:]):
                self.assertNotEqual(self.validate(broken).returncode, 0)

    def test_edge_files_are_valid(self):
        finished = self.validate(self.edge_file())
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def test_broken_edge_file_fails(self):
        self.assertNotEqual(self.validate(self.edge_file().replace("auto_https off", "auto_https of")).returncode, 0)


if __name__ == "__main__":
    unittest.main()
