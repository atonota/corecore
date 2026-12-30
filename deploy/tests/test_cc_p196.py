# SPDX-License-Identifier: MIT
"""CC-P196: the edge gives every request a new request id.

Monitoring (`deploy/monitoring/error-tracking.json`) counts `X-Request-Id` as a shared tag. The
edge must write a new value on every request and replace the value a client sent. The services
behind it then log and pass on only the edge's own id.

CC-P196-A: a request without the header reaches the service with an id.
CC-P196-B: a request with its own `X-Request-Id` reaches the service with a new id instead.

One exception: on the Press host a caller from the Tailscale ranges is a service, such as the
tenant site. A valid id from such a caller is kept, so Press logs the same id as the tenant site.

Two kinds of test:
- one reads both site templates and checks that every site block writes the header;
- one runs the pinned Caddy image with the real Caddyfile and the real tenant site block of
  `site.caddy.template` in front of a fake service that echoes the header. It needs Docker. Set
  EDGE_TEST_DOCKER when the docker command differs, for example
  EDGE_TEST_DOCKER="docker --context colima". Without Docker the test is skipped.

Run: python3 -I -m unittest discover -s deploy/tests -p test_cc_p196.py -v
"""

import base64
import json
import os
import re
import shlex
import subprocess
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
COMPOSE = DEPLOY / "compose"
CADDYFILE = COMPOSE / "Caddyfile"
TEMPLATES = sorted(COMPOSE.glob("site*.caddy.template"))
DIRECTIVE = "\trequest_header X-Request-Id {http.request.uuid}"
# The services accept only letters, digits and hyphens (apps/platform_core and identity-sync).
ACCEPTED_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
CLIENT_ID = "client-chosen-id-1"
TAILSCALE_RANGES = "100.64.0.0/10 fd7a:115c:a1e0::/48"
PRESS_RULE = [
    "\t@request_id_new {",
    "\t\tnot {",
    f"\t\t\tremote_ip {TAILSCALE_RANGES}",
    "\t\t\theader_regexp X-Request-Id ^[A-Za-z0-9-]{1,128}$",
    "\t\t}",
    "\t}",
    "\trequest_header @request_id_new X-Request-Id {http.request.uuid}",
]


def site_blocks(template: str) -> dict[str, str]:
    """The top-level public site blocks of a template, by their placeholder or scheme name."""
    return dict(re.findall(r"(?ms)^(__[A-Z_]+__|https://) \{\n(.*?)^\}", template))


