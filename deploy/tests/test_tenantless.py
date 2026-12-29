"""Tests for the tenantless deployment mode (AJA-6699; the plan is on AJA-6688).

In alpha the Frappe site runs on Press. The server runs only four parts: keycloak, keycloak-db,
identity-sync and the edge proxy. The switch ATONOTA_TENANTLESS=1 in the environment file turns the
mode on. Every other environment keeps the full stack.

The classes follow the task: the setting, the seven security rules (one test class each), the edge
rules, Jenkins, and the server scripts with a fake docker. The server script tests need GNU tools,
so they run on Linux only, like test_remote.py.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
BACKEND = DEPLOY.parent
COMPOSE = DEPLOY / "compose"
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "remote"))
sys.dont_write_bytecode = True

import release  # noqa: E402
import settings  # noqa: E402
import test_remote  # noqa: E402
import test_settings  # noqa: E402

STACK = COMPOSE / "stack.tenantless.yaml"
FULL_STACK = COMPOSE / "stack.yaml"
TEMPLATE = COMPOSE / "site.tenantless.caddy.template"
REALM = BACKEND / "identity" / "keycloak" / "realm" / "platform-realm.json"
JENKINSFILE = DEPLOY / "jenkins" / "backend.Jenkinsfile"
SERVICES = ("keycloak-db", "keycloak-db-replica", "keycloak", "keycloak-peer", "identity-sync")
# The Press name of the site is a server setting. This name exists only in the tests.
UPSTREAM = "corecore-alpha.press-root.example"
RAW_PATH = r"vars_regexp \{http\.request\.orig_uri\.path\} (\S+)"


# One runner for every script of these tests: it runs a script with self.environment and the extra
# variables of the call (test_remote.py).
RUN = test_remote.RemoteScripts.run_script


def service_blocks(path):
    """Split the services of a compose file into {name: text}. The files use two space indents."""
    text = path.read_text(encoding="utf-8")
    body = text.split("\nservices:\n", 1)[1]
    body = re.split(r"(?m)^(?=volumes:|networks:)", body, maxsplit=1)[0]
    blocks = {}
    for match in re.finditer(r"(?ms)^  ([a-z][a-z0-9-]*):(?: &[-a-z]+)?\n(.*?)(?=^  [a-z]|\Z)", body):
        blocks[match.group(1)] = match.group(2)
    return blocks


def code_lines(path):
    """Lines of a config file without comment lines."""
    return [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]


def site_blocks(text):
    """Split a Caddy site file into {address line: block text}."""
    blocks = {}
    for match in re.finditer(r"(?ms)^([^\s#{}][^{}\n]*) \{\n(.*?)^\}", text):
        blocks[match.group(1)] = match.group(2)
    return blocks


def alpha():
    return release.load_environments()["alpha"]


class Setting(unittest.TestCase):
    def test_only_alpha_turns_the_mode_on(self):
        environments = release.load_environments()
        self.assertEqual(environments["alpha"]["ATONOTA_TENANTLESS"], "1")
        for name in ("beta", "rc", "prod"):
            self.assertEqual(environments[name]["ATONOTA_TENANTLESS"], "0", name)

    def test_other_environment_files_do_not_name_the_switch(self):
        # beta, rc and prod get no new decision: their files stay as they are.
        for name in ("beta", "rc", "prod"):
            text = (DEPLOY / "environments" / f"{name}.env").read_text(encoding="utf-8")
            self.assertNotIn("ATONOTA_TENANTLESS", text, name)
            self.assertNotIn("ATONOTA_REGISTRATION_ALLOWED", text, name)

    def folder_with(self, **changes):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        shutil.copytree(DEPLOY / "environments", folder / "environments")
        for name, lines in changes.items():
            path = folder / "environments" / f"{name}.env"
            text = path.read_text(encoding="utf-8")
            for key, setting in lines.items():
                text = re.sub(rf"(?m)^{key}=.*\n", "", text) + f"{key}={setting}\n"
            path.write_text(text, encoding="utf-8")
        return folder / "environments"

    def test_switch_must_be_zero_or_one(self):
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_TENANTLESS"):
            release.load_environments(self.folder_with(alpha={"ATONOTA_TENANTLESS": "yes"}))

    def test_tenantless_refuses_the_press_switch(self):
        # Press shares the tenant database of the full stack; the mode has no such database.
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_TENANTLESS"):
            release.load_environments(self.folder_with(alpha={"ATONOTA_PRESS_ENABLED": "1"}))

    def test_strict_environments_refuse_the_mode(self):
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_TENANTLESS"):
            release.load_environments(self.folder_with(rc={"ATONOTA_TENANTLESS": "1"}))

    def test_release_carries_the_tenantless_files(self):
        for name in ("compose/stack.tenantless.yaml", "compose/site.tenantless.caddy.template",
                     "settings/site-upstream.production.env.example"):
            self.assertIn(name, release.NEEDED)

    def test_tenantless_release_needs_only_the_identity_images(self):
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in ("keycloak", "identity-sync")}
        release.check_manifest(release.new_manifest("backend", "a" * 40, 1, components), "alpha")

    def test_tenantless_stack_holds_exactly_the_identity_services(self):
        # The edge proxy has its own file (edge.yaml).
        self.assertEqual(set(service_blocks(STACK)), set(SERVICES))
        self.assertNotIn("${ATONOTA_IMAGE_TENANT", STACK.read_text(encoding="utf-8"))

    def test_identity_services_keep_the_settings_of_the_full_stack(self):
        # Two files describe keycloak. A setting added to one must reach the other.
        full, lean = service_blocks(FULL_STACK), service_blocks(STACK)
        for name in SERVICES:
            for line in full[name].splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("networks:"):
                    continue
                # Press has no network here, and the registration line has no default in this file.
                if "press" in stripped or stripped.startswith("ATONOTA_REGISTRATION_ALLOWED:"):
                    continue
                with self.subTest(service=name, line=stripped):
                    self.assertIn(stripped, lean[name])


class Rule1NoDockerSocket(unittest.TestCase):
    def test_no_identity_container_mounts_the_docker_socket(self):
        for name, block in service_blocks(STACK).items():
            with self.subTest(service=name):
                self.assertNotIn("docker.sock", block)
                self.assertNotIn("/var/run", block)
                self.assertNotIn("privileged", block)
                for volume in re.findall(r"(?m)^\s+- (/[^:\s]+):", block):
                    self.fail(f"{name} mounts the host path {volume}")
        self.assertNotIn("docker.sock", STACK.read_text(encoding="utf-8"))


class Rule2ContainerRights(unittest.TestCase):
    def test_every_identity_container_runs_without_root_and_without_capabilities(self):
        for name, block in service_blocks(STACK).items():
            with self.subTest(service=name):
                if "    <<: *keycloak-service" in block:
                    self.assertEqual(name, "keycloak-peer")
                    block += "\n" + service_blocks(STACK)["keycloak"]
                user = re.search(r'(?m)^    user: "(\d+):(\d+)"$', block)
                self.assertIsNotNone(user, f"{name} names no numeric user")
                self.assertNotEqual(user.group(1), "0", f"{name} runs as root")
                self.assertIn("    cap_drop: [ALL]\n", block)
                self.assertIn('    security_opt: ["no-new-privileges:true"]\n', block)
                self.assertNotIn("cap_add", block)


class Rule3UpstreamCertificate(unittest.TestCase):
    def test_no_edge_file_turns_certificate_checks_off(self):
        for path in sorted(COMPOSE.iterdir()):
            with self.subTest(file=path.name):
                self.assertNotIn("tls_insecure_skip_verify", path.read_text(encoding="utf-8"))

    def test_site_is_reached_over_https_with_its_own_name(self):
        tenant = site_blocks(TEMPLATE.read_text(encoding="utf-8"))["__TENANT_SITES__"]
        targets = re.findall(r"reverse_proxy (\S+)", tenant)
        self.assertTrue(targets)
        self.assertEqual(set(targets), {"https://__SITE_UPSTREAM__"})
        self.assertIn("tls_server_name __SITE_UPSTREAM__", tenant)
        self.assertNotIn("http://", "\n".join(code_lines(TEMPLATE)))


class Rule4ServedNames(unittest.TestCase):
    def test_template_serves_only_the_four_name_groups(self):
        blocks = site_blocks(TEMPLATE.read_text(encoding="utf-8"))
        self.assertEqual(set(blocks), {"__BASE_HOST__", "__ID_HOST__", "__ID_API_HOST__", "__TENANT_SITES__"})

    def test_alpha_names_are_the_four_recorded_names(self):
        # The task writes these four names out, so this test does too.
        settings_of_alpha = alpha()
        names = [settings_of_alpha["ATONOTA_BASE_HOST"], *settings_of_alpha["ATONOTA_TENANT_SITES"].split(),
                 settings_of_alpha["ATONOTA_ID_HOST"], settings_of_alpha["ATONOTA_ID_API_HOST"]]
        self.assertEqual(names, [
            ".".join(("alpha", "corecore", "dev")),
            ".".join(("demo", "app", "alpha", "corecore", "dev")),
            ".".join(("pass", "alpha", "idpass", "dev")),
            ".".join(("api", "alpha", "idpass", "dev")),
        ])

    def test_on_demand_tls_is_off(self):
        tenantless_files = (
            TEMPLATE,
            STACK,
            COMPOSE / "Caddyfile.inner",
            COMPOSE / "edge.loopback.yaml",
        )
        for path in tenantless_files:
            with self.subTest(file=path.name):
                text = "\n".join(code_lines(path))
                self.assertNotIn("on_demand", text)
        for path in sorted(COMPOSE.iterdir()):
            with self.subTest(file=path.name):
                text = "\n".join(code_lines(path))
                self.assertNotRegex(text, r"(?m)^\s*\*\.")
        # Full-stack edge enables on-demand TLS only behind the internal verification ask check (CC-P353).
        caddy_text = "\n".join(code_lines(COMPOSE / "Caddyfile"))
        self.assertIn("on_demand_tls {", caddy_text)
        self.assertIn("ask http://127.0.0.1:2020/_internal/tls-domain", caddy_text)

    def test_no_wildcard_or_catch_all_site(self):
        for address in site_blocks(TEMPLATE.read_text(encoding="utf-8")):
            self.assertRegex(address, r"^__[A-Z_]+__$")


class Rule5PanelAssets(unittest.TestCase):
    def setUp(self):
        self.tenant = site_blocks(TEMPLATE.read_text(encoding="utf-8"))["__TENANT_SITES__"]
        self.file = re.compile(re.search(r"@panel_file " + RAW_PATH, self.tenant).group(1))
        self.other = re.compile(re.search(r"@panel_other " + RAW_PATH, self.tenant).group(1))

    def test_a_plain_file_under_the_folder_is_served(self):
        for path in ("/panel/assets/index-abc123.js", "/panel/assets/index-abc123.css",
                     "/panel/assets/Outfit-latin.woff2", "/panel/assets/a"):
            with self.subTest(path=path):
                self.assertIsNotNone(self.file.search(path))

    def test_everything_else_under_the_folder_is_refused(self):
        refused = (
            "/panel/assets/",  # folder listing
            "/panel/assets",
            "/panel/assets/../../api/method/ping",
            "/panel/assets/..",
            "/panel/assets/..%2f..%2fprivate/files/x",
            "/panel/assets/%2e%2e/%2e%2e/site_config.json",
            "/panel/assets/a%2Fb.js",
            "/panel/assets/a%5cb.js",
            "/panel/assets/a\\b.js",
            "/panel/assets//x.js",
            "/panel/assets/sub/x.js",
            "/panel/assets/.hidden",
            "/panel/assets/x.js/",
            "/PANEL/ASSETS/x.js",
            "/panel//assets/x.js",
            "//panel/assets/x.js",
            "/panel/assets%2fx.js",
        )
        for path in refused:
            with self.subTest(path=path):
                self.assertIsNone(self.file.search(path), "the path would be rewritten")
                self.assertIsNotNone(self.other.search(path), "the path would reach the site")

    def test_other_paths_are_left_to_the_site(self):
        for path in ("/", "/panel", "/panel/", "/panel/users", "/api/method/ping", "/assets/frappe/x.js",
                     "/panel-assets", "/panel/assetsx"):
            with self.subTest(path=path):
                self.assertIsNone(self.file.search(path))
                self.assertIsNone(self.other.search(path))

    def test_refused_paths_get_404_before_the_site_is_reached(self):
        lines = [line.strip() for line in self.tenant.splitlines()]
        refuse = lines.index("handle @panel_other {")
        self.assertEqual(lines[refuse + 1], "respond 404")
        # "handle" blocks exclude each other, so a refused path never reaches the proxy.
        self.assertEqual(sum(line.startswith("reverse_proxy") for line in lines), 2)
        self.assertNotIn("file_server", self.tenant)
        self.assertNotIn("browse", self.tenant)


class EdgeTranslation(unittest.TestCase):
    """Acceptance 2 and 3: the asset path translation, the site proxy and the root redirect."""

    def setUp(self):
        self.blocks = site_blocks(TEMPLATE.read_text(encoding="utf-8"))

    def test_asset_requests_are_translated_to_the_app_folder(self):
        tenant = self.blocks["__TENANT_SITES__"]
        block = re.search(r"(?ms)^\thandle @panel_file \{\n(.*?)^\t\}", tenant).group(1)
        # {path} is "/panel/assets/<file>", so the site gets /assets/platform_core/panel/assets/<file>.
        self.assertIn("rewrite * /assets/platform_core{path}\n", block)
        self.assertIn("reverse_proxy https://__SITE_UPSTREAM__", block)

    def test_every_other_request_goes_to_the_site_on_press(self):
        tenant = self.blocks["__TENANT_SITES__"]
        block = re.search(r"(?ms)^\thandle \{\n(.*?)^\t\}", tenant).group(1)
        self.assertIn("reverse_proxy https://__SITE_UPSTREAM__", block)
        self.assertIn("header_up Host __SITE_UPSTREAM__", block)
        self.assertNotIn("rewrite", block)

    def test_site_name_is_not_written_in_the_repository(self):
        # The Press name comes from the server setting ATONOTA_SITE_UPSTREAM_HOST.
        for path in (TEMPLATE, STACK, DEPLOY / "remote" / "apply", DEPLOY / "environments" / "alpha.env"):
            self.assertNotIn("corecore-alpha", path.read_text(encoding="utf-8"), path.name)

    def test_root_name_redirects_to_the_panel_of_the_first_site(self):
        base = self.blocks["__BASE_HOST__"]
        self.assertIn("redir https://__FIRST_SITE__/panel 302", base)
        first = alpha()["ATONOTA_TENANT_SITES"].split()[0]
        self.assertEqual(f"https://{first}/panel",
                         "https://" + ".".join(("demo", "app", "alpha", "corecore", "dev")) + "/panel")

    def test_every_site_block_sets_the_security_headers(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(text.count("import security_headers"), len(self.blocks))


class Rule6SyncTarget(unittest.TestCase):
    """identity-sync reaches the site over the internet, so the address is checked before a release."""

    def setUp(self):
        self.etc = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.etc)
        test_settings.fill_server(self.etc, "alpha")
        self.site = alpha()["ATONOTA_TENANT_SITES"].split()[0]
        test_settings.write_env(self.etc / "alpha" / "site-upstream.env", {"ATONOTA_SITE_UPSTREAM_HOST": UPSTREAM})

    def check(self, base_url):
        values = test_settings.filled("identity-sync")
        values["IDENTITY_SYNC_TENANTS"] = json.dumps(
            [{"name": "tenant1", "base_url": base_url, "organization": "tenant1"}], separators=(",", ":"))
        test_settings.write_env(self.etc / "alpha" / "identity-sync.env", values)
        return settings.check_files("alpha", DEPLOY / "settings", self.etc, tenantless=True, sites=[self.site])

    def test_https_address_of_the_site_passes(self):
        self.assertEqual(self.check(f"https://{self.site}"), [])

    def test_http_address_is_refused(self):
        problems = self.check(f"http://{self.site}")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("IDENTITY_SYNC_TENANTS", problems[0])

    def test_another_host_is_refused(self):
        for address in ("https://example.org", f"https://{self.site}.example.org", f"https://{self.site}:8443",
                        f"https://user@{self.site}", f"https://{self.site}/path", "https://10.0.0.5"):
            with self.subTest(address=address):
                problems = self.check(address)
                self.assertEqual(len(problems), 1, problems)
                self.assertNotIn(address, problems[0], "the check prints no value")

    def test_full_stack_keeps_its_own_rule(self):
        # Other environments reach the site inside the server; their check does not change.
        values = test_settings.filled("identity-sync")
        test_settings.write_env(self.etc / "alpha" / "identity-sync.env", values)
        self.assertEqual(settings.check_files("alpha", DEPLOY / "settings", self.etc), [])

    def test_client_never_turns_certificate_checks_off(self):
        package = BACKEND / "identity" / "identity_sync" / "identity_sync"
        for path in sorted(package.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                for word in ("_create_unverified_context", "CERT_NONE", "check_hostname = False", "verify=False"):
                    self.assertNotIn(word, text)

    def test_tenant_files_are_not_needed(self):
        for name in ("tenant.env", "tenant-db.env"):
            (self.etc / "alpha" / name).unlink()
        self.assertEqual(self.check(f"https://{self.site}"), [])

    def test_missing_upstream_file_is_named(self):
        (self.etc / "alpha" / "site-upstream.env").unlink()
        problems = self.check(f"https://{self.site}")
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("site-upstream.env", problems[0])

    def test_upstream_must_be_a_plain_host_name(self):
        for name in ("https://x.example", "x.example/path", "x.example:443", "x", "x.example;reload", "*.example",
                      "X.Example", self.site):
            with self.subTest(name=name):
                test_settings.write_env(self.etc / "alpha" / "site-upstream.env",
                                        {"ATONOTA_SITE_UPSTREAM_HOST": name})
                with self.assertRaises(settings.SettingsError):
                    settings.site_upstream(self.etc, "alpha", [self.site])
        test_settings.write_env(self.etc / "alpha" / "site-upstream.env", {"ATONOTA_SITE_UPSTREAM_HOST": UPSTREAM})
        self.assertEqual(settings.site_upstream(self.etc, "alpha", [self.site]), UPSTREAM)


class Rule7Registration(unittest.TestCase):
    def test_alpha_closes_registration_and_the_others_keep_it(self):
        environments = release.load_environments()
        self.assertEqual(environments["alpha"]["ATONOTA_REGISTRATION_ALLOWED"], "false")
        for name in ("beta", "rc", "prod"):
            self.assertEqual(environments[name]["ATONOTA_REGISTRATION_ALLOWED"], "true", name)

    def test_realm_reads_the_setting_and_stays_open_without_it(self):
        realm = json.loads(REALM.read_text(encoding="utf-8"))
        self.assertEqual(realm["registrationAllowed"], "${ATONOTA_REGISTRATION_ALLOWED:true}")

    def test_both_stacks_pass_the_setting_to_keycloak(self):
        self.assertIn("ATONOTA_REGISTRATION_ALLOWED: ${ATONOTA_REGISTRATION_ALLOWED:?",
                      service_blocks(STACK)["keycloak"])
        # A release from before this setting has no value in host.env; it keeps registration open.
        self.assertIn("ATONOTA_REGISTRATION_ALLOWED: ${ATONOTA_REGISTRATION_ALLOWED:-true}",
                      service_blocks(FULL_STACK)["keycloak"])

    def test_value_must_be_true_or_false(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        shutil.copytree(DEPLOY / "environments", folder / "environments")
        path = folder / "environments" / "alpha.env"
        path.write_text(re.sub(r"(?m)^ATONOTA_REGISTRATION_ALLOWED=.*$", "ATONOTA_REGISTRATION_ALLOWED=0",
                               path.read_text(encoding="utf-8")), encoding="utf-8")
        with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_REGISTRATION_ALLOWED"):
            release.load_environments(folder / "environments")

    def test_packed_alpha_file_carries_the_closed_setting(self):
        text = release.environment_text(alpha())
        self.assertIn("ATONOTA_REGISTRATION_ALLOWED=false\n", text)
        self.assertIn("ATONOTA_TENANTLESS=1\n", text)


class Jenkins(unittest.TestCase):
    def setUp(self):
        self.text = JENKINSFILE.read_text(encoding="utf-8")
        self.code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("//"))

    def test_job_has_no_scheduled_and_no_outside_trigger(self):
        # Acceptance 6. A person starts the job; nothing else may.
        self.assertNotRegex(self.code, r"\btriggers\s*\{")
        for word in ("cron", "pollSCM", "githubPush", "upstream(", "GenericTrigger", "pipelineTriggers",
                     "parameterizedCron", "bitbucketPush", "gitlab("):
            with self.subTest(word=word):
                self.assertNotIn(word, self.code)

    def test_the_check_finds_a_trigger(self):
        self.assertRegex("    triggers {\n        githubPush()\n    }", r"\btriggers\s*\{")

    def test_job_builds_only_main(self):
        self.assertIn("scmVars.GIT_BRANCH in ['origin/main', 'main']", self.code)
        self.assertRegex(self.code, r"error\('[^']*main[^']*'\)")
        self.assertNotRegex(self.code, r"(?i)CHANGE_ID|pull request")

    def test_beta_step_is_skipped_in_tenantless_mode(self):
        stage = self.code[self.code.index("stage('Move to beta')"):]
        self.assertIn("beforeInput true", stage)
        self.assertIn("expression { env.TENANTLESS != '1' }", stage)
        self.assertIn("env.TENANTLESS = ", self.code)

    def build(self, **switch):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        fake_bin = folder / "bin"
        fake_bin.mkdir()
        (fake_bin / "docker").write_text(
            "#!/usr/bin/env bash\n"
            'printf \'%s\\n\' "$*" >>"$FAKE_LOG"\n'
            'if [[ "$1 $2" == "image inspect" ]]; then last="${@: -1}"; '
            'printf \'%s@sha256:%064d\\n\' "${last%%:*}" 7; fi\n')
        (fake_bin / "docker").chmod(0o755)
        log = folder / "docker.log"
        self.environment = {key: text for key, text in os.environ.items() if key != "ATONOTA_TENANTLESS"}
        self.environment.update({"PATH": f"{fake_bin}:{os.environ['PATH']}", "FAKE_LOG": str(log),
                                 "GIT_COMMIT": "a" * 40, "BUILD_NUMBER": "3"})
        finished = RUN(self, DEPLOY / "bin" / "build-release", str(folder / "out" / "release.json"), **switch)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        built = re.findall(r"(?m)^build .*--tag \S+/atonota-([a-z-]+):", log.read_text())
        return built, json.loads((folder / "out" / "release.json").read_text())

    def test_tenantless_build_holds_only_the_identity_images(self):
        built, manifest = self.build(ATONOTA_TENANTLESS="1")
        self.assertEqual(built, ["keycloak", "identity-sync"])
        self.assertEqual(sorted(manifest["components"]), ["identity-sync", "keycloak"])

    def test_full_build_still_holds_every_image(self):
        built, manifest = self.build()
        self.assertEqual(built, ["tenant", "keycloak", "identity-sync", "press"])
        self.assertEqual(sorted(manifest["components"]), ["identity-sync", "keycloak", "press", "tenant"])

    def test_job_passes_the_switch_of_alpha_to_the_build(self):
        self.assertIn("env-show alpha | sed -n 's/^ATONOTA_TENANTLESS=//p'", self.code)
        self.assertIn('ATONOTA_TENANTLESS="$TENANTLESS" deploy/bin/build-release release/release.json', self.code)


class DeployFromJenkins(unittest.TestCase):
    """bin/deploy and bin/health with a fake ssh, scp and curl."""

    FAKE = """#!/usr/bin/env python3
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(name + "\\t" + "\\t".join(sys.argv[1:]) + "\\n")
if name == "ssh":
    print(os.environ.get("FAKE_RELEASE_ID", ""))
