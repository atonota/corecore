"""AJA-4522: the Keycloakify theme archive is built in CI and inside the image build (decision 0021, P2).

Static checks on the Dockerfile and .dockerignore. The live check (`bin/check-theme-image.sh`) builds
the image and proves that the final image carries no build tool. CI runs both.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import DIRECTORY

DOCKERFILE = (DIRECTORY / "Dockerfile").read_text(encoding="utf-8")
DOCKERIGNORE = (DIRECTORY / ".dockerignore").read_text(encoding="utf-8")
CHECK_SCRIPT = DIRECTORY / "bin" / "check-theme-image.sh"
DIGEST = r"@sha256:[0-9a-f]{64}"
JAR = "keycloak-theme-atonota.jar"


def _stage(name: str) -> str:
    match = re.search(rf"FROM [^\n]+ AS {name}\n(.*?)(?=\nFROM |\Z)", DOCKERFILE, re.S)
    if match is None:
        raise AssertionError(f"stage {name} is missing")
    return match.group(1)


class ThemeImageFileTest(unittest.TestCase):
    def test_build_images_are_pinned_by_digest(self):
        # Exact tool versions: a moved tag with a valid digest must still fail this test.
        self.assertRegex(DOCKERFILE, rf"(?m)^ARG NODE_IMAGE=node:22\.23\.4-\S+{DIGEST}$")
        self.assertRegex(DOCKERFILE, rf"(?m)^ARG MAVEN_IMAGE=maven:3\.9\.16-eclipse-temurin-21{DIGEST}$")

    def test_decision_paths_in_the_dockerfile_exist_or_name_their_repository(self):
        # Decision 0021 lives in the frappesetup repository; a bare path would point at this repo.
        repo_root = DIRECTORY.parent.parent
        for match in re.finditer(r"(\S*)(docs/decisions/\S+?\.md)", DOCKERFILE):
            prefix, path = match.groups()
            if prefix.startswith("frappesetup"):
                continue
            self.assertTrue((repo_root / path).is_file(), f"{path} is not in this repository")

    def test_readme_names_no_bulk_image_cleanup(self):
        # Colima is shared: "image prune" deletes every dangling image of the context, also those
        # of other projects. The README must show how to remove one image by its ID instead.
        readme = (DIRECTORY / "README.md").read_text(encoding="utf-8")
        self.assertNotRegex(readme, r"\b(image|system|builder) prune\b")

    def test_readme_removes_an_image_only_by_a_tag_of_one_run(self):
        # A tag without a run name is shared: removing it takes the image of a parallel check. The
        # README must name the tag per run and remove the image by that same tag, never by force.
        readme = (DIRECTORY / "README.md").read_text(encoding="utf-8")
        removals = re.findall(r"docker[^`\n]*? rmi [^`\n]*", readme)
        self.assertTrue(removals, "the README shows no image removal")
        for command in removals:
            self.assertRegex(command, r" rmi atonota-keycloak-theme-check:<ad>$", command)
        self.assertIn("bin/check-theme-image.sh atonota-keycloak-theme-check:<ad>", readme)

    def test_theme_build_stage_has_node_maven_and_jdk_21(self):
        header = re.search(r"FROM [^\n]+ AS theme-build", DOCKERFILE)
        self.assertIsNotNone(header)
        self.assertIn("${MAVEN_IMAGE}", header.group(0))
        body = _stage("theme-build")
        self.assertRegex(body, r"COPY --from=node-runtime \S+ ")

    def test_node_runtime_stage_uses_the_pinned_node_image(self):
        self.assertRegex(DOCKERFILE, r"FROM \$\{NODE_IMAGE\} AS node-runtime")

    def test_theme_build_installs_builds_and_tests_the_archive(self):
        body = _stage("theme-build")
        lines = [line.strip() for line in body.replace("\\\n", " ").splitlines()]
        runs = " && ".join(line for line in lines if line.startswith("RUN"))
        self.assertIn("npm ci", runs)
        self.assertIn("npm run build-keycloak-theme", runs)
        self.assertIn("npm test", runs)
        self.assertLess(runs.index("npm ci"), runs.index("npm run build-keycloak-theme"))
        self.assertLess(runs.index("npm run build-keycloak-theme"), runs.index("npm test"))

    def test_no_build_step_runs_the_dependency_audit(self):
        # A RUN step is a cached layer: with unchanged theme files Docker would skip the audit and a
        # newly published advisory would go unseen. The check script runs the audit in a container.
        steps = [line for line in DOCKERFILE.replace("\\\n", " ").splitlines() if not line.lstrip().startswith("#")]
        for step in steps:
            self.assertNotRegex(step, r"npm (run )?audit\b")

    def test_archive_enters_the_image_at_build_time(self):
        self.assertRegex(
            _stage("prod"),
            rf"COPY --from=theme-build --chown=1000:0 \S+/{re.escape(JAR)} /opt/keycloak/providers/{re.escape(JAR)}",
        )

    def test_final_stages_carry_no_build_tool_and_no_build_step(self):
        for stage in ("prod", "dev"):
            body = _stage(stage)
            with self.subTest(stage=stage):
                self.assertNotRegex(body, r"\b(mvn|npm|npx|node|javac|apt-get|apk|microdnf)\b")
                self.assertNotRegex(body, r"kc\.sh\s+build")
                self.assertNotIn("${MAVEN_IMAGE}", body)
                self.assertNotIn("${NODE_IMAGE}", body)
        self.assertRegex(DOCKERFILE, r"FROM quay\.io/keycloak/keycloak:\$\{KEYCLOAK_VERSION\} AS keycloak-base")
        self.assertRegex(DOCKERFILE, r"FROM keycloak-base AS prod")

    def test_theme_source_enters_the_build_context_without_local_artifacts(self):
        lines = {line.strip() for line in DOCKERIGNORE.splitlines()}
        self.assertIn("!keycloakify/", lines)
        self.assertIn("!keycloakify/**", lines)
        for local in ("keycloakify/node_modules", "keycloakify/dist", "keycloakify/dist_keycloak"):
            self.assertIn(local, lines)

    def test_local_secret_files_stay_out_of_the_theme_layer(self):
        # The theme stage copies the whole folder, so a local token would stay in the build cache.
        lines = [line.strip() for line in DOCKERIGNORE.splitlines()]
        order = {line: index for index, line in enumerate(lines)}
        include = order["!keycloakify/**"]
        for secret in ("keycloakify/**/.npmrc", "keycloakify/**/.env*", "keycloakify/**/.keycloakify"):
            self.assertIn(secret, order)
            self.assertGreater(order[secret], include)

    def test_check_script_proves_the_final_image_has_no_build_tool(self):
        text = CHECK_SCRIPT.read_text(encoding="utf-8")
        for tool in ("mvn", "javac", "node", "npm"):
            self.assertIn(tool, text)
        self.assertIn("--target prod", text)
        self.assertIn(JAR, text)


FAKE_DOCKER = """#!/bin/sh
[ -n "$FAKE_DOCKER_LOG" ] && echo "$*" >> "$FAKE_DOCKER_LOG"
[ "$1" = "--context" ] && shift 2
case "$1" in
  build)
    while [ $# -gt 0 ]; do
      [ "$1" = "--target" ] && target="$2"
      [ "$1" = "--iidfile" ] && iidfile="$2"
      shift
    done
    printf 'sha256:fakeimageid-%s' "$target" > "$iidfile" ;;
  create) echo fake-container ;;
  cp) : > "$3" ;;
  rmi) exit "${FAKE_RMI_CODE:-0}" ;;
  run)
    case "$*" in
      *"run audit"*)
        [ -n "$FAKE_AUDIT_SIGNAL" ] && kill -s "$FAKE_AUDIT_SIGNAL" "$PPID"
        exit "${FAKE_AUDIT_CODE:-0}" ;;
      *"--entrypoint sh"*) exit "${FAKE_TOOL_CODE:-1}" ;;
    esac
    exit 0 ;;
