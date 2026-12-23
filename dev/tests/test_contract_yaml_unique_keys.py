# SPDX-License-Identifier: MIT
"""Reject a repeated mapping key in the YAML contracts (AJA-7172).

A YAML loader keeps only the last value of a repeated key and reports nothing.
The contract then says less than its text shows.
"""

import unittest
from importlib.util import find_spec
from pathlib import Path

if find_spec("yaml") is None:
    raise unittest.SkipTest("Install dev/requirements-contract-tests.txt for contract tests")

import yaml  # noqa: E402

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


class UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that collects every repeated mapping key instead of dropping it."""

    def __init__(self, stream):
        super().__init__(stream)
        self.duplicates: list[str] = []

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                self.duplicates.append(f"line {key_node.start_mark.line + 1}: {key!r}")
            seen.add(key)
        return super().construct_mapping(node, deep)


def duplicate_keys(text: str) -> list[str]:
    loader = UniqueKeyLoader(text)
    try:
        loader.get_single_data()
        return loader.duplicates
    finally:
        loader.dispose()


def contract_files() -> list[Path]:
    return sorted(path for pattern in ("*.yaml", "*.yml") for path in CONTRACTS.rglob(pattern))


class ContractYamlUniqueKeyTests(unittest.TestCase):
    def test_detector_reports_a_repeated_key_with_its_line(self):
        text = "post:\n  parameters: [a]\n  security: []\n  parameters: [b]\n"
        self.assertEqual(duplicate_keys(text), ["line 4: 'parameters'"])

    def test_detector_accepts_the_same_key_in_different_mappings(self):
        self.assertEqual(duplicate_keys("get:\n  parameters: [a]\npost:\n  parameters: [b]\n"), [])

    def test_contract_directory_has_yaml_files(self):
        self.assertTrue(contract_files(), "No YAML contract found; the check would pass on nothing")

    def test_contracts_have_no_repeated_key(self):
        for path in contract_files():
            with self.subTest(contract=path.name):
                self.assertEqual(duplicate_keys(path.read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
