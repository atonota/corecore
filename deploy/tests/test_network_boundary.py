"""G-6 checks for the public edge port allowlist."""

import re
import unittest
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[1] / "compose"


class NetworkBoundaryTest(unittest.TestCase):
    def test_public_edge_ports_are_on_the_allowlist(self):
        edge = (COMPOSE / "edge.yaml").read_text()
        stack = (COMPOSE / "stack.yaml").read_text()
        self.assertEqual(
            re.findall(r"(?m)^\s+ports:\s*\[(.*)\]\s*$", edge),
            ['"80:80", "443:443", "443:443/udp"'],
        )
        self.assertEqual(len(re.findall(r"(?m)^\s+ports:", edge)), 1)
        for configuration in (stack, edge):
            self.assertNotRegex(configuration, r"(?m)^\s+network_mode:")
        self.assertNotRegex(stack, r"(?m)^\s+ports:")