esac
exit 0
"""
FAKE_UNZIP = """#!/bin/sh
[ -n "$FAKE_UNZIP_LIST" ] && echo "$FAKE_UNZIP_LIST"
[ -n "$FAKE_UNZIP_EXTRA" ] && seq 1 "$FAKE_UNZIP_EXTRA" | sed 's|^|assets/file-|'
exit "${FAKE_UNZIP_CODE:-0}"
"""


CONTEXT_VARS = ("CI", "DOCKER_CONTEXT", "FS_COLIMA_PROFILE")


def _without_context(call: str) -> str:
    parts = call.split(" ")
    return " ".join(parts[2:]) if parts[:1] == ["--context"] else call


def _docker_calls(*args, **env):
    """Runs the check and returns the outcome and every docker call as logged."""
    with tempfile.TemporaryDirectory() as log_dir:
        log = Path(log_dir) / "docker.log"
        outcome = _run_check(
            *args, FAKE_DOCKER_LOG=str(log), FAKE_UNZIP_LIST="META-INF/keycloak-themes.json", **env
        )
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return outcome, calls


def _run_check(*args, **env):
    """Runs the check script with fake docker and unzip commands first on PATH."""
    with tempfile.TemporaryDirectory() as bin_dir:
        for name, body in (("docker", FAKE_DOCKER), ("unzip", FAKE_UNZIP)):
            path = Path(bin_dir) / name
            path.write_text(body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        # The context choice reads these; the host or CI values must not leak into a test.
        base = {k: v for k, v in os.environ.items() if k not in CONTEXT_VARS}
        merged = {**base, "PATH": f"{bin_dir}:{os.environ['PATH']}", **env}
        return subprocess.run(
            [str(CHECK_SCRIPT), *args], env=merged, capture_output=True, text=True, timeout=60, check=False
        )


class CheckScriptBehaviourTest(unittest.TestCase):
    def test_passes_when_archive_is_clean_and_no_tool_is_found(self):
        outcome = _run_check(FAKE_UNZIP_LIST="META-INF/keycloak-themes.json")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)

    def test_fails_when_archive_cannot_be_read(self):
        outcome = _run_check(FAKE_UNZIP_CODE="9")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertNotIn("ok:", outcome.stdout)

    def test_fails_when_archive_holds_a_class_file(self):
        outcome = _run_check(FAKE_UNZIP_LIST="a/B.class")
        self.assertNotEqual(outcome.returncode, 0)

    def test_fails_when_class_file_is_first_in_a_long_listing(self):
        # grep -q closes the pipe at the first match; a long listing must not hide the match.
        for extra in ("2000", "12000", "100000"):
            with self.subTest(extra=extra):
                outcome = _run_check(FAKE_UNZIP_LIST="a/B.class", FAKE_UNZIP_EXTRA=extra)
                self.assertEqual(outcome.returncode, 1, outcome.stderr)
                self.assertNotIn("ok:", outcome.stdout)

    def test_checks_the_image_it_built_not_a_shared_tag(self):
        # Two parallel runs share the default tag; the second build could move it under the first run.
        with tempfile.TemporaryDirectory() as log_dir:
            log = Path(log_dir) / "docker.log"
            outcome = _run_check(FAKE_DOCKER_LOG=str(log), FAKE_UNZIP_LIST="META-INF/keycloak-themes.json")
            self.assertEqual(outcome.returncode, 0, outcome.stderr)
            calls = [_without_context(c) for c in log.read_text(encoding="utf-8").splitlines()]
        build = [c for c in calls if c.startswith("build ")]
        self.assertEqual(len(build), 2)
        for call in build:
            self.assertIn("--iidfile", call)
        later = [c for c in calls if c.split(" ")[0] in ("create", "run")]
        self.assertTrue(later)
        for call in later:
            self.assertIn("sha256:fakeimageid-", call)
            self.assertNotIn("atonota-keycloak-theme-check", call)
        # Only the audit uses the build stage image. Every check of the final image uses "prod".
        for call in later:
            expected = "theme-build" if "run audit" in call else "prod"
            self.assertIn(f"sha256:fakeimageid-{expected}", call)

    def test_audit_runs_in_a_container_on_every_check(self):
        # "docker run" has no layer cache, so the advisory database is asked on every check.
        outcome, calls = _docker_calls()
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        calls = [_without_context(c) for c in calls]
        audits = [c for c in calls if "run audit" in c]
        self.assertEqual(len(audits), 1, calls)
        self.assertTrue(audits[0].startswith("run --rm --entrypoint npm sha256:fakeimageid-theme-build "), audits[0])
        self.assertTrue(any(c.startswith("build ") and "--target theme-build" in c for c in calls))

    def test_fails_when_the_audit_fails(self):
        # A found advisory and an unreachable registry both end non-zero; neither may print "ok".
        for code in ("1", "7"):
            with self.subTest(code=code):
                outcome = _run_check(FAKE_AUDIT_CODE=code, FAKE_UNZIP_LIST="META-INF/keycloak-themes.json")
                self.assertNotEqual(outcome.returncode, 0)
                self.assertNotIn("ok:", outcome.stdout)

    def test_fails_when_container_cannot_be_started(self):
        outcome = _run_check(FAKE_TOOL_CODE="125", FAKE_UNZIP_LIST="x")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertNotIn("ok:", outcome.stdout)

    def test_fails_when_a_build_tool_is_found(self):
        outcome = _run_check(FAKE_TOOL_CODE="0", FAKE_UNZIP_LIST="x")
        self.assertNotEqual(outcome.returncode, 0)


def _build_tag(calls, target: str) -> str:
    """Returns the tag that the image of this build target got in this run, or an empty string."""
    for call in calls:
        parts = _without_context(call).split(" ")
        if parts[0] == "build" and target in parts and "-t" in parts:
            return parts[parts.index("-t") + 1]
    return ""


def _theme_build_tag(calls) -> str:
    return _build_tag(calls, "theme-build")


class CheckScriptCleanupTest(unittest.TestCase):
    """The theme-build image holds Node, Maven and a JDK; a check must not leave it on the local disk."""

    def test_theme_build_image_gets_a_tag_of_its_own_run(self):
        # The tag is the handle for the cleanup. Two runs must never share it.
        tags = []
        for _ in range(2):
            outcome, calls = _docker_calls()
            self.assertEqual(outcome.returncode, 0, outcome.stderr)
            tags.append(_theme_build_tag(calls))
        self.assertTrue(tags[0], "the theme-build build carries no -t tag")
        self.assertNotEqual(tags[0], tags[1])
        for tag in tags:
            self.assertNotEqual(tag.split(":")[0], "atonota-keycloak-theme-check")

    def test_exit_removes_only_the_tag_of_this_run_and_never_by_force(self):
        # Removing the tag deletes the image only when no other run still holds a tag on it. A forced
        # removal, or a removal by image ID, would take the image away from a parallel check.
        outcome, calls = _docker_calls()
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        calls = [_without_context(c) for c in calls]
        tag = _theme_build_tag(calls)
        self.assertTrue(tag)
        prod = _build_tag(calls, "prod")
        removals = [c for c in calls if c.split(" ")[0] in ("rmi", "image")]
        self.assertEqual(sorted(removals), sorted([f"rmi {prod}", f"rmi {tag}"]))
        self.assertEqual(calls[-2:], removals)

    def test_prod_image_gets_a_tag_of_its_own_run_when_no_tag_is_given(self):
        # A fixed default tag is shared by every run: whoever removes it takes the image of a
        # parallel check. Without an argument the tag belongs to one run and the run removes it.
        tags = []
        for _ in range(2):
            outcome, calls = _docker_calls()
            self.assertEqual(outcome.returncode, 0, outcome.stderr)
            tag = _build_tag(calls, "prod")
            self.assertRegex(tag, r"^atonota-keycloak-theme-check:.+")
            self.assertIn(f"rmi {tag}", [_without_context(c) for c in calls])
            tags.append(tag)
        self.assertNotEqual(tags[0], tags[1])

    def test_a_given_tag_stays_and_the_check_does_not_remove_it(self):
        # The caller named the image, so the caller owns it: the check must leave it on the disk.
        given = "atonota-keycloak-theme-check:aja-0000"
        outcome, calls = _docker_calls(given)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        calls = [_without_context(c) for c in calls]
        self.assertEqual(_build_tag(calls, "prod"), given)
        removals = [c for c in calls if c.split(" ")[0] in ("rmi", "image")]
        self.assertEqual(removals, [f"rmi {_theme_build_tag(calls)}"])

    def test_prod_tag_of_the_run_is_removed_when_a_step_fails(self):
        for env in ({"FAKE_UNZIP_CODE": "9"}, {"FAKE_TOOL_CODE": "0"}, {"FAKE_TOOL_CODE": "125"}):
            with self.subTest(env=env):
                outcome, calls = _docker_calls(**env)
                self.assertNotEqual(outcome.returncode, 0)
                tag = _build_tag(calls, "prod")
                self.assertRegex(tag, r"^atonota-keycloak-theme-check:.+")
                self.assertIn(f"rmi {tag}", [_without_context(c) for c in calls])

    def test_cleanup_runs_when_a_step_fails(self):
        failures = (
            {"FAKE_AUDIT_CODE": "1"},
            {"FAKE_UNZIP_CODE": "9"},
            {"FAKE_TOOL_CODE": "0"},
            {"FAKE_TOOL_CODE": "125"},
        )
        for env in failures:
            with self.subTest(env=env):
                outcome, calls = _docker_calls(**env)
                self.assertNotEqual(outcome.returncode, 0)
                tag = _theme_build_tag(calls)
                self.assertTrue(tag)
                self.assertIn(f"rmi {tag}", [_without_context(c) for c in calls])

    def test_a_failed_cleanup_does_not_change_the_outcome(self):
        # Another run may still use the image; then the removal fails and the check result stands.
        outcome, _ = _docker_calls(FAKE_RMI_CODE="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertIn("ok:", outcome.stdout)
        outcome, _ = _docker_calls(FAKE_RMI_CODE="1", FAKE_AUDIT_CODE="7")
        self.assertEqual(outcome.returncode, 7)
        self.assertNotIn("ok:", outcome.stdout)

    def test_cleanup_runs_when_the_check_is_interrupted(self):
        # Ctrl-C or a job timeout must not leave a tagged image behind.
        outcome, calls = _docker_calls(FAKE_AUDIT_SIGNAL="TERM")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertNotIn("ok:", outcome.stdout)
        tag = _theme_build_tag(calls)
        self.assertTrue(tag)
        self.assertIn(f"rmi {tag}", [_without_context(c) for c in calls])


class CheckScriptContextTest(unittest.TestCase):
    """AGENTS.md container rule: local docker calls name the Colima context, never the active one."""

    def _assert_every_call_uses(self, context: str, **env):
        outcome, calls = _docker_calls(**env)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call.startswith(f"--context {context} "), call)

    def test_local_default_is_the_colima_factory_context(self):
        self._assert_every_call_uses("colima-factory")

    def test_default_profile_selects_the_colima_context(self):
        self._assert_every_call_uses("colima", FS_COLIMA_PROFILE="default")

    def test_unknown_profile_stops_before_any_docker_call(self):
        outcome, calls = _docker_calls(FS_COLIMA_PROFILE="other")
        self.assertEqual(outcome.returncode, 2)
        self.assertEqual(calls, [])

    def test_explicit_docker_context_wins(self):
        self._assert_every_call_uses("my-ctx", DOCKER_CONTEXT="my-ctx", FS_COLIMA_PROFILE="default")

    def test_ci_keeps_its_own_docker_engine(self):
        self._assert_every_call_uses("default", CI="true")


if __name__ == "__main__":
    unittest.main()
