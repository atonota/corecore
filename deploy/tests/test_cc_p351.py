# SPDX-License-Identifier: MIT
"""CC-P351: tenant outbound traffic goes through an allowlisted egress proxy.

The proxy runs as its own service in the tenant stack. It reads the allowlist from settings on
every request and resolves the name on every connection, so a moved service stays reachable.
Customer webhook targets come from the tenant site setting egress_webhook_urls. Private network
and metadata addresses are always refused, even when an allowed name points at them.

CC-P351-A: an allowed service changes its address -> the connection still succeeds.
CC-P351-B: a request goes to an address that is not on the list -> the proxy refuses it.
CC-P351-C: a request goes to the metadata address -> it is refused.

No test opens a connection outside this machine: the proxy's resolver and connector are test
doubles that map public looking addresses to local listening sockets.
"""

import importlib.util
import json
import re
import socket
import tempfile
import threading
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
SOURCE = DEPLOY / "images" / "tenant-egress-proxy.py"
STACK = DEPLOY / "compose" / "stack.yaml"


def load_proxy():
    spec = importlib.util.spec_from_file_location("tenant_egress_proxy", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def records(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses]


class Upstream:
    """A local server that answers each connection with its own label."""

    def __init__(self, label):
        self.label = label.encode()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def address(self):
        return self.server.getsockname()

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                connection.recv(1024)
                connection.sendall(self.label)

    def close(self):
        self.server.close()


class EgressProxyTest(unittest.TestCase):
    def setUp(self):
        self.proxy_module = load_proxy()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.sites = Path(self.folder.name)
        (self.sites / "common_site_config.json").write_text("{}")
        (self.sites / "acme.test").mkdir()
        self.write_site({})
        self.dns = {}
        self.routes = {}
        self.connected = []
        environ = {
            "ATONOTA_TENANT_SITES": "acme.test",
            "TENANT_EGRESS_PROXY_ALLOW": "api.partner.example.test metadata.example.test:80",
        }
        policy = self.proxy_module.EgressProxyPolicy(
            self.sites, environ, address_lookup=self.lookup,
        )
        self.proxy = self.proxy_module.EgressProxyServer(
            ("127.0.0.1", 0), policy, connector=self.connect,
        )
        self.proxy.log = lambda message: None
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)

    def write_site(self, config):
        (self.sites / "acme.test" / "site_config.json").write_text(json.dumps(config))

    def lookup(self, host, port, type=None):
        if host not in self.dns:
            raise socket.gaierror("unknown name")
        return records(*self.dns[host])

    def connect(self, address, timeout=None):
        self.connected.append(address)
        return socket.create_connection(self.routes[address[0]], timeout=timeout)

    def upstream(self, public_address, label):
        server = Upstream(label)
        self.addCleanup(server.close)
        self.routes[public_address] = server.address
        return server

    def tunnel(self, target):
        """Send CONNECT through the proxy. Return the status code and the upstream's answer."""
        with socket.create_connection(self.proxy.server_address, timeout=2) as client:
            client.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(1024)
                if not chunk:
                    break
                head += chunk
            status = int(head.split(b" ", 2)[1])
            if status != 200:
                return status, b""
            client.sendall(b"hello")
            return status, client.recv(1024)

    def test_cc_p351_a_allowed_service_reachable_after_its_address_changes(self):
        # Public looking addresses; the connector routes them to local sockets.
        self.upstream("93.184.215.14", "old")
        self.upstream("93.184.215.15", "new")
        self.dns["api.partner.example.test"] = ["93.184.215.14"]
        self.assertEqual(self.tunnel("api.partner.example.test:443"), (200, b"old"))

        self.dns["api.partner.example.test"] = ["93.184.215.15"]
        self.assertEqual(self.tunnel("api.partner.example.test:443"), (200, b"new"))
        self.assertEqual(
            self.connected, [("93.184.215.14", 443), ("93.184.215.15", 443)],
        )

    def test_cc_p351_a_customer_webhook_from_site_setting_is_allowed(self):
        self.upstream("93.184.215.20", "hook")
        self.dns["hooks.customer.example.test"] = ["93.184.215.20"]
        self.assertEqual(self.tunnel("hooks.customer.example.test:443")[0], 403)

        # The site setting is read again on each request; no restart is needed.
        self.write_site({"egress_webhook_urls": ["https://hooks.customer.example.test/orders"]})
        self.assertEqual(self.tunnel("hooks.customer.example.test:443"), (200, b"hook"))

    def test_cc_p351_b_unlisted_destination_is_refused(self):
        self.upstream("93.184.215.30", "other")
        self.dns["unlisted.example.test"] = ["93.184.215.30"]
        self.assertEqual(self.tunnel("unlisted.example.test:443")[0], 403)
        self.assertEqual(self.tunnel("93.184.215.30:443")[0], 403)
        # The allowed name on a port that is not listed is refused as well.
        self.dns["api.partner.example.test"] = ["93.184.215.30"]
        self.assertEqual(self.tunnel("api.partner.example.test:22")[0], 403)
        self.assertEqual(self.connected, [])

    def test_cc_p351_c_metadata_address_is_refused(self):
        self.upstream("169.254.169.254", "secret")
        self.assertEqual(self.tunnel("169.254.169.254:80")[0], 403)
        # An allowed name that resolves to the metadata address is refused too.
        self.dns["metadata.example.test"] = ["169.254.169.254"]
        self.assertEqual(self.tunnel("metadata.example.test:80")[0], 403)
        self.assertEqual(self.connected, [])

    def test_cc_p351_c_private_addresses_are_always_refused(self):
        for address in ("10.0.0.5", "172.17.0.2", "192.168.1.1", "127.0.0.1", "100.100.100.200",
                        "fd00:ec2::254", "::ffff:169.254.169.254"):
            with self.subTest(address=address):
                self.dns["api.partner.example.test"] = [address]
                self.assertEqual(self.tunnel("api.partner.example.test:443")[0], 403)
        # One private answer among public ones fails the whole name closed.
        self.dns["api.partner.example.test"] = ["93.184.215.14", "10.0.0.5"]
        self.assertEqual(self.tunnel("api.partner.example.test:443")[0], 403)
        self.assertEqual(self.connected, [])

    def test_plain_http_request_is_forwarded_only_to_allowed_names(self):
        self.upstream("93.184.215.40", "plain")
        self.dns["hooks.customer.example.test"] = ["93.184.215.40"]
        self.write_site({"egress_webhook_urls": ["http://hooks.customer.example.test/in"]})
        with socket.create_connection(self.proxy.server_address, timeout=2) as client:
            client.sendall(
                b"POST http://hooks.customer.example.test/in HTTP/1.1\r\n"
                b"Host: hooks.customer.example.test\r\nProxy-Authorization: x\r\n"
                b"Content-Length: 0\r\n\r\n"
            )
            self.assertEqual(client.recv(1024), b"plain")
        with socket.create_connection(self.proxy.server_address, timeout=2) as client:
            client.sendall(b"GET http://169.254.169.254/latest HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertIn(b" 403 ", client.recv(1024))

    def test_invalid_site_setting_refuses_instead_of_opening(self):
        self.dns["api.partner.example.test"] = ["93.184.215.14"]
        self.write_site({"egress_webhook_urls": "https://not-a-list.example.test"})
        self.assertEqual(self.tunnel("api.partner.example.test:443")[0], 403)


class EgressProxyStackTest(unittest.TestCase):
    def setUp(self):
        self.stack = STACK.read_text()

    def service(self, name):
        match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  \S|^\S)", self.stack)
        self.assertIsNotNone(match, name)
        return match.group(1)

    def test_stack_runs_the_proxy_without_privileges(self):
        proxy = self.service("tenant-egress-proxy")
        self.assertIn("/usr/local/lib/tenant-egress-proxy.py", proxy)
        self.assertIn("cap_drop: [ALL]", proxy)
        self.assertNotIn("cap_add", proxy)
        self.assertIn("read_only: true", proxy)
        self.assertIn("tenant-sites:/home/frappe/frappe-bench/sites:ro", proxy)

    def test_tenant_processes_use_the_proxy(self):
        anchor = re.search(r"(?ms)^x-tenant-egress:.*?(?=^\S)", self.stack).group(0)
        for setting in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "TENANT_EGRESS_PROXY"):
            self.assertIn(f"{setting}:", anchor)
        self.assertIn("tenant-egress-proxy: {condition: service_healthy}", self.service("tenant-web"))

    def test_tenant_firewall_admits_the_proxy(self):
        spec = importlib.util.spec_from_file_location(
            "tenant_egress", DEPLOY / "images" / "tenant-egress.py",
        )
        egress = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(egress)
        with tempfile.TemporaryDirectory() as folder:
            policy = egress.TenantEgressPolicy(Path(folder), {
                "ATONOTA_TENANT_SITES": "",
                "TENANT_EGRESS_PROXY": "tenant-egress-proxy:3128",
            })
            self.assertIn(("tenant-egress-proxy", 3128), policy.configured_endpoints())

    def test_image_ships_the_proxy(self):
        dockerfile = (DEPLOY / "images" / "tenant.Dockerfile").read_text()
        ignore = (DEPLOY / "images" / "tenant.Dockerfile.dockerignore").read_text()
        self.assertIn("deploy/images/tenant-egress-proxy.py /usr/local/lib/tenant-egress-proxy.py",
                      dockerfile)
        self.assertIn("!deploy/images/tenant-egress-proxy.py", ignore)


if __name__ == "__main__":
    unittest.main()
