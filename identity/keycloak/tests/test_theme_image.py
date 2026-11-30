"""AJA-4522: the Keycloakify theme archive is built in CI and inside the image build (decision 0021, P2).

Static checks on the Dockerfile and .dockerignore. The live check (`bin/check-theme-image.sh`) builds
the image and proves that the final image carries no build tool. CI runs both.
"""

from __future__ import annotations

import re
import unittest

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
        self.assertRegex(DOCKERFILE, rf"(?m)^ARG NODE_IMAGE=node:22\.\d+\.\d+-\S+{DIGEST}$")
        self.assertRegex(DOCKERFILE, rf"(?m)^ARG MAVEN_IMAGE=\S*eclipse-temurin-21\S*{DIGEST}$")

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
        self.assertIn("npm run audit", runs)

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

    def test_check_script_proves_the_final_image_has_no_build_tool(self):
        text = CHECK_SCRIPT.read_text(encoding="utf-8")
        for tool in ("mvn", "javac", "node", "npm"):
            self.assertIn(tool, text)
        self.assertIn("--target prod", text)
        self.assertIn(JAR, text)


if __name__ == "__main__":
    unittest.main()
