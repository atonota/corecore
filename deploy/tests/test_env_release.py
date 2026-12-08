"""Check the dispatch boundary and exercise the inline workflow without GitHub."""

import ast
import json
import re
import runpy
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/env-release.yml"
SHA = "a" * 40
OLD_SHA = "b" * 40
DATE = "2026-12-03"
APP_NAMES = ("frappe", "erpnext", "hrms", "platform_core", "hrms_tr", "tr_localization")
MANIFEST = {
    "source_environment": "alpha",
    "completed_at": "2026-12-02T22:00:00Z",
    "apps": dict.fromkeys(APP_NAMES, SHA),
    "frontend_commit": SHA,
    "identity_version": "1.2.3",
    "jenkins_build": "34",
    "signature": "e" * 64,
}


def workflow():
    return WORKFLOW.read_text(encoding="utf-8")


def inline_script(text=None):
    prefix, script = (text or workflow()).split("          python3 -I - <<'PYTHON'\n")
    if not script.endswith("          PYTHON\n"):
        raise AssertionError("Unexpected end of inline Python")
    return prefix, textwrap.dedent(script.removesuffix("          PYTHON\n"))


def credential_lines(prefix):
    """Return every workflow line that reads a credential.

    The workflow token hides behind many spellings, for example `github.token`,
    `github['token']` and `toJSON(github)`. So every expression counts unless it only
    reads one dispatch input.
    """
    expression = re.compile(r"\$\{\{(.*?)\}\}")
    return [line for line in prefix.splitlines()
            if "secrets" in line.lower() or "github_token" in line.lower()
            or any(re.fullmatch(r" inputs\.\w+ ", inner) is None
                   for inner in expression.findall(line))]


class WorkflowBoundaryTests(unittest.TestCase):
    def test_input_expressions_only_in_env_or_concurrency(self):
        prefix, script = inline_script()
        self.assertNotIn("${{", script)
        self.assertTrue(prefix.endswith("        run: |\n"))
        env = dict(re.findall(r"^          ([A-Z_]+): \$\{\{ inputs\.(\w+) \}\}$", prefix, re.M))
        self.assertEqual(env, {name.upper(): name for name in (
            "environment", "source_commit", "request_id", "kind", "manifest"
        )})
        self.assertEqual(prefix.count("${{ inputs."), len(env) + 2)

    def test_choice(self):
        self.assertIn(
            "      environment:\n        description: Target environment\n"
            "        required: true\n        type: choice\n"
            "        options: [alpha, beta, rc, prod]\n",
            workflow(),
        )

    def test_permissions_and_only_approved_secret(self):
        prefix, _ = inline_script()
        self.assertEqual(re.findall(r"^permissions:\n((?:[ \t]+[^\n]+\n)+)", prefix, re.M),
                         ["  contents: read\n"])
        self.assertEqual(len(re.findall(r"^ *permissions:", prefix, re.M)), 1)
        self.assertEqual(credential_lines(prefix),
                         ["          RELEASE_TOKEN: ${{ secrets.ENV_RELEASE_TOKEN }}"])

    def test_reject_workflow_token(self):
        kind = "          KIND: ${{ inputs.kind }}\n"
        self.assertIn(kind, workflow())
        for expression in ("${{ github.token }}", "${{github.token}}", "${{ github['token'] }}",
                           "${{ GITHUB.TOKEN }}", "${{ toJSON(github) }}"):
            with self.subTest(expression=expression):
                changed = workflow().replace(kind, f"{kind}          OTHER: {expression}\n")
                prefix, _ = inline_script(changed)
                self.assertEqual(len(credential_lines(prefix)), 2)

    def test_actions_are_pinned(self):
        for action in re.findall(r"^\s*(?:- )?uses:\s*(\S+)", workflow(), re.M):
            self.assertRegex(action, r"^[\w.-]+/[\w./-]+@[a-f0-9]{40}$")

    def test_dispatch_only_and_no_repository_code(self):
        prefix, script = inline_script()
        self.assertEqual(re.findall(r"^  (\w+):", prefix.split("\npermissions:", 1)[0], re.M),
                         ["workflow_dispatch"])
        self.assertEqual(len(re.findall(r"^\s*(- )?(uses|run):", prefix, re.M)), 1)
        self.assertIn("runs-on: ubuntu-24.04", prefix)
        modules = set()
        for node in ast.walk(ast.parse(script)):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                modules.add(node.module)
                self.assertNotEqual(node.module, "os")
            if isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "os":
                self.assertEqual(node.attr, "environ")
            if isinstance(node, ast.Call):
                self.assertNotIn(getattr(node.func, "id", ""), {
                    "exec", "eval", "compile", "open", "__import__"
                })
                self.assertNotIn(getattr(node.func, "attr", ""), {
                    "system", "popen", "spawn", "execv"
                })
        self.assertLessEqual(modules, {
            "datetime", "json", "os", "re", "urllib.error", "urllib.request", "zoneinfo"
        })

    def test_identity_requires_main_and_protected_environment(self):
        prefix, _ = inline_script()
        self.assertIn("if: github.ref == 'refs/heads/main' && inputs.environment != 'alpha'", prefix)
        self.assertIn("    environment: env-release\n", prefix)
        self.assertIn("group: env-release-target-${{ inputs.environment }}", prefix)
        self.assertIn("group: env-release-request-${{ inputs.request_id }}", prefix)


