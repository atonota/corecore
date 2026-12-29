# SPDX-License-Identifier: MIT
"""A quantity keeps the entered value, the entered unit, the base unit and the base value (CC-P263).

The tests call the SDK's public API. Each case builds its own data. The user's measurement system
and country come from test readers, so no Frappe site is needed.
"""

import dataclasses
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


	# CC-P697: the value object row of the DDD check names the tests below. No Frappe site is needed.
	def test_cc_p697_same_value_and_unit_are_equal_and_other_units_differ(self):
		first = Quantity(Decimal("2.5"), "mile")
		second = Quantity("2.5", "mile")

		self.assertEqual(first, second)
		self.assertEqual(hash(first), hash(second))
		self.assertEqual(len({first, second}), 1)
		self.assertNotEqual(first, Quantity(Decimal("2.6"), "mile"))
		# The same length entered in another unit is another value. Only the base value is the same.
		in_metres = Quantity(Decimal("4023.36"), "metre")
		self.assertNotEqual(first, in_metres)
		self.assertEqual(first.base_value, in_metres.base_value)
		self.assertEqual(in_metres.value_in("mile"), Decimal("2.5"))

	def test_cc_p697_entered_precision_is_kept_and_the_value_is_immutable(self):
		quantity = Quantity("1.50", "mile")

		self.assertEqual(quantity.to_dict()["entered_value"], "1.50")
		self.assertEqual(quantity.value_in("mile"), Decimal("1.50"))
		self.assertEqual(quantity.base_value, Decimal("2414.01600"))
		self.assertEqual(Quantity("1", "metre").value_in("mile", places=3), Decimal("0.001"))
		for name, replacement in (("entered_value", Decimal("9")), ("entered_unit", "metre"), ("base_value", Decimal("1"))):
			with self.subTest(name=name), self.assertRaises(dataclasses.FrozenInstanceError):
				setattr(quantity, name, replacement)
		with self.assertRaises((AttributeError, TypeError)):
			quantity.note = "changed"
		self.assertEqual(quantity, Quantity("1.50", "mile"))

	def test_cc_p697_invalid_input_and_incompatible_addition_are_refused(self):
		for entered, unit in (("", "mile"), ("abc", "mile"), (None, "mile"), ("Infinity", "mile"), ("1", None), ("1", 5)):
			with self.subTest(entered=entered, unit=unit), self.assertRaises(ValueError):
				Quantity(entered, unit)
		distance, weight = Quantity("1", "mile"), Quantity("1", "kilogram")
		for left, right in ((distance, weight), (weight, distance), (distance, Decimal("1")), (Decimal("1"), distance)):
			with self.subTest(left=left, right=right), self.assertRaises(TypeError):
				left + right
		self.assertEqual(distance, Quantity("1", "mile"))

	def test_cc_p697_serialized_form_returns_the_same_value(self):
		for quantity in (Quantity("1.50", "mile"), Quantity("0.001", "kilogram"), Quantity("-3", "metre")):
			with self.subTest(quantity=quantity):
				stored = json.loads(json.dumps(quantity.to_dict()))
				restored = Quantity.from_dict(stored)
				self.assertEqual(restored, quantity)
				self.assertEqual(restored.to_dict(), quantity.to_dict())
		with self.assertRaises(ValueError):
			Quantity.from_dict({"entered_value": "1", "entered_unit": "mile", "base_unit": "kilogram", "base_value": "1609.344"})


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
