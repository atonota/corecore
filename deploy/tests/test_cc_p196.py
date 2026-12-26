# SPDX-License-Identifier: MIT
"""CC-P196: the edge gives every request a new request id.

Monitoring (`deploy/monitoring/error-tracking.json`) counts `X-Request-Id` as a shared tag. The
edge must write a new value on every request and replace the value a client sent. The services
behind it then log and pass on only the edge's own id.

CC-P196-A: a request without the header reaches the service with an id.
CC-P196-B: a request with its own `X-Request-Id` reaches the service with a new id instead.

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


def site_blocks(template: str) -> dict[str, str]:
    """The top-level site blocks of a template, by their placeholder name."""
    return dict(re.findall(r"(?ms)^(__[A-Z_]+__) \{\n(.*?)^\}", template))


class EdgeRequestIdTemplateTest(unittest.TestCase):
    def test_every_site_block_writes_a_new_request_id(self):
        self.assertEqual(len(TEMPLATES), 2)
        for path in TEMPLATES:
            blocks = site_blocks(path.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(blocks), 4, path.name)
            for name, body in blocks.items():
                with self.subTest(template=path.name, site=name):
                    lines = body.splitlines()
                    # The header is set right after the shared headers, before any route, so
                    # every handler, redirect and refusal of the site sees the edge's value.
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

        # The real tenant site block. Only its address and its service address change.
        tenant = site_blocks((COMPOSE / "site.caddy.template").read_text(encoding="utf-8"))["__TENANT_SITES__"]
        self.assertIn(DIRECTIVE, tenant)
        tenant = tenant.replace("__ENV__-tenant:8080", "127.0.0.1:9000").replace("__ENV__", "test")
        sites = (
            f"http://localhost:8080 {{\n{tenant}}}\n"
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
echo END; tail -n 5 /tmp/caddy.log
"""
        run = subprocess.run(
            [*docker, "run", "--rm", "-i", "--entrypoint", "sh", image, "-s"],
            input=script, capture_output=True, text=True, timeout=120,
        )
        found = dict(re.findall(r"(?m)^(A|A2|B)\nid=\[([^\]\n]*)\]$", run.stdout))
        self.assertEqual(set(found), {"A", "A2", "B"}, run.stdout + run.stderr)

        # CC-P196-A: a request without the header reaches the service with an id.
        self.assertRegex(found["A"], ACCEPTED_ID)
        self.assertTrue(ACCEPTED_ID.fullmatch(found["A"]), found["A"])
        # Each request gets its own id.
        self.assertNotEqual(found["A"], found["A2"])
        # CC-P196-B: the client's value is replaced by a new id.
        self.assertNotIn(CLIENT_ID, found["B"])
        self.assertTrue(ACCEPTED_ID.fullmatch(found["B"]), found["B"])
        self.assertNotIn(found["B"], (found["A"], found["A2"]))


if __name__ == "__main__":
    unittest.main()
