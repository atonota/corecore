"""Check that the tenant image holds every contract the platform_core tests read at import time.

Colima cannot bind-mount the checkout, so `dev/bin/test` sees only the files that
dev/Dockerfile.tenant copies. A test module that reads a missing contract at import time
stops test discovery for the whole app (AJA-7149).
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "dev/Dockerfile.tenant"
BENCH = "/home/frappe/frappe-bench"
APP = ROOT / "apps/platform_core/platform_core"

# Test modules that read a contract from the bench root while the module is imported.
# Each value is the contract path below the bench root.
IMPORT_TIME_CONTRACTS = {
    "tests/test_tax_quote.py": "contracts/tax_result.openapi.json",
    "reseller/tests/test_reseller_contract.py": "contracts/platform_core-reseller.openapi.yaml",
    "shell/test_help_contract.py": "contracts/platform_core-help.openapi.yaml",
    "ai/tests/test_standards.py": "contracts/platform_core-ai.openapi.yaml",
}


def copied_files():
    """Return the image paths that the COPY lines of the Dockerfile create."""
    text = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    image_paths = set()
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != "COPY":
            continue
        args = [part for part in parts[1:] if not part.startswith("--")]
        *sources, target = args
        for source in sources:
            if target.endswith("/"):
                image_paths.add(target + Path(source).name)
            else:
                image_paths.add(target)
    return image_paths


class TenantImageContractsTest(unittest.TestCase):
    def test_import_time_contracts_are_in_the_image(self):
        image = copied_files()
        for module, contract in IMPORT_TIME_CONTRACTS.items():
            with self.subTest(module=module):
                self.assertIn(contract, (APP / module).read_text(encoding="utf-8").replace('" / "', "/"))
                self.assertTrue((ROOT / contract).is_file(), contract)
                self.assertIn(f"{BENCH}/{contract}", image)

    def test_pinned_identity_client_files_are_in_the_image(self):
        # net/tests/test_identity_clients.py reads these files below the bench apps folder.
        tree = ast.parse((APP / "net/safe_fetch.py").read_text(encoding="utf-8"))
        clients = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", "") == "PINNED_IDENTITY_CLIENTS"
        )
        image = copied_files()
        for _name, relative in clients:
            with self.subTest(file=relative):
                app = relative.split("/", 1)[0]
                # The image holds the file when it copies the whole app folder or this one file.
                self.assertTrue(
                    {f"{BENCH}/apps/{app}", f"{BENCH}/apps/{relative}"} & image,
                    f"{relative} is not copied into the image",
                )
                self.assertTrue((ROOT / "apps" / relative).is_file())

    def test_copied_contracts_exist_in_the_checkout(self):
        for path in copied_files():
            for prefix in (f"{BENCH}/apps/platform_core/contracts/", f"{BENCH}/contracts/"):
                if path.startswith(prefix):
                    with self.subTest(path=path):
                        self.assertTrue((ROOT / "contracts" / path[len(prefix) :]).is_file())


if __name__ == "__main__":
    unittest.main()
