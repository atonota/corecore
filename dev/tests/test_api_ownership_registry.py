"""Every whitelisted method in the backend apps has an owner record (G-126)."""

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND / "dev/api_ownership"))

from registry_check import check  # noqa: E402


class ApiOwnershipRegistryTest(unittest.TestCase):
    def test_registry_matches_the_apps(self):
        self.assertTrue((BACKEND / "contracts/api-ownership.json").is_file())
        self.assertEqual(check(BACKEND), [])

    def test_each_module_has_one_owner_team(self):
        registry = json.loads((BACKEND / "contracts/api-ownership.json").read_text(encoding="utf-8"))
        boundaries = json.loads((BACKEND / "dev/module-boundaries.json").read_text(encoding="utf-8"))
        teams = {}
        for record in registry["endpoints"]:
            prefix = ".".join(record["endpoint"].split(".")[:3])
            module = boundaries["path_owners"].get(prefix)
            if module:
                teams.setdefault(module, set()).add(record["owner_team"])
        mixed = {module: sorted(found) for module, found in teams.items() if len(found) > 1}
        self.assertEqual(mixed, {})
        self.assertEqual(teams["platform_core.shell"], {"platform-core-kabuk"})


if __name__ == "__main__":
    unittest.main()
