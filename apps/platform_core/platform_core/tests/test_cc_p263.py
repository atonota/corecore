# SPDX-License-Identifier: MIT
"""A quantity keeps the entered value, the entered unit, the base unit and the base value (CC-P263).

The tests call the SDK's public API. Each case builds its own data. The user's measurement system
and country come from test readers, so no Frappe site is needed.
"""

import json
import unittest
from decimal import Decimal
from pathlib import Path

from platform_core.sdk.quantity import Quantity, QuantityDisplay, UnitTable, unit_table

ROOT = Path(__file__).resolve().parents[4]
CONTRACT_TABLE = ROOT / "contracts" / "units.json"
APP_TABLE = Path(__file__).resolve().parents[1] / "config" / "units.json"


class QuantityTest(unittest.TestCase):
	def test_cc_p263_a_one_mile_is_stored_with_its_base_value(self):
		quantity = Quantity(Decimal("1"), "mile")

		self.assertEqual(quantity.entered_value, Decimal("1"))
		self.assertEqual(quantity.entered_unit, "mile")
		self.assertEqual(quantity.dimension, "length")
		self.assertEqual(quantity.base_unit, "metre")
		self.assertEqual(quantity.base_value, Decimal("1609.344"))
		self.assertEqual(
			quantity.to_dict(),
			{"entered_value": "1", "entered_unit": "mile", "base_unit": "metre", "base_value": "1609.344"},
		)
		self.assertEqual(Quantity.from_dict(quantity.to_dict()), quantity)

	def test_cc_p263_b_ten_conversions_keep_the_entered_value(self):
		entered = Quantity(Decimal("2.5"), "mile")
		stored = entered.to_dict()
		quantity = entered
		for round_trip in range(10):
			metres = quantity.value_in("metre")
			self.assertEqual(metres, Decimal("4023.36"), round_trip)
			miles = Quantity(metres, "metre").value_in("mile")
			self.assertEqual(miles, Decimal("2.5"), round_trip)
			quantity = Quantity.from_dict(quantity.to_dict())

		self.assertEqual(quantity, entered)
		self.assertEqual(quantity.to_dict(), stored)
		self.assertEqual(quantity.entered_value, Decimal("2.5"))
		self.assertEqual(quantity.entered_unit, "mile")

	def test_cc_p263_c_float_value_is_refused(self):
		with self.assertRaises(ValueError):
			Quantity(1.0, "mile")
		with self.assertRaises(ValueError):
			Quantity(True, "mile")
		with self.assertRaises(ValueError):
			Quantity.from_dict({"entered_value": 1.0, "entered_unit": "mile", "base_unit": "metre", "base_value": "1609.344"})

	def test_unknown_unit_and_tampered_record_are_refused(self):
		with self.assertRaises(ValueError):
			Quantity(Decimal("1"), "parsec")
		with self.assertRaises(ValueError):
			Quantity(Decimal("NaN"), "mile")
		with self.assertRaises(ValueError):
			Quantity.from_dict({"entered_value": "1", "entered_unit": "mile", "base_unit": "metre", "base_value": "1609"})
		with self.assertRaises(ValueError):
			Quantity(Decimal("1"), "mile").value_in("kilogram")

	def test_value_that_does_not_divide_exactly_is_rounded_for_display_only(self):
		quantity = Quantity(Decimal("1000"), "metre")

		self.assertEqual(quantity.value_in("mile"), Decimal("0.621371"))
		self.assertEqual(quantity.entered_value, Decimal("1000"))
		self.assertEqual(quantity.base_value, Decimal("1000"))


class QuantityDisplayTest(unittest.TestCase):
	def display(self, system, country=None):
		return QuantityDisplay(system_reader=lambda user: system, country_reader=lambda user: country)

	def test_display_follows_the_users_measurement_system(self):
		quantity = Quantity(Decimal("10"), "kilometre")

		self.assertEqual(self.display("imperial", "US").for_user(quantity, "a@example.com"), (Decimal("6.213712"), "mile"))
		self.assertEqual(self.display("metric", "TR").for_user(quantity, "b@example.com"), (Decimal("10000"), "metre"))
		self.assertEqual(quantity.entered_value, Decimal("10"))
		self.assertEqual(quantity.entered_unit, "kilometre")

	def test_mixed_profile_shows_miles_and_kilograms_in_great_britain(self):
		display = self.display("imperial", "GB")
		distance = Quantity(Decimal("1609.344"), "metre")
		weight = Quantity(Decimal("2"), "pound")

		self.assertEqual(display.for_user(distance, "c@example.com"), (Decimal("1"), "mile"))
		self.assertEqual(display.for_user(weight, "c@example.com"), (Decimal("0.90718474"), "kilogram"))
		# The same weight is shown in pounds in the United States.
		self.assertEqual(self.display("imperial", "US").for_user(weight, "d@example.com"), (Decimal("2"), "pound"))
		# A British user who chooses metric gets the metric profile.
		self.assertEqual(self.display("metric", "GB").for_user(distance, "e@example.com"), (Decimal("1609.344"), "metre"))

	def test_unknown_system_falls_back_to_metric(self):
		self.assertEqual(
			self.display("cubits").for_user(Quantity(Decimal("1"), "mile"), "f@example.com"),
			(Decimal("1609.344"), "metre"),
		)


class UnitTableTest(unittest.TestCase):
	def test_every_profile_names_known_units_of_the_right_dimension(self):
		table = unit_table()
		for profile in table.profiles:
			for dimension in table.dimensions:
				self.assertEqual(table.unit(table.display_unit(profile, dimension)).dimension, dimension)

	def test_float_factor_in_the_table_is_refused(self):
		with self.assertRaises(ValueError):
			UnitTable(
				{
					"display_places": 6,
					"dimensions": {"length": {"base_unit": "metre", "units": {"metre": "1", "mile": 1609.344}}},
					"profiles": {"metric": {"length": "metre"}},
					"country_profiles": {},
				}
			)

	@unittest.skipUnless(CONTRACT_TABLE.exists(), "contracts/ is not installed with the app")
	def test_app_copy_matches_the_contract_table(self):
		contract = json.loads(CONTRACT_TABLE.read_text(encoding="utf-8"))
		copy = json.loads(APP_TABLE.read_text(encoding="utf-8"))
		contract.pop("$comment", None)
		copy.pop("$comment", None)
		self.assertEqual(copy, contract)


if __name__ == "__main__":
	unittest.main()
