"""Tests for the Jenkins side: bin/ scripts with a fake ssh and scp, and rules of the Jenkinsfiles.

The fake ssh writes its arguments to a log and runs nothing. These tests need only bash, so they
also run on macOS. Design: docs/dagitim/ortamlar.md.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
JENKINS = DEPLOY / "jenkins"
sys.path.insert(0, str(DEPLOY))

import release  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "a" * 64
# alpha and beta share the b3d server (HZ-42). The name comes from the environment file.
B3D = release.load_environments()["alpha"]["ATONOTA_SSH_HOST"]

FAKE = r"""#!/usr/bin/env bash
{ printf '%s' "$(basename "$0")"; printf '\t%s' "$@"; printf '\n'; } >>"$FAKE_LOG"
exit 0
"""


def manifest(**overrides):
    components = {
        name: {"image": f"ghcr.io/karacaismail/atonota-{name}@{DIGEST}"}
        for name in ("tenant", "keycloak", "identity-sync")
    }
    data = release.new_manifest("backend", COMMIT, 7, components)
    data.update(overrides)
    return data


class DeployScript(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        for name in ("ssh", "scp"):
            (fake_bin / name).write_text(FAKE)
            (fake_bin / name).chmod(0o755)
        self.log = self.folder / "calls.log"
        self.environment = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "FAKE_LOG": str(self.log)}
        self.release = self.folder / "release"
        self.release.mkdir()

    def run_command(self, *command):
        return subprocess.run(
            [str(part) for part in command],
            env=self.environment,
            capture_output=True,
            text=True,
        )

    def pack(self, data, source=DEPLOY):
        (self.release / "release.json").write_text(json.dumps(data))
        shutil.rmtree(self.release / "deploy", ignore_errors=True)
        return self.run_command(sys.executable, "-I", DEPLOY / "release.py", "pack-deploy", "--from", source,
                        "--commit", data["commit"], self.release)

    def deploy(self, data, env="alpha", pack=True):
        if pack:
            packed = self.pack(data)
            self.assertEqual(packed.returncode, 0, packed.stderr)
        (self.release / "release.json").write_text(json.dumps(data))
        return self.run_command(DEPLOY / "bin" / "deploy", env, self.release)

    def calls(self):
        if not self.log.exists():
            return []
        return [line.split("\t") for line in self.log.read_text().splitlines()]

    def test_remote_commands_reach_the_server_as_the_same_words(self):
        result = self.deploy(manifest())
        self.assertEqual(result.returncode, 0, result.stderr)
        incoming = f"/srv/atonota/alpha/incoming/backend-{COMMIT[:12]}-b7"
        commands = [call for call in self.calls() if call[0] == "ssh"]
        self.assertEqual(len(commands), 2, commands)
        for call in commands:
            self.assertEqual(call[-3:-1], ["--", f"deploy-alpha@{B3D}"])
            # ssh joins its arguments and the server shell splits them again. The last argument
            # must already be quoted, so the server sees exactly these words.
        self.assertEqual(shlex.split(commands[0][-1]), ["install", "-d", "-m", "0750", incoming])
        self.assertEqual(shlex.split(commands[1][-1]), [f"{incoming}/apply", "alpha", incoming])
        copies = [call for call in self.calls() if call[0] == "scp"]
        self.assertEqual(copies[0][-1], f"deploy-alpha@{B3D}:{incoming}/")

    def test_each_environment_uses_its_own_server_user(self):
        data = manifest()
        result = self.deploy(data, "beta")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(all(f"deploy-beta@{B3D}" in " ".join(call) for call in self.calls()))

    def test_a_bad_build_field_stops_before_any_connection(self):
        build = "1;touch${IFS}/tmp/pwned"
        data = manifest(build=build, release_id=release.release_id("backend", COMMIT, build))
        result = self.deploy(data, "beta")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])

    def sent_files(self):
        return [Path(name) for call in self.calls() if call[0] == "scp" for name in call[1:-1]
                if not name.startswith("-") and name not in ("BatchMode=yes", "StrictHostKeyChecking=yes")]

    def test_files_sent_to_the_server_come_from_the_release(self):
        # rc and prod got the compose files of the newest main, not of the release (review 2, Ö8).
        source = self.folder / "deploy-at-release-commit"
        shutil.copytree(DEPLOY, source, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        shutil.copy(DEPLOY.parent / "brand.env", source.parent / "brand.env")
        (source / "compose" / "stack.yaml").write_text("# stack.yaml of the release commit\n")
        packed = self.pack(manifest(), source)
        self.assertEqual(packed.returncode, 0, packed.stderr)
        result = self.deploy(manifest(), "beta", pack=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        sent = self.sent_files()
        self.assertIn(self.release / "deploy" / "compose" / "stack.yaml", sent)
        self.assertIn(self.release / "deploy" / "remote" / "apply", sent)
        self.assertIn(self.release / "deploy" / "environments" / "beta.env", sent)
        # The server checks its secret files against the lists of the release (blocker E-4).
        self.assertIn(self.release / "deploy" / "settings" / "keycloak.production.env.example", sent)
        self.assertIn(self.release / "deploy" / "remote" / "settings.py", sent)
        for name in sent:
            self.assertTrue(str(name).startswith(str(self.release)), name)
        stack = (self.release / "deploy" / "compose" / "stack.yaml").read_text()
        self.assertEqual(stack, "# stack.yaml of the release commit\n")

    def test_release_without_its_deploy_files_stops_before_any_connection(self):
        result = self.deploy(manifest(), pack=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("deploy files", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_changed_deploy_file_stops_before_any_connection(self):
        self.assertEqual(self.pack(manifest()).returncode, 0)
        with open(self.release / "deploy" / "compose" / "stack.yaml", "a") as handle:
            handle.write("# changed after the build\n")
        result = self.deploy(manifest(), pack=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("stack.yaml", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_backend_deploy_files_must_come_from_the_release_commit(self):
        other = "f" * 40
        self.assertEqual(self.pack(manifest(commit=other, release_id=release.release_id("backend", other, 7))).returncode, 0)
        result = self.deploy(manifest(), pack=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("commit", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_build_web_needs_the_vite_manifest(self):
        # The /panel page of Frappe loads the files this manifest names (E-3).
        checkout = self.folder / "web"
        (checkout / "dist" / "assets").mkdir(parents=True)
        (checkout / "dist" / "index.html").write_text("<!doctype html>")
        self.environment["BUILD_NUMBER"] = "3"
        result = self.run_command(DEPLOY / "bin" / "build-web", checkout, self.folder / "out")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dist/.vite/manifest.json is missing", result.stderr)
        self.assertFalse((self.folder / "out").exists())

    def test_resume_runs_the_apply_script_of_the_pending_release(self):
        result = self.run_command(DEPLOY / "bin" / "resume", "beta", self.folder / "out")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [shlex.split(call[-1]) for call in self.calls() if call[0] == "ssh"]
        self.assertEqual(commands[0], ["/srv/atonota/beta/backend-pending/bin/apply", "beta", "--resume"])
        copies = [call for call in self.calls() if call[0] == "scp"]
        self.assertEqual(copies[-1][-2], f"deploy-beta@{B3D}:/srv/atonota/beta/backend-current/release.json")


def jenkinsfile(name):
    text = (JENKINS / name).read_text()
    # Drop line comments, so the rules below test code only.
    return re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)


class Jenkinsfiles(unittest.TestCase):
    AUTOMATIC = ("backend.Jenkinsfile", "web.Jenkinsfile")
    ALL = AUTOMATIC + ("promote.Jenkinsfile",)

    def test_every_ssh_key_belongs_to_one_environment(self):
        # One shared key once opened every server (review 1, finding 6).
        for name in self.ALL:
            text = jenkinsfile(name)
            self.assertNotIn("'atonota-deploy-ssh'", text, name)
            for credential in re.findall(r"sshagent\(credentials: \[([^\]]*)\]", text):
                self.assertRegex(credential, r'^"atonota-deploy-ssh-\$\{[a-zA-Z.]+\}"$', name)

    def test_automatic_jobs_never_reach_rc_or_prod(self):
        # The jobs that main starts live in a Jenkins folder without the rc and prod keys.
        for name in self.AUTOMATIC:
            text = jenkinsfile(name)
            self.assertNotRegex(text, r"promote\('(rc|prod)'", name)
            self.assertNotIn("atonota-deploy-ssh-rc", text, name)
            self.assertNotIn("atonota-deploy-ssh-prod", text, name)

    def test_later_stages_reuse_the_first_checkout(self):
        # A stage after an approval must not check out a newer main (review 1, finding 7).
        for name in self.ALL:
            text = jenkinsfile(name)
            self.assertIn("skipDefaultCheckout()", text, name)
            self.assertEqual(text.count("checkout scm"), 1, name)
            self.assertIn("stash name: 'deploy'", text, name)
            self.assertIn("unstash 'deploy'", text, name)

    def test_automatic_rollback_names_the_failed_release(self):
        # Only the release that failed may be undone (review 1, finding E1).
        for name in self.ALL:
            text = jenkinsfile(name)
            for line in re.findall(r".*bin/rollback.*", text):
                if "ACTION" in line:
                    continue
                self.assertIn("--failed", line, f"{name}: {line.strip()}")

    def test_backend_gates_prepare_osv_first(self):
        # Review 2, finding 2: security-audit scans the Press lock offline. A new agent has no
        # scanner and a database older than seven days fails the gate. Scheduled jobs are not
        # allowed, so the line itself refreshes the database before the gates.
        text = jenkinsfile("backend.Jenkinsfile")
        stages = re.findall(r"stage\('([^']+)'\)", text)
        self.assertLess(stages.index("Checkout"), stages.index("Security tools"))
        self.assertEqual(stages.index("Security tools") + 1, stages.index("Gate: deploy tests"))
        block = text.split("stage('Security tools')", 1)[1].split("stage('Gate: ", 1)[0]
        self.assertIn("sh 'dev/security/osv-setup --if-stale'", block)
        self.assertLess(text.index("osv-setup --if-stale"), text.index("dev/bin/security-audit"))
        # The setup comment (comments are stripped above) names what the agent needs.
        header = (JENKINS / "backend.Jenkinsfile").read_text().split("pipeline {", 1)[0]
        self.assertIn("curl", header)
        self.assertIn("osv-vulnerabilities.storage.googleapis.com", header)

    def test_backend_checkout_sets_the_audit_base_branch(self):
        # security-audit reads commit messages after the merge base of HEAD and refs/heads/backend.
        # Jenkins checks out a bare commit, so the Checkout stage creates that branch (AJA-2826).
        text = jenkinsfile("backend.Jenkinsfile")
        checkout = text.split("stage('Checkout')", 1)[1].split("stage('", 1)[0]
        self.assertIn("git update-ref refs/heads/backend", checkout)
        self.assertLess(text.index("git update-ref refs/heads/backend"), text.index("dev/bin/security-audit"))
        self.assertLess(checkout.index("checkout scm"), checkout.index("git update-ref refs/heads/backend"))
        # The base is the last successful build, then the previous build, then the parent commit.
        order = [checkout.find(name) for name in ("GIT_PREVIOUS_SUCCESSFUL_COMMIT", "GIT_PREVIOUS_COMMIT ", "HEAD^")]
        self.assertNotIn(-1, order)
        self.assertEqual(order, sorted(order))
        # --verify prints nothing for a missing parent, so update-ref fails in a shallow clone.
        self.assertIn("git rev-parse --verify HEAD^", checkout)
        # The gate stages keep the documented commands (test_jenkins_gates.py).
        for gate in text.split("stage('Gate: ")[1:]:
            self.assertNotIn("update-ref", gate.split("stage('", 1)[0])

    def test_approval_does_not_hold_an_agent(self):
        # An input step inside steps keeps the agent busy until someone answers (finding K4).
        for name in self.ALL:
            self.assertNotRegex(jenkinsfile(name), r"\binput\(", name)

    def test_promotion_compares_with_the_jenkins_archive_and_checks_again_after_approval(self):
        text = jenkinsfile("promote.Jenkinsfile")
        self.assertIn("copyArtifacts(", text)
        self.assertIn("same-release", text)
        self.assertIn("promote-check", text)
        # The same source check runs before the approval and again after it (finding K5).
        approval = text.index("stage('Approve promotion')")
        self.assertIn("checkSource(", text[:approval])
        self.assertIn("checkSource(", text[approval:])
        for name in self.AUTOMATIC:
            self.assertIn("copyArtifactPermission(", jenkinsfile(name), name)

    def test_build_jobs_archive_the_deploy_files_with_the_release(self):
        # The promotion job deploys the archive, so the archive holds the compose files (Ö8).
        for name in self.AUTOMATIC:
            text = jenkinsfile(name)
            self.assertIn("release.py pack-deploy", text, name)
            self.assertIn("archiveArtifacts artifacts: 'release/**'", text, name)
            self.assertLess(text.index("pack-deploy"), text.index("archiveArtifacts"), name)
        backend = jenkinsfile("backend.Jenkinsfile")
        self.assertIn("--commit \"$DEPLOY_COMMIT\"", backend)

    def test_promotion_deploys_the_archive_and_offers_resume(self):
        text = jenkinsfile("promote.Jenkinsfile")
        self.assertIn("bin/deploy ${params.ENVIRONMENT} archive/release", text)
        self.assertNotRegex(text, r"bin/deploy \$\{params.ENVIRONMENT\} (?!archive/release)")
        self.assertIn("'resume'", text)
        self.assertIn("bin/resume", text)


class PanelBundle(unittest.TestCase):
    """The /panel page reads the web bundle's Vite manifest; the edge serves its assets (E-3)."""

    MANIFEST = "/srv/panel/current/.vite/manifest.json"

    def test_web_build_uses_the_panel_base_and_writes_a_manifest(self):
        text = jenkinsfile("web.Jenkinsfile")
        self.assertIn("sh 'npm run build -- --base=/panel/ --manifest'", text)

    def test_tenant_containers_know_the_manifest_path(self):
        stack = (DEPLOY / "compose" / "stack.yaml").read_text()
        anchor = stack[stack.index("x-tenant: &tenant"):stack.index("services:")]
        self.assertIn("- /srv/atonota/web/${ATONOTA_ENV:?}:/srv/panel:ro", anchor)
        self.assertIn(f"ATONOTA_PANEL_MANIFEST: {self.MANIFEST}", anchor)

    def test_edge_serves_panel_assets_from_the_current_bundle(self):
        edge = (DEPLOY / "compose" / "edge.yaml").read_text()
        self.assertIn("- /srv/atonota/web:/srv/web:ro", edge)
        template = (DEPLOY / "compose" / "site.caddy.template").read_text()
        block = template[template.index("__TENANT_SITES__ {"):]
        lines = [line.strip() for line in block.splitlines()]
        start = lines.index("handle_path /panel/assets/* {")
        self.assertEqual(lines[start + 1], "root * /srv/web/__ENV__/current/assets")
        self.assertIn("file_server", lines[start:start + 5])
        self.assertLess(start, lines.index("reverse_proxy __ENV__-tenant:8080"))


class EdgeHeaders(unittest.TestCase):
    def test_every_host_refuses_framing_by_other_sites(self):
        # Static panel files and Keycloak got only three headers from the edge (finding K3).
        caddyfile = (DEPLOY / "compose" / "Caddyfile").read_text()
        block = caddyfile[caddyfile.index("(security_headers)"):caddyfile.index("import /etc/caddy/sites")]
        # Each "?" header is its own handler. In one header block both shared one condition, so a
        # service that sent only one of them got neither from the edge (review 2, finding K9).
        lines = [line.strip() for line in block.splitlines()]
        self.assertIn("header ?X-Frame-Options SAMEORIGIN", lines)
        self.assertIn("header ?Content-Security-Policy \"frame-ancestors 'self'\"", lines)
        template = (DEPLOY / "compose" / "site.caddy.template").read_text()
        hosts = [line for line in template.splitlines() if line.endswith("{") and line.startswith("__")]
        self.assertEqual(template.count("import security_headers"), len(hosts))


if __name__ == "__main__":
    unittest.main()
