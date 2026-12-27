"""The edge removes response headers that name the software behind it (white label, AJA-5429, AJA-6985).

The application adds a request id header whose name carries the name of its framework. Its page
responses also carry a "Link" preload header with asset paths under that name. Both tell a
visitor what runs behind the edge. The edge must remove every response header whose name contains
the framework name, not only the one header known today, and the "Link" header.

This file does not write the name. It keeps only the SHA-256 hash of the lowercase name. The test
finds the name by hashing the words of the edge files, then sends headers built from it.

Two tests try a response:
- one applies the removal rules of the Caddyfile to a response in Python, so it runs everywhere;
- one runs the pinned Caddy image with the real Caddyfile in front of a fake service. It needs
  Docker. Set EDGE_TEST_DOCKER when the docker command differs, for example
  EDGE_TEST_DOCKER="colima ssh -p factory -- docker". Without Docker the test is skipped.

The real image test also sends a request header that carries the name, as the browser sends its
CSRF token. The edge must pass request headers to the service unchanged.

Run: python3 -I -m unittest discover -s deploy/tests -p test_edge_headers.py -v
"""

import base64
import hashlib
import os
import re
import shlex
import subprocess
import unittest
from pathlib import Path

COMPOSE = Path(__file__).resolve().parents[1] / "compose"
CADDYFILE = COMPOSE / "Caddyfile"

# SHA-256 of the lowercase framework name. The clear name stays out of this file.
NAME_HASH = "88ccab686a7b6a5c5615cf91f96036853635b6a7c3bc29521dd1622f882af9e0"

KEPT = {"X-Keep": "1", "Set-Cookie": "sid=abc"}

# Headers that tell the infrastructure without the name (AJA-5464). "Via" carries the name of the
# edge software, which adds it to every proxied response. The other two are known traces of the
# application framework: the page name and the cache flag of its page cache. The service keeps
# using its cache; only the response leaving the edge loses the flag.
INFRA = {"Via": "1.1 Caddy", "X-Page-Name": "index", "X-From-Cache": "True"}


def _name() -> str:
    """Returns the hashed name, found among the words of the edge files."""
    for path in sorted(COMPOSE.iterdir()):
        for word in set(re.findall(r"[a-z0-9]+", path.read_text(encoding="utf-8").lower())):
            if hashlib.sha256(word.encode()).hexdigest() == NAME_HASH:
                return word
    raise AssertionError("no edge file has the hashed name, so the Caddyfile has no removal rule for it")


def _service_headers(name: str) -> dict:
    """Headers a service behind the edge may send: four carry the name, three tell the
    infrastructure and two must pass."""
    return {
        f"X-{name.title()}-Request-Id": "abc",
        f"{name.title()}-Version": "16",
        f"X-Other-{name.upper()}": "1",
        "Link": f"</assets/{name}/dist/x.css>; rel=preload; as=style",
        **INFRA,
        **KEPT,
    }


def _removal_rules() -> list:
    """Returns the "-Name" lines of the header block in the security_headers snippet."""
    text = CADDYFILE.read_text(encoding="utf-8")
    block = re.search(r"^\(security_headers\) \{\n(.*?)^\}", text, re.M | re.S)
    if not block:
        raise AssertionError("security_headers snippet missing")
    return re.findall(r"(?m)^\s*-(\S+)\s*$", block.group(1))


def _removed(rule: str, header: str) -> bool:
    """Caddy's rule for "-Name": no case, "*" at the start or the end is a wildcard."""
    rule, header = rule.lower(), header.lower()
    if rule.startswith("*") and rule.endswith("*") and len(rule) > 1:
        return rule[1:-1] in header
    if rule.startswith("*"):
        return header.endswith(rule[1:])
    if rule.endswith("*"):
        return header.startswith(rule[:-1])
    return rule == header