class FakeGitHub:
    def __init__(self):
        self.releases = []
        self.tags = {}
        self.fail_publish = False
        self.writes = 0
        self.ancestor = True
        self.paths = []

    @staticmethod
    def page(items, query):
        """Slice like GitHub: 30 items unless the caller asks for more, at most 100."""
        options = dict(part.split("=") for part in query.split("&") if part)
        size = min(int(options.get("per_page", 30)), 100)
        start = (int(options.get("page", 1)) - 1) * size
        return items[start:start + size]

    def __call__(self, path, payload=None, *, method=None):
        self.paths.append(path)
        if path.startswith("/compare/") and path.endswith("...main"):
            return {"status": "ahead" if self.ancestor else "diverged"}
        if path == "/releases/generate-notes":
            if payload != {
                "tag_name": f"beta/{DATE}.2",
                "target_commitish": SHA,
                "previous_tag_name": f"beta/{DATE}.1",
            }:
                raise AssertionError("Unexpected range for generated release notes")
            return {"body": (
                "* A title by @example-user in https://github.com/atonota/corecore/pull/42\n"
                "* Bad link in https://github.com/another/corecore/pull/43\n"
                "* Extra text in https://github.com/atonota/corecore/pull/44 after\n"
            )}
        if path.startswith("/git/matching-refs/tags/"):
            # GitHub ignores `page` and `per_page` here and returns every matching ref at once.
            prefix = path.removeprefix("/git/matching-refs/tags/").partition("?")[0]
            return [
                {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": sha}}
                for tag, sha in sorted(self.tags.items()) if tag.startswith(prefix)
            ]
        if path == "/git/refs":
            tag = payload["ref"].removeprefix("refs/tags/")
            if tag in self.tags:
                raise AssertionError("Duplicate tag write")
            self.tags[tag] = payload["sha"]
            return {}
        if method == "PATCH" and path.startswith("/releases/"):
            if self.fail_publish:
                raise TimeoutError()
            release = self.releases[int(path.rsplit("/", 1)[1]) - 1]
            release.update(payload)
            return release
        if path.startswith("/releases?"):
            return self.page(self.releases, path.partition("?")[2])
        if path == "/releases" and payload is not None:
            self.writes += 1
            payload["id"] = len(self.releases) + 1
            self.releases.append(payload)
            return payload
        raise AssertionError(path)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        _, script = inline_script()
        with tempfile.TemporaryDirectory() as module_dir:
            module_path = Path(module_dir) / "env_release.py"
            module_path.write_text(script, encoding="utf-8")
            self.publish = runpy.run_path(str(module_path), run_name="env_release")["publish"]
        self.api = FakeGitHub()

    def run_release(self, **changes):
        args = dict(environment="beta", source_commit=SHA, request_id="101",
                    kind="promote", manifest=json.dumps(MANIFEST), repository="atonota/corecore")
        args.update(changes)
        self.publish(self.api, **args)

    def test_reject_bad_environment(self):
        with self.assertRaises(ValueError):
            self.run_release(environment="Beta")
        self.assertEqual(self.api.writes, 0)

    def test_reject_bad_commit(self):
        with self.assertRaises(ValueError):
            self.run_release(source_commit="main")
        self.assertEqual(self.api.writes, 0)

    def test_reject_bad_request(self):
        with self.assertRaises(ValueError):
            self.run_release(request_id="1\nextra")
        self.assertEqual(self.api.writes, 0)

    def test_reject_bad_manifest(self):
        for invalid in ("not json", json.dumps(dict(MANIFEST, telegram_id=123)),
                        json.dumps(dict(MANIFEST, signature="fake")),
                        json.dumps(dict(MANIFEST, apps={})),
                        json.dumps(dict(MANIFEST, identity_version="name@example.org"))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.run_release(manifest=invalid)
        self.assertEqual(self.api.writes, 0)

    def test_reject_non_main_commit(self):
        self.api.ancestor = False
        with self.assertRaises(ValueError):
            self.run_release()
        self.assertEqual(self.api.writes, 0)

    def test_alpha_skips_release(self):
        self.run_release(environment="alpha")
        self.assertEqual(self.api.writes, 0)

    def test_repeat_is_a_noop(self):
        self.run_release()
        self.run_release()
        self.assertEqual(self.api.writes, 1)
        self.assertEqual(list(self.api.tags), [f"beta/{DATE}.1"])

    def test_repeat_with_other_content_is_rejected(self):
        self.run_release()
        other_manifest = json.dumps(dict(MANIFEST, jenkins_build="35"))
        for change in ({"environment": "rc"}, {"source_commit": OLD_SHA}, {"kind": "rollback"},
                       {"manifest": other_manifest}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "other content"):
                self.run_release(**change)
        self.assertEqual(self.api.writes, 1)
        self.assertEqual(self.api.tags, {f"beta/{DATE}.1": SHA})

    def test_tag_sequence_reads_every_tag_in_one_call(self):
        # Tags whose release records were deleted still reserve their numbers.
        self.api.tags = {f"beta/{DATE}.{number}": OLD_SHA for number in range(1, 131)}
        self.run_release()
        self.assertEqual(self.api.tags[f"beta/{DATE}.131"], SHA)
        self.assertEqual(self.api.releases[0]["tag_name"], f"beta/{DATE}.131")
        # One call lists the environment tags and one call looks for the new tag.
        self.assertEqual([path for path in self.api.paths if path.startswith("/git/matching-refs/")],
                         ["/git/matching-refs/tags/beta/",
                          f"/git/matching-refs/tags/beta/{DATE}.131"])

    def test_tag_listing_asks_only_for_this_environment(self):
        self.api.tags = {f"beta-x/{DATE}.7": OLD_SHA, f"beta/{DATE}.1": OLD_SHA}
        self.run_release()
        listed = [path for path in self.api.paths if path.startswith("/git/matching-refs/")]
        self.assertTrue(listed)
        for path in listed:
            self.assertTrue(path.startswith("/git/matching-refs/tags/beta/"), path)
        self.assertEqual(self.api.tags[f"beta/{DATE}.2"], SHA)

    def test_daily_sequence_uses_istanbul_date(self):
        self.run_release()
        self.run_release(request_id="102")
        self.assertEqual(list(self.api.tags), [f"beta/{DATE}.1", f"beta/{DATE}.2"])
        release = self.api.releases[-1]
        self.assertEqual(release["name"], f"beta/{DATE}.2")
        self.assertTrue(release["prerelease"])
        self.assertEqual(release["make_latest"], "false")
        self.assertIn("#42", release["body"])
        self.assertNotIn("#43", release["body"])
        self.assertNotIn("#44", release["body"])
        self.assertNotIn("example-user", release["body"])

    def test_rollback_points_to_old_commit_and_prod_is_latest(self):
        self.run_release(environment="prod", source_commit=OLD_SHA, kind="rollback",
                         manifest=json.dumps(dict(MANIFEST, source_environment="prod")))
        release = self.api.releases[0]
        self.assertEqual(release["target_commitish"], OLD_SHA)
        self.assertEqual(release["tag_name"], f"prod/{DATE}.1")
        self.assertFalse(release["prerelease"])
        self.assertEqual(release["make_latest"], "true")

    def test_retry_publishes_existing_draft_after_tag_creation(self):
        self.api.fail_publish = True
        with self.assertRaises(TimeoutError):
            self.run_release()
        self.assertTrue(self.api.releases[0]["draft"])
        self.assertEqual(self.api.tags, {f"beta/{DATE}.1": SHA})
        self.api.fail_publish = False
        self.run_release()
        self.assertFalse(self.api.releases[0]["draft"])
        self.assertEqual(self.api.writes, 1)
        self.assertEqual(self.api.tags, {f"beta/{DATE}.1": SHA})

    def test_retry_refuses_tag_at_other_commit(self):
        self.api.fail_publish = True
        with self.assertRaises(TimeoutError):
            self.run_release()
        self.api.tags[f"beta/{DATE}.1"] = OLD_SHA
        self.api.fail_publish = False
        with self.assertRaises(ValueError):
            self.run_release()
        self.assertTrue(self.api.releases[0]["draft"])
        self.assertEqual(self.api.writes, 1)

    def test_pending_prod_release_blocks_later_request_in_same_environment(self):
        self.api.fail_publish = True
        with self.assertRaises(TimeoutError):
            self.run_release(environment="prod")
        self.api.fail_publish = False
        with self.assertRaisesRegex(ValueError, "pending release"):
            self.run_release(environment="prod", request_id="102")
        self.assertEqual(self.api.writes, 1)
        self.run_release(environment="prod")
        self.assertEqual(self.api.releases[0]["make_latest"], "true")
