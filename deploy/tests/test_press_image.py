"""Tests for the Press production image and its place in the release (blocker E-2).

Design: docs/dagitim/ortamlar.md and docs/dagitim/press-imaji.md.
These tests read files and run bin/build-release with a fake docker; they need only bash.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
BACKEND = DEPLOY.parent
IMAGES = DEPLOY / "images"
PATCHES = IMAGES / "press-patches"
sys.path.insert(0, str(DEPLOY))

import release  # noqa: E402

PRESS_COMMIT = "7a4384d5eec9f0f0dce4124e9dd48b106e51222f"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

FAKE_DOCKER = r"""#!/usr/bin/env bash
{ printf 'docker'; printf '\t%s' "$@"; printf '\n'; } >>"$FAKE_LOG"
if [[ "$1" == image && "$2" == inspect ]]; then
    reference="${@: -1}"
    printf '%s@sha256:%064d\n' "${reference%:*}" 7
fi
exit 0
"""


def dockerfile():
    return (IMAGES / "press.Dockerfile").read_text()


def instructions():
    """The Dockerfile without its comment lines."""
    return "\n".join(line for line in dockerfile().splitlines() if not line.lstrip().startswith("#"))


def base_image(text):
    return re.findall(r"^FROM (\S+)", text, re.M)


def requirement_names(text):
    names = set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line and re.match(r"[A-Za-z0-9]", line):
            names.add(re.split(r"[<>=~!; \[]", line, maxsplit=1)[0].lower().replace("_", "-"))
    return names


def service_networks(text):
    """Networks of every service in stack.yaml; a service without its own list takes the anchor's.

    The file uses two forms: "networks: [a, b]" and a block of "<name>: {...}" lines below it.
    """
    def networks(block, indent):
        inline = re.search(rf"^{indent}networks: \[(.*?)\]$", block, re.M)
        if inline:
            return {name.strip() for name in inline.group(1).split(",") if name.strip()}
        nested = re.search(rf"^{indent}networks:\n((?:{indent}  \S.*\n)+)", block, re.M)
        if nested:
            return set(re.findall(rf"^{indent}  ([a-z0-9-]+):", nested.group(1), re.M))
        return None

    anchors = {}
    for match in re.finditer(r"^x-(\w+): &\1\n((?:  .*\n)+)", text, re.M):
        anchors[match.group(1)] = networks(match.group(2), "  ")
    services = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0] + "\n"
    result = {}
    for match in re.finditer(r"^  ([a-z0-9-]+):(?: &[-a-z]+)?\n((?:(?:    .*)?\n)*)", services, re.M):
        name, block = match.groups()
        own = networks(block, "    ")
        merged = re.search(r"^    <<: \*(\w+)$", block, re.M)
        result[name] = own if own is not None else anchors[merged.group(1)] if merged else set()
    return result

class PressDockerfile(unittest.TestCase):
    def test_base_is_the_pinned_tenant_base(self):
        tenant = base_image((IMAGES / "tenant.Dockerfile").read_text())
        self.assertEqual(set(base_image(dockerfile())), set(tenant))
        for reference in base_image(dockerfile()):
            self.assertRegex(reference, r"@sha256:[0-9a-f]{64}$")

    def test_press_source_is_the_pinned_commit(self):
        text = dockerfile()
        self.assertIn("ARG PRESS_TAG=v0.154.1", text)
        self.assertIn(f"ARG PRESS_COMMIT={PRESS_COMMIT}", text)
        self.assertIn('test "$(git -C apps/press rev-parse HEAD)" = "$PRESS_COMMIT"', text)

    def test_every_patch_is_checked_before_it_is_applied(self):
        text = dockerfile()
        self.assertRegex(text, r'git -C apps/press apply --check "\$patch" && git -C apps/press apply "\$patch" \|\| exit 1')

    def test_development_patch_never_enters_the_image(self):
        # O-18: patch-py314.sh and the development marker stay in the development image.
        text = instructions()
        for forbidden in ("patch-py314", "development-image", "dev/press", "UV_OVERRIDE"):
            self.assertNotIn(forbidden, text)
        ignore = (IMAGES / "press.Dockerfile.dockerignore").read_text()
        self.assertNotIn("!dev", ignore)

    def test_no_secret_and_no_site_enters_the_image(self):
        ignore = (IMAGES / "press.Dockerfile.dockerignore").read_text().splitlines()
        self.assertEqual(ignore[0], "**")
        self.assertIn("**/.env*", ignore)
        text = instructions()
        for forbidden in ("site_config.json", "new-site", "PASSWORD", "TOKEN", "SECRET"):
            self.assertNotIn(forbidden, text)

    def test_packages_come_from_the_hashed_lock_and_pass_the_check(self):
        text = dockerfile()
        self.assertIn('--no-deps --require-hashes -r "$lock"', text)
        self.assertIn("uv pip check", text)
        self.assertIn("press-pip-check.allowed", text)
        self.assertRegex(text, r"\| diff -u - /tmp/press-deps/pip-check.txt")

    def test_press_tr_and_assets_are_built_in(self):
        text = dockerfile()
        self.assertIn("COPY --chown=1000:0 apps/press_tr /home/frappe/frappe-bench/apps/press_tr", text)
        self.assertIn("bundle('production', apps='press,press_tr')", text)
        self.assertIn("compile_translations(app) for app in ('press', 'press_tr')", text)
        self.assertIn("from frappe.hooks import after_app_build", text)
        self.assertIn("resolve_name(fn)(['press', 'press_tr']) for fn in after_app_build", text)
        self.assertIn("! grep -lE '^[[:space:]]*after_(app_)?build[[:space:]]*(\\+?=|:)' apps/erpnext/*/hooks.py apps/press/*/hooks.py apps/press_tr/*/hooks.py", text)
        self.assertIn("('desk.bundle.js', 'erpnext.bundle.js', 'press.bundle.js')", text)
        self.assertIn("ARG UV_NO_CACHE=1", text)
        self.assertIn("printf '\\npress\\npress_tr\\n' >> sites/apps.txt", text)

    def test_build_tools_leave_the_image(self):
        final = dockerfile().split(" AS press\n", 1)[1]
        self.assertNotIn("apt-get", final)
        self.assertNotIn("go.dev", final)
        self.assertIn("rm -rf apps/press/node_modules apps/press/dashboard/node_modules", final)


    def test_arm64_source_build_runs_only_for_a_local_trial(self):
        # Review 1, finding 2: on arm64 the dockerfile sdist fetches Go code without a pinned
        # version. That build is allowed only with PRESS_LOCAL_ARM64_TRIAL=1; build-release never
        # sets it, so a release image never carries the unpinned Go code.
        stage = dockerfile().split(" AS dockerfile-wheel\n", 1)[1].split("\nFROM ", 1)[0]
        self.assertIn("ARG PRESS_LOCAL_ARM64_TRIAL=0", stage)
        gate = stage.index('[ "$PRESS_LOCAL_ARM64_TRIAL" = 1 ] || {')
        self.assertLess(gate, stage.index("apt-get update"))
        self.assertLess(gate, stage.index("curl "))
        self.assertNotIn("PRESS_LOCAL_ARM64_TRIAL", (DEPLOY / "bin" / "build-release").read_text())

class PatchSeries(unittest.TestCase):
    def patches(self):
        return sorted(PATCHES.glob("*.patch"))

    def test_patches_are_numbered_in_order(self):
        names = [path.name for path in self.patches()]
        self.assertGreaterEqual(len(names), 1)
        self.assertEqual([name[:4] for name in names], [f"{number:04d}" for number in range(1, len(names) + 1)])

    def test_each_patch_states_purpose_upstream_link_and_removal(self):
        for path in self.patches():
            header = path.read_text().split("diff --git", 1)[0]
            with self.subTest(patch=path.name):
                self.assertIn("Purpose:", header)
                self.assertIn("Upstream:", header)
                self.assertIn("press-python314-upstream.md", header)
                self.assertIn("Remove when", header)
                self.assertIn("O-52", header)

    def test_patches_never_touch_frappe_or_tests(self):
        for path in self.patches():
            for target in re.findall(r"^\+\+\+ b/(\S+)", path.read_text(), re.M):
                with self.subTest(patch=path.name, target=target):
                    self.assertFalse(target.startswith(("frappe/", "apps/")), target)
                    self.assertNotRegex(target, r"(^|/)test_[^/]*\.py$")

    def test_license_note_keeps_agpl(self):
        note = (PATCHES / "README.md").read_text()
        self.assertIn("AGPL-3.0", note)

    def test_record_links_the_new_decision_to_o18(self):
        record = (BACKEND / "PROJECT-RECORD.md").read_text()
        decision = re.search(r"^- \*\*O-52\..*?(?=^- \*\*O-|^## )", record, re.M | re.S)
        self.assertIsNotNone(decision)
        for term in ("O-18", "M-4", "press-patches"):
            self.assertIn(term, decision.group(0))
        self.assertIn("O-18", record)


class PressLock(unittest.TestCase):
    def test_lock_pins_every_requirement_with_hashes(self):
        lock = (IMAGES / "press-requirements.lock.txt").read_text()
        pins = {}
        for match in re.finditer(r"^([A-Za-z0-9_.-]+)==(\S+)", lock, re.M):
            pins[match.group(1).lower().replace("_", "-")] = match.group(2)
        wanted = requirement_names((IMAGES / "press-requirements.in").read_text())
        self.assertEqual(wanted - set(pins), set())
        for entry in re.split(r"\n(?=[A-Za-z0-9])", lock):
            if re.match(r"[A-Za-z0-9]", entry):
                with self.subTest(entry=entry.split(" ", 1)[0]):
                    self.assertIn("--hash=sha256:", entry)

    def test_lock_covers_press_tr_requirements(self):
        metadata = (BACKEND / "apps/press_tr/pyproject.toml").read_text()
        block = re.search(r"(?ms)^dependencies = \[(.*?)\]", metadata).group(1)
        needed = requirement_names(block.replace('"', "").replace(",", "\n")) - {"oidc-verify"}
        self.assertEqual(needed - requirement_names((IMAGES / "press-requirements.in").read_text()), set())

    def test_telegram_client_is_not_installed(self):
        # Patch 0004: python-telegram-bot 13 cannot be imported on Python 3.12 and later.
        lock = (IMAGES / "press-requirements.lock.txt").read_text()
        self.assertNotIn("python-telegram-bot", lock)

    def test_allowed_check_lines_are_explained(self):
        allowed = (IMAGES / "press-pip-check.allowed").read_text().splitlines()
        lines = [line for line in allowed if line and not line.startswith("#")]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^The package `frappe-mcp` requires ")


class ReleaseCarriesPress(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        (fake_bin / "docker").write_text(FAKE_DOCKER)
        (fake_bin / "docker").chmod(0o755)
        self.log = self.folder / "calls.log"
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "GIT_COMMIT": COMMIT,
            "BUILD_NUMBER": "42",
        }

    def build_release(self):
        out = self.folder / "out" / "release.json"
        result = subprocess.run(
            [str(DEPLOY / "bin" / "build-release"), str(out)],
            env=self.environment,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(out.read_text())

    def test_release_json_holds_the_press_image_by_digest(self):
        manifest = self.build_release()
        self.assertIn("press", manifest["components"])
        self.assertRegex(
            manifest["components"]["press"]["image"],
            r"^ghcr\.io/karacaismail/atonota-press@sha256:[0-9a-f]{64}$",
        )
        self.assertEqual(set(manifest["components"]), set(release.REQUIRED["backend"]))

    def test_apply_and_health_decide_on_press_the_same_way(self):
        # Press runs only with its image in the release and ATONOTA_PRESS_ENABLED=1 (review B1, M2).
        apply = (DEPLOY / "remote" / "apply").read_text()
        health = (DEPLOY / "bin" / "health").read_text()
        rule = 'press_on "$ATONOTA_PRESS_ENABLED"'
        self.assertIn(rule, apply)
        self.assertIn(rule, health)
        self.assertNotIn("grep -q '^ATONOTA_IMAGE_PRESS='", apply)

    def test_press_is_built_from_the_backend_folder(self):
        self.build_release()
        builds = [line.split("\t") for line in self.log.read_text().splitlines() if line.startswith("docker\tbuild")]
        press = [call for call in builds if str(IMAGES / "press.Dockerfile") in call]
        self.assertEqual(len(press), 1)
        self.assertEqual(press[0][-1], str(BACKEND))


    def test_every_release_image_is_built_for_amd64(self):
        # Review 1, finding 2 and E-15: the release images are built for linux/amd64 on any build
        # agent, so an arm64 agent cannot produce a different Press image from the same commit.
        self.build_release()
        builds = [line.split("\t") for line in self.log.read_text().splitlines() if line.startswith("docker\tbuild")]
        self.assertEqual(len(builds), len(release.REQUIRED["backend"]))
        for call in builds:
            with self.subTest(dockerfile=call[call.index("--file") + 1]):
                self.assertEqual(call[call.index("--platform") + 1], "linux/amd64")

class StackServesPress(unittest.TestCase):
    def stack(self):
        return (DEPLOY / "compose" / "stack.yaml").read_text()

    def test_press_services_use_the_release_image(self):
        text = self.stack()
        for service in ("press-web", "press-worker", "press-frontend"):
            block = re.search(rf"^  {service}:\n(.*?)(?=^  \S|^\S)", text, re.M | re.S)
            self.assertIsNotNone(block, service)
            self.assertRegex(text, r"x-press: &press\n  image: \$\{ATONOTA_IMAGE_PRESS")
            self.assertIn("<<: *press", block.group(1))
            self.assertIn("profiles: [press]", block.group(1))

    def test_only_the_press_frontend_joins_the_edge(self):
        text = self.stack()
        self.assertEqual(text.count('aliases: ["${ATONOTA_ENV:?}-press"]'), 1)
        frontend = re.search(r"^  press-frontend:\n(.*?)(?=^  \S|^\S)", text, re.M | re.S).group(1)
        self.assertIn('aliases: ["${ATONOTA_ENV:?}-press"]', frontend)
        self.assertNotIn("ports:", text)

    def test_press_has_its_own_queue(self):
        # Both benches live in /home/frappe/frappe-bench, so a shared Redis queue would let the
        # tenant worker take Press jobs.
        text = self.stack()
        self.assertIn("  press-redis-queue:", text)
        self.assertIn("  press-redis-cache:", text)

    def test_press_has_its_own_network(self):
        # Review 1, finding 1: a tenant container must not reach the Press Redis queue or
        # press-web:8000 past the front proxy. Press services join only press-internal; the
        # database joins both networks; press-frontend joins the edge as well.
        text = self.stack()
        networks = service_networks(text)
        self.assertRegex(text, r"(?m)^networks:\n(?:  .*\n)*  press-internal: \{\}")
        press = {name for name in networks if name.startswith("press-")}
        self.assertEqual(press, {"press-redis-cache", "press-redis-queue", "press-web", "press-worker",
                                 "press-socket", "press-frontend"})
        for name in press:
            with self.subTest(service=name):
                self.assertNotIn("internal", networks[name])
                self.assertIn("press-internal", networks[name])
        self.assertEqual(networks["press-frontend"], {"press-internal", "edge", "identity-press"})
        self.assertEqual(networks["press-web"], {"press-internal", "press-identity"})
        self.assertEqual(networks["tenant-db"], {"internal", "press-internal"})
        for name in set(networks) - press - {"tenant-db"}:
            with self.subTest(service=name):
                self.assertNotIn("press-internal", networks[name])
                self.assertTrue(networks[name])

    def test_press_reaches_identity_sync_only_on_a_closed_network(self):
        # Review 2, finding 1: Press left the network "internal", so the only way left to reach
        # identity-sync was a public address. The deletion and session revocation endpoints must
        # not reach the edge. press-web and identity-sync share a network without a gateway.
        text = self.stack()
        networks = service_networks(text)
        top = text.split("\nnetworks:\n")[-1]
        self.assertRegex(top, r"(?m)^  press-identity: \{internal: true\}$")
        members = {name for name, nets in networks.items() if "press-identity" in nets}
        self.assertEqual(members, {"press-web", "identity-sync"})
        self.assertEqual(networks["identity-sync"], {"internal", "press-identity", "identity-press"})
        self.assertNotIn("press-internal", networks["identity-sync"])
        edge = {name for name, nets in networks.items() if "edge" in nets}
        self.assertEqual(edge, {"tenant-frontend", "keycloak", "keycloak-peer", "press-frontend"})
        for name in ("site.caddy.template", "Caddyfile", "edge.yaml"):
            with self.subTest(edge_file=name):
                edge_text = (DEPLOY / "compose" / name).read_text()
                self.assertNotIn("identity-sync", edge_text)
                self.assertNotIn("6115", edge_text)
                self.assertNotIn("/v1/", edge_text)
        self.assertNotIn("identity-sync by their public HTTPS addresses", text)
        settings = (DEPLOY / "settings" / "press-site.production.env.example").read_text()
        self.assertRegex(settings, r"(?m)^identity_sync_url=http://identity-sync:6115$")

    def test_identity_sync_reaches_press_only_on_a_closed_network(self):
        # O-55 closes the Press APIs on the edge, so identity-sync calls Press over identity-press:
        # a network with identity-sync and press-frontend only, without a gateway. press-frontend
        # carries the Press host name there, so nginx picks the Press site from the Host header.
        text = self.stack()
        networks = service_networks(text)
        top = text.split("\nnetworks:\n")[-1]
        self.assertRegex(top, r"(?m)^  identity-press: \{internal: true\}$")
        members = {name for name, nets in networks.items() if "identity-press" in nets}
        self.assertEqual(members, {"press-frontend", "identity-sync"})
        frontend = re.search(r"(?ms)^  press-frontend:\n(.*?)(?=^  \S|\Z)", text.split("\nservices:\n", 1)[1]).group(1)
        self.assertRegex(frontend, r'(?m)^      identity-press: \{aliases: \["\$\{ATONOTA_PRESS_HOST:\?\}"\]\}$')
        settings = (DEPLOY / "settings" / "identity-sync.production.env.example").read_text()
        self.assertRegex(settings, r"(?m)^IDENTITY_SYNC_PRESS_URL=<http://Press adı:8080>$")

    PRESS_CUSTOMER_PATHS = {
        "/account-deletion",
        "/account-deletion/",
        "/assets/*",
        "/website_script.js",
        # White label B4 (AJA-5417): the browser calls these methods by neutral public names.
        # The press_tr hooks map account.sign_in, account.sign_in_complete and account.delete to
        # the sign-in start, the sign-in return and the deletion request.
        "/api/method/account.sign_in",
        "/api/method/account.sign_in_complete",
        # B4b (AJA-5545): the identity server's logout notice, by its neutral public name.
        "/api/method/account.signed_out",
        "/api/method/account.delete",
        # G-163 (O-55, item 7): a person who lost their key is not on Tailscale and cannot sign in.
        "/api/method/account.recover",
        # G-79: self sign-up opens only through the trial flow, so a signed-in customer reaches it.
        # AJA-5545: the start and the invitation are called by their neutral public names.
        "/api/method/trial.start",
        "/api/method/team.invite",
        # CC-08: a team admin makes a single-use invitation link, and the invited person uses it.
        "/api/method/team.create_invitation",
        "/api/method/team.accept_invitation",
        # CC-32: a team admin lists the invitations and cancels a pending one.
        "/api/method/team.list_invitations",
        "/api/method/team.cancel_invitation",
        # CC-04: a signed-in team owner or team admin opens a company site.
        "/api/method/site_setup.request",
        # CC-70: the same owner or admin reads the steps of the own setup request.
        "/api/method/site_setup.progress",
        # CC-P764: the owner of a closed company downloads its site backup.
        "/api/method/account.closure_backup",
        "/api/method/subscription.stop_renewal",
        # CC-P173: a team admin starts a plan payment and reads its status.
        "/api/method/billing.start_plan_checkout",
        "/api/method/billing.checkout_status",
        # CC-P212: a team admin downloads the approved e-invoice PDF.
        "/api/method/billing.invoice_pdf",
        # CC-P206: a team admin lists and removes the team's stored cards.
        "/api/method/billing.list_stored_cards",
        "/api/method/billing.delete_stored_card",
        # CC-P209: a team admin reads the installment terms of a plan.
        "/api/method/billing.installment_options",
        # CC-P290: a team admin reads the open payment methods of a market.
        "/api/method/billing.payment_methods",
        # CW-P40: a team owner lists the open support requests of the own teams.
        "/api/method/support.list_access",
        # CW-P47: the panel band reads the service announcements.
        "/api/method/service.announcements",
        # G-79 (O-55, item 8): a new person has no session and is not on Tailscale. The three trial
        # pages and the guest request are open. Each page is named, there is no `/trial/*` wildcard.
        "/trial",
        "/trial/",
        "/trial/devam",
        "/trial/devam/",
        "/trial/baslat",
        "/trial/baslat/",
        "/api/method/trial.request",
        # AJA-1753: iyzico is not on Tailscale. Its notification is signed and rate limited.
        "/api/method/billing.payment_notice",
        # CC-P357: Paddle is not on Tailscale. Its notification is signed and rate limited.
        "/api/method/billing.paddle_notice",
        # CC-P344: YooKassa is not on Tailscale. Its notice is signed and rate limited.
        "/api/method/billing.yookassa_notice",
        "/api/method/email.feedback",
    }

    def test_trial_settings_are_documented_for_production(self):
        # G-79: identity-sync sends the person back to the Press trial page. Press needs the
        # privacy notice address and its own digest key for trial requests.
        identity = (DEPLOY / "settings" / "identity-sync.production.env.example").read_text()
        self.assertRegex(identity, r"(?m)^IDENTITY_SYNC_TRIAL_AZP=press-service$")
        self.assertRegex(identity, r"(?m)^IDENTITY_SYNC_TRIAL_LINK_LIFESPAN=3600$")
        self.assertRegex(identity, r"(?m)^IDENTITY_SYNC_TRIAL_REDIRECT_URI=<https://Press adresi/trial/devam/>$")
        press = (DEPLOY / "settings" / "press-site.production.env.example").read_text()
        self.assertRegex(press, r"(?m)^press_trial_privacy_notice_url=<")
        self.assertRegex(press, r"(?m)^press_trial_signup_hmac_key=<")

    def press_block(self):
        template = (DEPLOY / "compose" / "site.caddy.template").read_text()
        return re.search(r"(?ms)^__PRESS_HOST__ \{\n(.*?)^\}", template).group(1)

    @staticmethod
    def press_routes_outside_press_block(template):
        """Lines that reach the Press container, other than the two in the Press block.

        Any upstream whose name ends in "-press" or names press-frontend counts, in any site block.
        """
        block = re.search(r"(?ms)^__PRESS_HOST__ \{\n(.*?)^\}", template)
        inside = block.group(1) if block else ""
        pattern = re.compile(r"(?m)^.*(?:__ENV__-press\b|\bpress-frontend\b|-press:\d+).*$")
        outside = template.replace(inside, "", 1) if inside else template
        lines = [line.strip() for line in pattern.findall(outside) if not line.strip().startswith("#")]
        if len(pattern.findall(inside)) != 2:
            lines.append(f"Press block has {len(pattern.findall(inside))} proxies, expected 2")
        return lines

    def test_only_the_press_block_reaches_the_press_container(self):
        # Review r3-1, finding Ö1: the test read only the Press block. A tenant line or a second
        # site block that proxies to Press would open Desk to everyone.
        template = (DEPLOY / "compose" / "site.caddy.template").read_text()
        self.assertEqual(self.press_routes_outside_press_block(template), [])
        mutations = {
            "tenant block": template.replace(
                "\treverse_proxy __ENV__-tenant:8080", "\treverse_proxy /desk* __ENV__-press:8080\n\treverse_proxy __ENV__-tenant:8080", 1),
            "new site block": template + "\nadmin.__PRESS_HOST__ {\n\treverse_proxy __ENV__-press:8080\n}\n",
            "container name": template + "\nother.__BASE_HOST__ {\n\treverse_proxy press-frontend:8080\n}\n",
        }
        for name, text in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(text, template)
                self.assertNotEqual(self.press_routes_outside_press_block(text), [])

    def test_press_desk_and_apis_stay_on_the_private_network(self):
        # Orchestrator security item (O-55, G-6, G-13, G-119): the press. host serves Desk and the
        # Press APIs only to Tailscale. Customers get only the paths of the account deletion flow.
        block = self.press_block()
        lines = [line.strip() for line in block.splitlines() if line.strip() and not line.strip().startswith("#")]
        self.assertIn("@press_private remote_ip 100.64.0.0/10 fd7a:115c:a1e0::/48", lines)
        self.assertNotRegex(block, r"private_ranges|0\.0\.0\.0/0|::/0|\b10\.\d|172\.(1[6-9]|2\d|3[01])\.|192\.168\.")
        public = re.search(r"(?m)^\s*@press_customer \{\n\s*not path /socket\.io /socket\.io/\*\n((?:\s*path .*\n)+)\s*\}", block)
        self.assertIsNotNone(public)
        paths = {word for line in public.group(1).splitlines() for word in line.split()[1:]}
        self.assertEqual(paths, self.PRESS_CUSTOMER_PATHS)
        for path in paths:
            with self.subTest(path=path):
                self.assertNotRegex(path, r"^/(app|desk|dashboard|api/resource|api/v[12])\b|^/api/\*$|^/\*$")
        # Every proxy sits behind one of the two matchers; anything else gets 404.
        handles = re.findall(r"(?ms)^\thandle( @\w+)? \{\n(.*?)^\t\}", block)
        self.assertEqual([name.strip() for name, _ in handles],
                         ["@press_private", "@press_refused", "@press_refused_path", "@press_customer", ""])
        self.assertEqual(block.count("reverse_proxy"), 2)
        for name, body in handles:
            with self.subTest(handle=name):
                if name.strip() in ("@press_customer", "@press_private"):
                    self.assertEqual(body.strip(), "reverse_proxy __ENV__-press:8080")
                else:
                    self.assertEqual(body.strip(), "respond 404")
        self.assertNotRegex(block, r"(?m)^\treverse_proxy")

    def test_press_refuses_rpc_by_cmd_and_dot_segments_first(self):
        # Frappe 16 runs a "cmd" field before it looks at the path (frappe/app.py). A public path
        # with "?cmd=" would reach any Press method. Dot segments could reach /app past nginx.
        block = self.press_block()
        # The lines inside one Caddy matcher must all hold, so each refusal is its own matcher.
        self.assertRegex(block, r"(?m)^\t@press_refused query cmd=\*$")
        self.assertRegex(block, r"(?m)^\t@press_refused_path vars_regexp \{http\.request\.orig_uri\.path\} \(\?i\)\(\\\.\\\.\|%2e\|%2f\|%5c\|")
        self.assertLess(block.index("handle @press_refused_path {"), block.index("handle @press_customer"))
        self.assertLess(block.index("handle @press_refused {"), block.index("handle @press_customer"))

    def test_edge_sends_the_press_host_to_the_press_frontend(self):
        template = (DEPLOY / "compose" / "site.caddy.template").read_text()
        block = re.search(r"__PRESS_HOST__ \{\n(.*?)\n\}", template, re.S).group(1)
        self.assertIn("reverse_proxy __ENV__-press:8080", block)


if __name__ == "__main__":
    unittest.main()