class EdgeHeadersTest(unittest.TestCase):
    def check(self, name: str, answer: dict):
        """Fails when a header of the edge answer carries the name or a kept header is gone."""
        for header, content in answer.items():
            self.assertNotIn(name, header.lower(), "the edge let a header pass whose name carries the hashed name")
            self.assertNotIn(name, content.lower(), f"the edge let {header} pass with the hashed name in its content")
        lower = {header.lower() for header in answer}
        for header in INFRA:
            self.assertNotIn(header.lower(), lower, f"the edge let {header} pass")
        for header in KEPT:
            self.assertIn(header.lower(), lower, f"the edge removed {header}")

    def test_removal_rules_take_the_name_out_of_a_response(self):
        name = _name()
        rules = _removal_rules()
        self.assertIn(f"*{name}*", [rule.lower() for rule in rules], "the rule must match the name anywhere")
        answer = {
            header: content
            for header, content in _service_headers(name).items()
            if not any(_removed(rule, header) for rule in rules)
        }
        self.check(name, answer)

    def test_every_site_uses_the_shared_headers(self):
        for path in sorted(COMPOSE.glob("site*.caddy.template")):
            template = path.read_text(encoding="utf-8")
            sites = re.findall(r"(?m)^(?:__[A-Z_]+__|https://) \{$", template)
            self.assertGreaterEqual(len(sites), 4, path.name)
            self.assertEqual(
                len(re.findall(r"(?m)^(?:__[A-Z_]+__|https://) \{\n\timport security_headers$", template)),
                len(sites),
                path.name,
            )

    def test_rules_leave_request_headers_alone(self):
        # "header" changes only the response. A request_header rule would hide the CSRF token.
        self.assertNotRegex(CADDYFILE.read_text(encoding="utf-8"), r"(?m)^\s*request_header\b")

    def test_caddy_takes_the_name_out_of_a_response(self):
        docker = shlex.split(os.environ.get("EDGE_TEST_DOCKER", "docker"))
        image = re.search(r"image: (caddy:\S+)", (COMPOSE / "edge.yaml").read_text(encoding="utf-8")).group(1)
        try:
            ready = subprocess.run([*docker, "image", "inspect", image], capture_output=True, timeout=60).returncode == 0
            ready = ready or subprocess.run([*docker, "pull", image], capture_output=True, timeout=300).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ready = False
        if not ready:
            self.skipTest("Docker or the Caddy image is not available")

        name = _name()
        csrf = f"X-{name.title()}-CSRF-Token"
        sent = "\n".join(f'\theader {header} "{content}"' for header, content in _service_headers(name).items())
        sites = (
            "http://localhost:8080 {\n\timport security_headers\n\treverse_proxy 127.0.0.1:9000\n}\n"
            f'http://localhost:9000 {{\n{sent}\n\trespond "csrf={{header.{csrf}}}"\n}}\n'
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
echo SERVICE; wget -S -O /dev/null http://localhost:9000/ 2>&1
echo EDGE; wget -S -O /dev/null http://localhost:8080/ 2>&1
echo BODY; wget -q -O - --header "{csrf}: token-1" http://localhost:8080/ 2>&1; echo
echo LOG; tail -n 5 /tmp/caddy.log
"""
        run = subprocess.run(
            [*docker, "run", "--rm", "-i", "--entrypoint", "sh", image, "-s"],
            input=script, capture_output=True, text=True, timeout=120,
        )
        service, _, rest = run.stdout.partition("SERVICE")[2].partition("EDGE")
        edge, _, rest = rest.partition("BODY")
        body = rest.partition("LOG")[0]
        self.assertIn(" 200 OK", edge, run.stdout + run.stderr)
        # The fake service must really send the name, or the test proves nothing.
        self.assertIn(f"x-{name}-request-id:", service.lower())
        self.assertIn("csrf=token-1", body, "the edge changed a request header on its way to the service")
        self.check(name, dict(re.findall(r"(?m)^\s+([A-Za-z0-9-]+): (.*)$", edge)))


if __name__ == "__main__":
    unittest.main()
