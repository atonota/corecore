"""G-6 checks for the public edge and the private notification channel."""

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

    def test_panel_and_notification_routes_require_private_network(self):
        template = (COMPOSE / "site.caddy.template").read_text()
        panel = template.split("__PRESS_HOST__ {\n", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("@press_private remote_ip 100.64.0.0/10 fd7a:115c:a1e0::/48", panel)
        self.assertRegex(panel, r"handle @press_private \{\s+reverse_proxy __ENV__-press:8080")
        customer = panel.split("@press_customer {", 1)[1].split("}", 1)[0]
        self.assertEqual(
            set(re.findall(r"(?m)^\s+path (.+)$", customer)),
            {
                "/account-deletion /account-deletion/ /assets/* /website_script.js",
                "/api/method/press_tr.api.auth.get_login_url /api/method/press_tr.api.auth.keycloak_callback",
                "/api/method/press_tr.api.keycloak_backchannel_logout /api/method/press_tr.api.account.request_deletion",
                "/api/method/press_tr.api.account.request_recovery /api/method/press_tr.api.billing.iyzico_webhook",
            },
        )
        self.assertRegex(panel, r"@press_customer \{\s+not path /socket\.io /socket\.io/\*\s")
        self.assertRegex(panel, r"handle \{\s+respond 404\s+\}\s*$")
        self.assertEqual(template.count("reverse_proxy __ENV__-press:8080"), 2)
