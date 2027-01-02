# SPDX-License-Identifier: MIT
"""White label B4b (AJA-5545): the real edge opens the public names and closes the internal paths.

The Press edge opens a few customer paths (O-55). Every method among them has a neutral public name.
The Press app maps each name to its internal method at the start of the request
(`override_whitelisted_methods`, the B4 method of AJA-5417). The edge passes the public name on and
answers 404 to the internal path of the same method.

This file writes no method name. It reads the pairs from `PUBLIC_NAMES` in the Press request policy,
so it never holds a product name in clear text.

The test runs the pinned Caddy image with the real Caddyfile and the real Press block. A fake service
stands in for Press and answers with the path it received. The request comes from the container
itself, so it is not a Tailscale address and the customer rules apply. The test needs Docker. Set
EDGE_TEST_DOCKER when the docker command differs, for example
EDGE_TEST_DOCKER="docker --context colima". Without Docker the test is skipped.

Run: python3 -I -m unittest discover -s deploy/tests -p test_press_edge_paths.py -v
"""

import ast
import base64
import os
import re
import shlex
import subprocess
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
COMPOSE = BACKEND / "deploy/compose"
POLICY = BACKEND / "apps/press_tr/press_tr/press_identity/request_policy.py"


def public_names() -> dict:
    """`PUBLIC_NAMES` of the request policy, read from the source without the framework."""
    constants = {}
    for statement in ast.parse(POLICY.read_text(encoding="utf-8")).body:
        if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
            name = statement.targets[0].id
            if name in ("ACCOUNT_METHOD", "PUBLIC_NAMES"):
                source = ast.unparse(statement.value).replace("ACCOUNT_METHOD", repr(constants.get("ACCOUNT_METHOD")))
                constants[name] = ast.literal_eval(source)
    return constants["PUBLIC_NAMES"]


def press_site() -> str:
    """The Press block of the site template, bound to local test addresses."""
    template = (COMPOSE / "site.caddy.template").read_text(encoding="utf-8")
    block = re.search(r"(?ms)^__PRESS_HOST__ \{\n.*?^\}\n", template).group(0)
    return block.replace("__PRESS_HOST__", "http://localhost:8080").replace("__ENV__-press:8080", "127.0.0.1:9000")


class PressEdgePathTests(unittest.TestCase):
    def test_public_names_cover_the_notices(self):
        # The list must hold the server-to-server notices, or the edge test below misses them.
        methods = set(public_names().values())
        # CC-04 adds site_setup.request. CC-70 adds site_setup.progress. CC-08 adds the two team invitation link methods.
        # CC-32 adds the invitation list and the cancel. CC-20 adds subscription.stop_renewal.
        # CC-P173 adds the plan payment start and its status. CC-P212 adds the e-invoice PDF.
        # CC-P206 adds the stored card list and delete. CC-P209 adds the installment options.
        # CC-P290 adds the payment method list. CW-P40 adds the open support requests.
        # CW-P47 adds the service announcements. CC-P357 adds the Paddle payment notice.
        # CC-P344 adds the YooKassa payment notice.
        # CC-P764 adds the backup download of a closed company.
        self.assertIn("press_tr.api.support_requests.list_open_requests", methods)
        self.assertIn("press_tr.api.announcements.list_service_announcements", methods)
        self.assertIn("press_tr.renewal.stop_renewal", methods)
        self.assertIn("press_tr.outbound_email.feedback.receive", methods)
        self.assertIn("press_tr.api.billing.yookassa_webhook", methods)
        self.assertIn("press_tr.press_identity.closure_download.get_backup_links", methods)
        self.assertEqual(len(methods), 29)
        self.assertEqual(len([method for method in methods if method.startswith("press_tr.api.billing.")]), 10)

    def test_real_edge_opens_public_names_and_closes_internal_paths(self):
        docker = shlex.split(os.environ.get("EDGE_TEST_DOCKER", "docker"))
        image = re.search(r"image: (caddy:\S+)", (COMPOSE / "edge.yaml").read_text(encoding="utf-8")).group(1)
        try:
            ready = subprocess.run([*docker, "image", "inspect", image], capture_output=True, timeout=60).returncode == 0
            ready = ready or subprocess.run([*docker, "pull", image], capture_output=True, timeout=300).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ready = False
        if not ready:
            self.skipTest("Docker or the Caddy image is not available")

        names = public_names()
        public = [f"/api/method/{name}" for name in names]
        internal = [f"/api/method/{method}" for method in names.values()]
        sites = press_site() + 'http://localhost:9000 {\n\trespond "upstream {http.request.uri.path}"\n}\n'

        def packed(text: str) -> str:
            return base64.b64encode(text.encode()).decode()

        migrated = {
            f"/api/method/{names[alias]}": f"/api/method/{alias}"
            for alias in ("account.signed_out", "billing.payment_notice")
        }
        callback = f"/api/method/{names['account.sign_in_complete']}"
        probes = "\n".join(
            f'echo "PATH {path}"; wget -S -O - --post-data "" http://localhost:8080{path} 2>&1; echo'
            for path in (*public, *internal)
        )
        probes += f'\necho "PATH GET-CALLBACK"; wget -S -O - http://localhost:8080{callback} 2>&1; echo'
        script = f"""
mkdir -p /etc/caddy/sites
echo {packed((COMPOSE / "Caddyfile").read_text(encoding="utf-8"))} | base64 -d > /etc/caddy/Caddyfile
echo {packed(sites)} | base64 -d > /etc/caddy/sites/test.caddy
ATONOTA_ACME_EMAIL=test@example.invalid caddy run --config /etc/caddy/Caddyfile --adapter caddyfile >/tmp/caddy.log 2>&1 &
for try in $(seq 1 40); do
  wget -q -O /dev/null http://localhost:9000/ 2>/dev/null && break
  sleep 0.5
done
{probes}
echo LOG; tail -n 5 /tmp/caddy.log
"""
        run = subprocess.run(
            [*docker, "run", "--rm", "-i", "--entrypoint", "sh", image, "-s"],
            input=script, capture_output=True, text=True, timeout=180,
        )
        answers = {}
        for chunk in run.stdout.split("PATH ")[1:]:
            path, _, answer = chunk.partition("\n")
            answers[path.strip()] = answer
        self.assertEqual(set(answers), {*public, *internal, "GET-CALLBACK"}, run.stdout + run.stderr)
        for path in public:
            with self.subTest(public=path):
                self.assertIn(" 200 OK", answers[path], run.stdout + run.stderr)
                # The edge passes the public name on. The Press app maps it to the method.
                self.assertIn(f"upstream {path}", answers[path])
        self.assertIn("upstream /api/method/account.sign_in_complete", answers["GET-CALLBACK"])
        for path in internal:
            with self.subTest(internal=path):
                if path in migrated:
                    self.assertIn(f"upstream {migrated[path]}", answers[path])
                    continue
                self.assertIn(" 404 Not Found", answers[path], run.stdout + run.stderr)
                self.assertNotIn("upstream", answers[path])


if __name__ == "__main__":
    unittest.main()
