# SPDX-License-Identifier: MIT
"""ARCH-01: idpass owns sign-in, accounts and membership. Corecore owns tenants and permissions.

Decision 0047 records the ownership. The commercial part of idpass (customers, applications, usage)
is reached only through the panel's identity section. Sign-in code must not depend on it, so a site
signs in even when that section is missing or broken. `dev/module-boundaries.json` enforces this.

The examples run in a temporary folder. No production data and no network are used.
"""

import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[4]
DEV = BACKEND / "dev"
DECISIONS = BACKEND / "docs/decisions"
IDENTITY = BACKEND / "apps/platform_core/platform_core/identity"
POLICY = json.loads((DEV / "module-boundaries.json").read_text(encoding="utf-8"))
COMMERCIAL = "platform_core.identity.console"


def _load(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


CHECKER = _load("arch_01_check_boundaries", DEV / "check_boundaries.py")


class SignInIsSeparateFromCommercialUse(unittest.TestCase):
	def check_sample(self, files):
		with tempfile.TemporaryDirectory() as folder:
			root = Path(folder)
			for relative, source in files.items():
				path = root / "apps/platform_core/platform_core" / relative
				path.parent.mkdir(parents=True, exist_ok=True)
				path.write_text(source, encoding="utf-8")
			return CHECKER.check(root, POLICY)

	def test_sign_in_code_cannot_import_the_commercial_identity_section(self):
		commercial = {"identity/console.py": "def call(operation):\n\treturn operation\n"}
		for login_path, source in (
			("identity/sign_in.py", "from platform_core.identity import console\n"),
			("identity/sign_in.py", "from . import console\n"),
			("identity/oidc_endpoints.py", "import platform_core.identity.console\n"),
			("api/auth.py", "from platform_core.identity.console import call\n"),
			("identity/keycloak_session.py", "from platform_core.api import identity_console\n"),
		):
			with self.subTest(login_path=login_path, source=source):
				errors = self.check_sample({**commercial, login_path: source})
				self.assertTrue(any(" SEPARATED " in error for error in errors), errors)

		# The identity section itself may still use the sign-in session.
		allowed = {
			**commercial,
			"identity/console_address.py": "SCOPE = 'aud-identity-console'\n",
			"identity/sign_in.py": "from platform_core.identity import console_address\n",
			"api/identity_console.py": "from platform_core.identity import console\n",
		}
		self.assertEqual(self.check_sample(allowed), [])

	def test_the_real_sign_in_reads_only_the_address_of_the_identity_section(self):
		imported = set()
		tree = ast.parse((IDENTITY / "sign_in.py").read_text(encoding="utf-8"))
		for node in ast.walk(tree):
			if isinstance(node, ast.ImportFrom):
				imported.update(f"{node.module}.{alias.name}" for alias in node.names)
			elif isinstance(node, ast.Import):
				imported.update(alias.name for alias in node.names)
		self.assertNotIn(COMMERCIAL, imported)
		self.assertIn("platform_core.identity.console_address", imported)
		self.assertIn("platform_core.identity.sign_in", POLICY["separated_imports"])
		self.assertEqual(CHECKER.check(BACKEND, POLICY), [])


class OwnershipDecision(unittest.TestCase):
	def setUp(self):
		(self.note,) = DECISIONS.glob("0047-*.md")
		self.text = self.note.read_text(encoding="utf-8")

	def test_the_note_names_one_owner_for_each_subject(self):
		for linked in ("0028-", "0038-", "0046-"):
			with self.subTest(linked=linked):
				(path,) = DECISIONS.glob(f"{linked}*.md")
				self.assertIn(f"({path.name})", self.text)
				self.assertIn(f"({self.note.name})", path.read_text(encoding="utf-8"))
		for row in (
			"| Giriş | idpass |",
			"| Hesap | idpass |",
			"| Kuruluş üyeliği | idpass |",
			"| Kiracı (tenant) | Corecore |",  # noqa: RUF001 - Turkish text of the note
			"| Kayıt izinleri | Corecore |",  # noqa: RUF001 - Turkish text of the note
			"| idpass müşteri kaydı (CRM) | idpass |",  # noqa: RUF001 - Turkish text of the note
			"| idpass aylık gelir (MRR) ve kullanım | idpass |",  # noqa: RUF001 - Turkish text of the note
		):
			with self.subTest(row=row):
				self.assertIn(row, self.text)
		self.assertIn("`separated_imports`", self.text)

	def test_decision_numbers_stay_unique(self):
		# gate.py imports its neighbour modules by plain name, as `dev/bin/ai-readiness` runs it.
		sys.path.insert(0, str(DEV / "ai_readiness"))
		try:
			gate = _load("arch_01_gate", DEV / "ai_readiness/gate.py")
		finally:
			sys.path.remove(str(DEV / "ai_readiness"))
		findings = []
		gate.decision_number_checks(DECISIONS, lambda *finding: findings.append(finding))
		self.assertEqual(findings, [])


if __name__ == "__main__":
	unittest.main()