class EdgeRequestIdTemplateTest(unittest.TestCase):
    def test_every_site_block_writes_a_new_request_id(self):
        self.assertEqual(len(TEMPLATES), 2)
        for path in TEMPLATES:
            blocks = site_blocks(path.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(blocks), 4, path.name)
            for name, body in blocks.items():
                with self.subTest(template=path.name, site=name):
                    # The header is set right after the shared headers, before any route, so
                    # every handler, redirect and refusal of the site sees the edge's value.
                    lines = [line for line in body.splitlines() if not line.lstrip().startswith("#")]
                    if name == "__PRESS_HOST__":
                        self.assertEqual(lines[: 1 + len(PRESS_RULE)], ["\timport security_headers", *PRESS_RULE])
                        self.assertIn(f"remote_ip {TAILSCALE_RANGES}", body.split("@press_private", 1)[1])
                    else:
                        self.assertEqual(lines[:2], ["\timport security_headers", DIRECTIVE])
                        self.assertEqual(body.count("X-Request-Id"), 1)

    def test_monitoring_settings_name_the_same_header(self):
        settings = json.loads((DEPLOY / "monitoring" / "error-tracking.json").read_text(encoding="utf-8"))
        self.assertIn("X-Request-Id", settings["shared_tags"])
        self.assertIn("edge", settings["request_id"])

    def test_caddy_replaces_the_client_request_id(self):
        docker = shlex.split(os.environ.get("EDGE_TEST_DOCKER", "docker"))
        image = re.search(r"image: (caddy:\S+)", (COMPOSE / "edge.yaml").read_text(encoding="utf-8")).group(1)
        try:
            ready = subprocess.run([*docker, "image", "inspect", image], capture_output=True, timeout=60).returncode == 0
            ready = ready or subprocess.run([*docker, "pull", image], capture_output=True, timeout=300).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ready = False
        if not ready:
            self.skipTest("Docker or the Caddy image is not available")

        blocks = site_blocks((COMPOSE / "site.caddy.template").read_text(encoding="utf-8"))
        # The real tenant site block. Only its address and its service address change.
        tenant = blocks["__TENANT_SITES__"]
        self.assertIn(DIRECTIVE, tenant)
        tenant = tenant.replace("__ENV__-tenant:8080", "127.0.0.1:9000").replace("__ENV__", "test")
        # The real request id rule of the Press host, in front of the same echo service. Port 8081
        # keeps the Tailscale ranges, so the test client is an outside caller. Port 8082 counts
        # the test client's own address as Tailscale.
        press_rule = "\n".join(PRESS_RULE)
        self.assertIn(press_rule, blocks["__PRESS_HOST__"])
        private_rule = press_rule.replace(TAILSCALE_RANGES, "127.0.0.0/8 ::1/128")
        proxy = "\treverse_proxy 127.0.0.1:9000\n"
        sites = (
            f"http://localhost:8080 {{\n{tenant}}}\n"
            f"http://localhost:8081 {{\n{press_rule}\n{proxy}}}\n"
            f"http://localhost:8082 {{\n{private_rule}\n{proxy}}}\n"
            'http://localhost:9000 {\n\trespond "id=[{header.X-Request-Id}]"\n}\n'
        )

        def packed(text: str) -> str:
            return base64.b64encode(text.encode()).decode()

        script = f"""
mkdir -p /etc/caddy/sites
echo {packed(CADDYFILE.read_text(encoding="utf-8"))} | base64 -d > /etc/caddy/Caddyfile
echo {packed(sites)} | base64 -d > /etc/caddy/sites/test.caddy
ATONOTA_ACME_EMAIL=test@example.invalid caddy run --config /etc/caddy/Caddyfile --adapter caddyfile >/tmp/caddy.log 2>&1 &
for try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  wget -q -O /dev/null http://localhost:8080/ 2>/dev/null && break
  sleep 0.5
done
echo A; wget -q -O - http://localhost:8080/ 2>&1; echo
echo A2; wget -q -O - http://localhost:8080/ 2>&1; echo
echo B; wget -q -O - --header "X-Request-Id: {CLIENT_ID}" http://localhost:8080/ 2>&1; echo
echo P_OUTSIDE; wget -q -O - --header "X-Request-Id: {CLIENT_ID}" http://localhost:8081/ 2>&1; echo
echo P_SERVICE; wget -q -O - --header "X-Request-Id: {CLIENT_ID}" http://localhost:8082/ 2>&1; echo
echo P_BAD; wget -q -O - --header "X-Request-Id: bad;value" http://localhost:8082/ 2>&1; echo
echo P_NONE; wget -q -O - http://localhost:8082/ 2>&1; echo
echo END; tail -n 5 /tmp/caddy.log
"""
        run = subprocess.run(
            [*docker, "run", "--rm", "-i", "--entrypoint", "sh", image, "-s"],
            input=script, capture_output=True, text=True, timeout=120,
        )
        found = dict(re.findall(r"(?m)^([A-Z_0-9]+)\nid=\[([^\]\n]*)\]$", run.stdout))
        self.assertEqual(
            set(found), {"A", "A2", "B", "P_OUTSIDE", "P_SERVICE", "P_BAD", "P_NONE"}, run.stdout + run.stderr
        )

        # CC-P196-A: a request without the header reaches the service with an id.
        self.assertRegex(found["A"], ACCEPTED_ID)
        self.assertTrue(ACCEPTED_ID.fullmatch(found["A"]), found["A"])
        # Each request gets its own id.
        self.assertNotEqual(found["A"], found["A2"])
        # CC-P196-B: the client's value is replaced by a new id.
        self.assertNotIn(CLIENT_ID, found["B"])
        self.assertTrue(ACCEPTED_ID.fullmatch(found["B"]), found["B"])
        self.assertNotIn(found["B"], (found["A"], found["A2"]))

        # Press host: an outside caller's value is replaced like everywhere else.
        self.assertNotEqual(found["P_OUTSIDE"], CLIENT_ID)
        self.assertTrue(ACCEPTED_ID.fullmatch(found["P_OUTSIDE"]), found["P_OUTSIDE"])
        # A Tailscale service keeps its valid id, so the chain to Press stays one id.
        self.assertEqual(found["P_SERVICE"], CLIENT_ID)
        # A Tailscale caller with an invalid id, or with no id, gets a new one.
        for case in ("P_BAD", "P_NONE"):
            self.assertTrue(ACCEPTED_ID.fullmatch(found[case]), (case, found[case]))
        self.assertNotIn("bad", found["P_BAD"])


if __name__ == "__main__":
    unittest.main()