elif name == "curl":
    url = sys.argv[-1]
    answers = json.loads(os.environ["FAKE_ANSWERS"])
    for fragment, answer in answers:
        if fragment in url:
            print(answer)
            break
"""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        for name in ("ssh", "scp", "curl"):
            (fake_bin / name).write_text(self.FAKE)
            (fake_bin / name).chmod(0o755)
        self.log = self.folder / "calls.log"
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in ("keycloak", "identity-sync")}
        self.manifest = release.new_manifest("backend", "a" * 40, 4, components)
        self.release = self.folder / "release"
        self.release.mkdir()
        (self.release / "release.json").write_text(json.dumps(self.manifest))
        release.pack_deploy(DEPLOY, self.release, "a" * 40)
        self.hosts = alpha()
        self.site = self.hosts["ATONOTA_TENANT_SITES"].split()[0]

    def answers(self, **changes):
        answers = {
            "openid-configuration": json.dumps(
                {"issuer": f"https://{self.hosts['ATONOTA_ID_HOST']}/realms/platform"}, separators=(",", ":")),
            "/admin/": "404",
            f"https://{self.hosts['ATONOTA_ID_API_HOST']}/": "404",
            "/api/method/ping": "404 0",
            f"https://{self.site}/panel": "302 /login",
        }
        answers.update(changes)
        return json.dumps(list(answers.items()))

    def run_script(self, name, **changes):
        self.environment = {**os.environ, "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}",
                            "FAKE_LOG": str(self.log), "FAKE_RELEASE_ID": self.manifest["release_id"]}
        return RUN(self, DEPLOY / "bin" / name, "alpha", str(self.release), FAKE_ANSWERS=self.answers(**changes))

    def test_deploy_sends_the_tenantless_files(self):
        finished = self.run_script("deploy")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        sent = [word for line in self.log.read_text().splitlines() if line.startswith("scp")
                for word in line.split("\t")]
        for name in ("stack.tenantless.yaml", "site.tenantless.caddy.template",
                     "site-upstream.production.env.example"):
            self.assertTrue(any(word.endswith("/" + name) for word in sent), name)

    def test_health_probes_the_site_from_outside_over_https(self):
        finished = self.run_script("health")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertIn(f"pass https://{self.site}/api/method/ping", finished.stdout)
        self.assertIn(f"pass https://{self.site}/panel", finished.stdout)
        self.assertIn("pass identity gateway closed", finished.stdout)
        self.assertIn(f"health record of {self.manifest['release_id']} stored in alpha", finished.stdout)
        calls = [line.split("\t") for line in self.log.read_text().splitlines() if line.startswith("curl")]
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call[-1].startswith("https://"), call)
            self.assertNotIn("--insecure", call)
            self.assertNotIn("-k", call)
        # The site has no container on this server; the probe uses its public name.
        self.assertFalse(any(UPSTREAM in call[-1] for call in calls))

    def test_health_fails_when_the_site_does_not_answer(self):
        for bad_answer in ("Bad Gateway", '{"message":"pong"}', "404 1"):
            with self.subTest(bad_answer=bad_answer):
                finished = self.run_script("health", **{"/api/method/ping": bad_answer})
                self.assertNotEqual(finished.returncode, 0)
                self.assertIn("expected empty 404", finished.stderr)

    def test_health_fails_when_the_panel_does_not_ask_for_sign_in(self):
        finished = self.run_script("health", **{f"https://{self.site}/panel": "200 "})
        self.assertNotEqual(finished.returncode, 0)


RS = test_remote.RemoteScripts


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class ServerScripts(unittest.TestCase):
    """remote/apply, status, backup and rollback in tenantless mode, with the fake docker."""

    incoming = RS.incoming
    run_script = RS.run_script
    run_remote = RS.run_remote
    calls = RS.calls
    index = RS.index
    link = RS.link

    def setUp(self):
        RS.setUp(self)
        self.environment["FAKE_SERVICES"] = "keycloak-db keycloak identity-sync"
        self.environment["FAKE_PS"] = (
            "keycloak-db running healthy\\nkeycloak running healthy\\nidentity-sync running \\n")
        self.site = alpha()["ATONOTA_TENANT_SITES"].split()[0]
        # The server keeps no tenant file in this mode.
        for name in ("tenant.env", "tenant-db.env", "press.env"):
            (self.etc / "alpha" / name).unlink()
        values = test_settings.filled("identity-sync")
        values["IDENTITY_SYNC_TENANTS"] = json.dumps(
            [{"name": "tenant1", "base_url": f"https://{self.site}", "organization": "tenant1"}],
            separators=(",", ":"))
        test_settings.write_env(self.etc / "alpha" / "identity-sync.env", values)
        test_settings.write_env(self.etc / "alpha" / "site-upstream.env", {"ATONOTA_SITE_UPSTREAM_HOST": UPSTREAM})

    def release(self, number):
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{number:064x}"}
                      for name in ("keycloak", "identity-sync")}
        return release.new_manifest("backend", test_remote.commit(number), number, components)

    def apply(self, number, **extra):
        folder = self.incoming("alpha", self.release(number))
        # These tests cover the mode with the public edge. The edge behind the proxy of the server
        # has its own tests (test_edge_behind_host_proxy.py).
        mode_file = folder / "alpha.env"
        mode_file.write_text(test_remote.public_edge(mode_file.read_text()))
        return self.run_script(folder / "apply", "alpha", str(folder), **extra)

    def install(self):
        finished = self.apply(1, ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(finished.returncode, 0, finished.stderr)

    def id(self, number):
        return f"backend-{test_remote.commit(number)[:12]}-b{number}"

    def assert_no_tenant_call(self):
        for line in self.calls():
            for word in ("tenant-", "bench", "maintenance", "stack.yaml", "press"):
                self.assertNotIn(word, line)

    def test_first_install_starts_only_the_identity_services(self):
        self.install()
        self.assert_no_tenant_call()
        self.assertTrue(all("stack.tenantless.yaml" in line for line in self.calls() if "atonota-alpha " in line))
        pull = self.index(" pull --quiet")
        database = self.index("up --detach --wait --wait-timeout 600 keycloak-db keycloak")
        start = self.index("--remove-orphans")
        reload = self.index("caddy reload")
        self.assertLess(pull, database)
        self.assertLess(database, start)
        self.assertLess(start, reload)
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/{self.id(1)}")
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())

    def test_edge_file_serves_exactly_the_four_names(self):
        self.install()
        site = (self.root / "edge" / "sites" / "alpha.caddy").read_text()
        self.assertNotIn("__", site)
        hosts = alpha()
        blocks = site_blocks(site)
        self.assertEqual(set(blocks), {hosts["ATONOTA_BASE_HOST"], hosts["ATONOTA_ID_HOST"],
                                       hosts["ATONOTA_ID_API_HOST"], self.site})
        self.assertEqual(len(blocks), 4)
        self.assertIn(f"redir https://{self.site}/panel 302", blocks[hosts["ATONOTA_BASE_HOST"]])
        self.assertIn(f"reverse_proxy https://{UPSTREAM}", blocks[self.site])
        self.assertIn(f"header_up Host {UPSTREAM}", blocks[self.site])
        self.assertIn("reverse_proxy alpha-keycloak:8080", blocks[hosts["ATONOTA_ID_HOST"]])
        self.assertNotIn("tls_insecure_skip_verify", site)
        self.assertNotIn("alpha-tenant", site)

    def test_missing_upstream_setting_stops_before_any_change(self):
        (self.etc / "alpha" / "site-upstream.env").unlink()
        finished = self.apply(1, ATONOTA_FIRST_INSTALL="1")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("site-upstream.env", finished.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())

    def test_sync_address_over_http_stops_before_any_change(self):
        values = test_settings.filled("identity-sync")
        values["IDENTITY_SYNC_TENANTS"] = json.dumps(
            [{"name": "tenant1", "base_url": f"http://{self.site}", "organization": "tenant1"}],
            separators=(",", ":"))
        test_settings.write_env(self.etc / "alpha" / "identity-sync.env", values)
        finished = self.apply(1, ATONOTA_FIRST_INSTALL="1")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("IDENTITY_SYNC_TENANTS", finished.stderr)
        self.assertEqual(self.calls(), [])

    def test_next_release_backs_up_after_the_writers_stop(self):
        self.install()
        self.log.unlink()
        finished = self.apply(2)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assert_no_tenant_call()
        stop = self.index("stop identity-sync keycloak")
        dump = self.index("pg_dump")
        start = self.index("--remove-orphans")
        self.assertLess(stop, dump)
        self.assertLess(dump, start)
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/{self.id(2)}")
        self.assertEqual(self.link("alpha", "backend-previous"), f"releases/{self.id(1)}")
        backup = Path((self.root / "alpha" / "releases" / self.id(2) / "backup-before").read_text().strip())
        self.assertTrue((backup / "keycloak.dump").is_file())
        self.assertTrue((backup / "identity-sync.sqlite3").is_file())
        self.assertFalse((backup / "tenant").exists())

    def test_status_reports_the_release(self):
        self.install()
        self.log.unlink()
        finished = self.run_remote("alpha", "status", "backend")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual(finished.stdout.strip(), self.id(1))
        self.assert_no_tenant_call()

    def test_status_sees_a_stopped_service(self):
        self.install()
        finished = self.run_remote(
            "alpha", "status", "backend",
            FAKE_PS="keycloak-db running healthy\\nkeycloak exited \\nidentity-sync running \\n")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("keycloak", finished.stderr)

    def test_failed_start_returns_to_the_old_release(self):
        self.install()
        finished = self.apply(2, FAKE_FAIL=f"{self.id(2)}/stack.tenantless.yaml up --detach --wait --wait-timeout 600 --remove-orphans")
        self.assertNotEqual(finished.returncode, 0)
        self.log.unlink()
        finished = self.run_remote("alpha", "rollback", "backend", "--failed", self.id(2))
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assert_no_tenant_call()
        self.index(f"{self.id(1)}/stack.tenantless.yaml up --detach --wait")
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/{self.id(1)}")
        self.assertEqual(self.link("alpha", "backend-failed"), f"releases/{self.id(2)}")
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())

    def test_rollback_of_the_current_release_returns_to_previous(self):
        self.install()
        self.assertEqual(self.apply(2).returncode, 0)
        self.log.unlink()
        finished = self.run_remote("alpha", "rollback", "backend")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assert_no_tenant_call()
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/{self.id(1)}")

    def test_rollback_with_restore_brings_the_identity_data_back(self):
        self.install()
        finished = self.apply(2, FAKE_FAIL=f"{self.id(2)}/stack.tenantless.yaml up --detach --wait --wait-timeout 600 --remove-orphans")
        self.assertNotEqual(finished.returncode, 0)
        self.log.unlink()
        finished = self.run_remote("alpha", "rollback", "backend", "--failed", self.id(2), "--restore-backup")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assert_no_tenant_call()
        down = self.index("down --remove-orphans")
        restore = self.index("pg_restore")
        self.assertLess(down, restore)
        self.index("cat >/data/identity_sync.sqlite3")
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/{self.id(1)}")

    def test_full_stack_release_is_refused_after_a_tenantless_one(self):
        # "--remove-orphans" would remove the containers of the other mode. A person decides.
        self.install()
        self.log.unlink()
        folder = self.incoming("alpha", RS.backend(self, 2))
        env_file = folder / "alpha.env"
        env_file.write_text(re.sub(r"(?m)^ATONOTA_TENANTLESS=.*$", "ATONOTA_TENANTLESS=0", env_file.read_text()))
        for name in ("tenant.env", "tenant-db.env"):
            test_settings.write_env(self.etc / "alpha" / name, test_settings.filled(name[:-4]))
        finished = self.run_script(folder / "apply", "alpha", str(folder))
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("tenantless", finished.stderr)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
