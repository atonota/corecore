# SPDX-License-Identifier: MIT
"""CC-P237: four project records must say what the code does today.

Each test reads the code first and then the record:
- PROJECT-RECORD.md: CI runs the security gate, so the open debt "no security gate in CI" is closed.
- docs/handoff/privacy-audit.md: the Press TR personal data hook is set, not only a commented example.
- docs/handoff/staging-e2e.md: e2e/local.ts can target a server, so the tests are not local only.
- docs/security-requirements.md: no workflow runs CodeQL, so the record must not say it runs.
"""

import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
CI = WORKFLOWS / "ci.yml"
PROJECT_RECORD = ROOT / "PROJECT-RECORD.md"
PRIVACY_AUDIT = ROOT / "docs/handoff/privacy-audit.md"
STAGING_E2E = ROOT / "docs/handoff/staging-e2e.md"
SECURITY_REQUIREMENTS = ROOT / "docs/security-requirements.md"
PRESS_HOOKS = ROOT / "apps/press_tr/press_tr/hooks.py"
E2E_LOCAL = ROOT / "e2e/local.ts"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    """Return the lines under a Markdown heading up to the next heading of the same or higher level."""
    lines = text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == heading)
    level = len(heading) - len(heading.lstrip("#"))
    body = []
    for line in lines[start + 1 :]:
        match = re.match(r"^(#+) ", line)
        if match and len(match.group(1)) <= level:
            break
        body.append(line)
    return "\n".join(body)


def job_block(workflow: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", workflow, re.M | re.S)
    if not match:
        raise AssertionError(f"ci.yml has no job named {job}")
    return match.group(1)


class SecurityGateRecordTest(unittest.TestCase):
    def test_ci_runs_the_security_gate_and_the_record_closes_the_debt(self):
        workflow = read(CI)
        security = job_block(workflow, "security")
        self.assertIn("run: dev/bin/security-audit", security)
        self.assertIn("unittest discover -s dev/security", security)
        self.assertRegex(job_block(workflow, "build-and-test"), r"(?m)^      - security$")

        record = read(PROJECT_RECORD)
        open_debt = section(record, "## Teknik borç").split("### Kapanan teknik borç")[0]
        self.assertNotIn("CI'da güvenlik kapısı yok", open_debt)
        closed = section(record, "### Kapanan teknik borç")
        entry = next((line for line in closed.splitlines() if "O-29" in line and "CC-P237" in line), "")
        self.assertIn("`.github/workflows/ci.yml`", entry)
        self.assertIn("`security`", entry)
        self.assertIn("`build-and-test`", entry)


class PrivacyAuditRecordTest(unittest.TestCase):
    def test_press_hook_is_set_and_the_record_says_so(self):
        tree = ast.parse(read(PRESS_HOOKS))
        hook = next(
            node
            for node in tree.body
            if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["user_data_fields"]
        )
        doctypes = [row["doctype"] for row in ast.literal_eval(hook.value)]
        self.assertEqual(doctypes, ["PTR Identity Link", "PTR Recovery Review"])

        record = read(PRIVACY_AUDIT)
        self.assertNotIn("yorum satırındaki örnek", record)
        self.assertNotIn("kancayı ve testi ekler", record)
        self.assertIn("`apps/press_tr/press_tr/hooks.py`", record)
        self.assertIn("`apps/press_tr/tests/test_user_data_fields.py`", record)
        for doctype in doctypes:
            self.assertIn(f"`{doctype}`", record)


class StagingE2eRecordTest(unittest.TestCase):
    def test_e2e_can_target_a_server_and_the_record_says_so(self):
        local = read(E2E_LOCAL)
        self.assertIn("process.env.E2E_TARGET_DOMAIN", local)
        self.assertIn("return `https://${", local)

        record = read(STAGING_E2E)
        self.assertNotIn("yalnız yerel yığında çalışır", record)
        self.assertNotIn("ayrı bir geliştirme işidir", record)
        self.assertIn("`E2E_TARGET_DOMAIN`", record)
        self.assertIn("`e2e/local.ts`", record)


class CodeqlRecordTest(unittest.TestCase):
    def test_record_does_not_claim_a_codeql_scan_that_no_workflow_runs(self):
        workflows = "\n".join(read(path) for path in sorted(WORKFLOWS.glob("*.y*ml")))
        codeql_runs = "github/codeql-action/" in workflows

        record = read(SECURITY_REQUIREMENTS)
        row = next(line for line in record.splitlines() if line.startswith("| CodeQL"))
        if codeql_runs:
            self.assertIn("GitHub'da çalışır", row)
        else:
            self.assertNotIn("GitHub'da çalışır", row)
            self.assertIn("çalışmıyor", row)
            self.assertIn("`.github/workflows/`", row)


if __name__ == "__main__":
    unittest.main()
