# SPDX-License-Identifier: MIT
"""Checks for the unit conversion table (CC-P263).

contracts/units.json is the only table of unit conversion factors. The app reads its copy in
apps/platform_core/platform_core/config/units.json. Standard library only.

Run: python3 -I -m unittest discover -s contracts/tests -v
"""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[1]
UNITS = CONTRACTS / "units.json"
APP_COPY = CONTRACTS.parent / "apps" / "platform_core" / "platform_core" / "config" / "units.json"
LOCALES = CONTRACTS / "locales.json"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class UnitsContractTest(unittest.TestCase):
    def setUp(self):
        self.table = load(UNITS)

    def test_app_copy_is_equal(self):
        copy = load(APP_COPY)
        table = dict(self.table)
        table.pop("$comment")
        copy.pop("$comment")
        self.assertEqual(copy, table)

    def test_factors_are_exact_decimal_text(self):
        for dimension, spec in self.table["dimensions"].items():
            self.assertEqual(spec["units"][spec["base_unit"]], "1", dimension)
            for unit, factor in spec["units"].items():
                self.assertIsInstance(factor, str, unit)
                self.assertGreater(Decimal(factor), 0, unit)

    def test_mile_is_1609_344_metres(self):
        self.assertEqual(self.table["dimensions"]["length"]["base_unit"], "metre")
        self.assertEqual(Decimal(self.table["dimensions"]["length"]["units"]["mile"]), Decimal("1609.344"))

    def test_profiles_cover_both_measurement_systems(self):
        systems = set(load(LOCALES)["measurement_systems"]["countries"].values())
        self.assertLessEqual(systems, set(self.table["profiles"]))
        units = {unit: dimension for dimension, spec in self.table["dimensions"].items() for unit in spec["units"]}
        for name, profile in self.table["profiles"].items():
            self.assertEqual(set(profile), set(self.table["dimensions"]), name)
            for dimension, unit in profile.items():
                self.assertEqual(units[unit], dimension, name)

    def test_great_britain_shows_miles_and_kilograms(self):
        profile = self.table["profiles"][self.table["country_profiles"]["GB"]["imperial"]]
        self.assertEqual((profile["length"], profile["mass"]), ("mile", "kilogram"))


if __name__ == "__main__":
    unittest.main()
