# SPDX-License-Identifier: MIT
"""Exercise the tenant output policy in a disposable Linux network namespace."""

import os
import socket
import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "images" / "tenant-egress.py"


@unittest.skipUnless(os.environ.get("TENANT_EGRESS_NETNS_TEST") == "1", "requires a test namespace")
class TenantEgressLiveTest(unittest.TestCase):
    def test_only_configured_address_and_port_accept_connections(self):
        with ExitStack() as stack:
            allowed = stack.enter_context(socket.create_server(("127.0.0.2", 0)))
            port = allowed.getsockname()[1]
            stack.enter_context(socket.create_server(("127.0.0.3", port)))
            wrong_port = stack.enter_context(socket.create_server(("127.0.0.2", 0)))
            refused = [("127.0.0.3", port), wrong_port.getsockname()]
            for endpoint in refused:
                with self.subTest(before_policy=endpoint):
                    stack.enter_context(socket.create_connection(endpoint, timeout=1))

            subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "apply", "127.0.0.2", str(port)],
                check=True,
            )

            for endpoint in refused:
                with self.subTest(after_policy=endpoint), self.assertRaises(TimeoutError):
                    socket.create_connection(endpoint, timeout=0.2).close()
            with socket.create_connection(("127.0.0.2", port), timeout=1):
                pass
