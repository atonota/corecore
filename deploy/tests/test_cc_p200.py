# SPDX-License-Identifier: MIT
"""CC-P200: the account gateway contract status matches the deployment.

Exercises `deploy/contract_deployment.py` (the constructor-injected `ContractDeploymentCheck`
class and its CLI) against the real `docs/contracts.md` and `deploy/compose/*.yaml` files.

CC-P200-A: the contract table shows the account gateway as not deployed.
CC-P200-B: the service of an active contract is removed from compose -> the check fails.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest

DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
CONTRACTS_DOC = REPO / "docs" / "contracts.md"
COMPOSE = DEPLOY / "compose"
CADDY_TEMPLATE = COMPOSE / "site.caddy.template"

sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY))

import contract_deployment  # noqa: E402


def compose_sources() -> list[str]:
    return [path.read_text(encoding="utf-8") for path in sorted(COMPOSE.glob("*.yaml"))]


def remove_service(source: str, service: str) -> str:
    """Drop one service block (its key line and the indented lines below it) from a compose file."""
    lines = source.splitlines(keepends=True)
    kept: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith(f"  {service}:"):
            skipping = True
            continue
        if skipping and (line.startswith("    ") or not line.strip()):
            continue
        skipping = False
        kept.append(line)
    return "".join(kept)


class CcP200ContractDeploymentTests(unittest.TestCase):
    def real_check(self, compose: list[str] | None = None) -> contract_deployment.ContractDeploymentCheck:
        sources = compose_sources() if compose is None else compose
        return contract_deployment.ContractDeploymentCheck(
            lambda: CONTRACTS_DOC.read_text(encoding="utf-8"), lambda: sources
        )

    def test_a_account_gateway_row_shows_not_deployed(self) -> None:
        rows = contract_deployment.parse_contract_table(CONTRACTS_DOC.read_text(encoding="utf-8"))
        self.assertEqual(rows["account_api.openapi.json"].status, "Dağıtımda yok")
        self.assertEqual(rows["account_api.openapi.json"].owner, "hesap-api")
        # The table description defines the new status next to the active one.
        source = CONTRACTS_DOC.read_text(encoding="utf-8")
        self.assertRegex(source, r"“Dağıtımda yok” durumu")
        # The real deployment agrees: no compose file runs account-api, and the edge answers 404.
        self.assertNotIn("account-api", self.real_check().deployed_services())
        block = re.search(r"^__ID_API_HOST__ \{\n(.*?)^\}", CADDY_TEMPLATE.read_text(encoding="utf-8"), re.S | re.M)
        self.assertIsNotNone(block)
        self.assertIn("respond 404", block.group(1))
        # The whole repository passes the check, through the CLI entry point as well.
        self.assertEqual(self.real_check().problems(), [])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(contract_deployment.main([]), 0)

    def test_b_removing_an_active_contract_service_fails(self) -> None:
        rows = contract_deployment.parse_contract_table(CONTRACTS_DOC.read_text(encoding="utf-8"))
        self.assertEqual(rows["identity_sync.openapi.yaml"].status, "Etkin")
        self.assertIn("identity-sync", self.real_check().deployed_services())

        stripped = [remove_service(source, "identity-sync") for source in compose_sources()]
        check = self.real_check(stripped)
        self.assertNotIn("identity-sync", check.deployed_services())
        # Other services survive the edit, so only the removed one is reported.
        self.assertIn("keycloak", check.deployed_services())
        problems = check.problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("identity_sync.openapi.yaml", problems[0])
        self.assertIn("identity-sync", problems[0])
        with self.assertRaises(contract_deployment.ContractDeploymentError):
            check.validate()

        # The CLI fails on the same edited compose files.
        with tempfile.TemporaryDirectory() as directory:
            for path, source in zip(sorted(COMPOSE.glob("*.yaml")), stripped):
                (Path(directory) / path.name).write_text(source, encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(contract_deployment.main(["--compose-dir", directory]), 1)
            self.assertIn("identity-sync", stderr.getvalue())

    def test_not_deployed_contract_that_gains_a_service_fails(self) -> None:
        extra = "services:\n  account-api:\n    image: example.test/account-api\n"
        problems = self.real_check(compose_sources() + [extra]).problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("account_api.openapi.json", problems[0])

    def test_unknown_status_fails(self) -> None:
        doc = "| `contracts/identity_sync.openapi.yaml` | identity-sync | Taslak |\n"
        check = contract_deployment.ContractDeploymentCheck(
            lambda: doc, compose_sources, {"identity_sync.openapi.yaml": "identity-sync"}
        )
        self.assertIn("unknown status 'Taslak'", check.problems()[0])

    def test_volume_named_like_a_service_does_not_count(self) -> None:
        source = "services:\n  web:\n    image: x\nvolumes:\n  identity-sync:\n"
        self.assertEqual(contract_deployment.compose_service_names(source), {"web"})


if __name__ == "__main__":
    unittest.main()
