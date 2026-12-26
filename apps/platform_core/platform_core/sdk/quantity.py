# SPDX-License-Identifier: MIT
"""Quantities stored with the entered value, the entered unit, the base unit and the base value (CC-P263).

All numbers are Decimal. A float is refused, because it cannot hold 1609.344 exactly.
The conversion factors come from one table: contracts/units.json. The app reads its copy in
config/units.json. Converting for display returns a new number. The stored entered value never changes.
A display profile names one unit for each dimension. A country can replace the profile of its
measurement system. For example Great Britain shows distance in miles and weight in kilograms.
Stock, invoice, rounding and legal rules belong to the business application, not to this module.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Context, Decimal, Inexact, InvalidOperation
from functools import cache
from pathlib import Path

UNITS_FILE = Path(__file__).resolve().parents[1] / "config" / "units.json"
DEFAULT_PROFILE = "metric"
# Enough digits for every product of a stored value and a table factor. Inexact is raised, never hidden.
_EXACT = Context(prec=60, traps=[Inexact, InvalidOperation])


@dataclass(frozen=True, slots=True)
class Unit:
	code: str
	dimension: str
	factor: Decimal


class UnitTable:
	"""The conversion table: one base unit per dimension and the factor of every unit."""

	def __init__(self, table: Mapping):
		self._units: dict[str, Unit] = {}
		self._bases: dict[str, str] = {}
		for dimension, spec in table["dimensions"].items():
			base = spec["base_unit"]
			for code, raw_factor in spec["units"].items():
				if code in self._units:
					raise ValueError(f"The unit {code} is listed twice.")
				factor = _decimal(raw_factor, f"factor of {code}")
				if factor <= 0:
					raise ValueError(f"The factor of {code} must be greater than zero.")
				self._units[code] = Unit(code, dimension, factor)
			if base not in spec["units"] or self._units[base].factor != 1:
				raise ValueError(f"The base unit of {dimension} must have the factor 1.")
			self._bases[dimension] = base
		self.places = table["display_places"]
		if type(self.places) is not int or self.places < 0:
			raise ValueError("display_places must be a whole number.")
		self.profiles: dict[str, dict[str, str]] = {name: dict(units) for name, units in table["profiles"].items()}
		self._country_profiles = {
			country: dict(systems) for country, systems in table.get("country_profiles", {}).items()
		}
		if DEFAULT_PROFILE not in self.profiles:
			raise ValueError("The metric profile is required.")
		for name, units in self.profiles.items():
			if set(units) != set(self._bases):
				raise ValueError(f"The profile {name} must name one unit for each dimension.")
			for dimension, code in units.items():
				if self.unit(code).dimension != dimension:
					raise ValueError(f"The profile {name} shows {dimension} in {code}.")
		for systems in self._country_profiles.values():
			if any(profile not in self.profiles for profile in systems.values()):
				raise ValueError("A country profile must name a listed profile.")

	@property
	def dimensions(self) -> tuple[str, ...]:
		return tuple(self._bases)

	def unit(self, code) -> Unit:
		if not isinstance(code, str) or code not in self._units:
			raise ValueError(f"Unknown unit: {code!r}")
		return self._units[code]

	def base_unit(self, dimension: str) -> str:
		return self._bases[dimension]

	def profile(self, measurement_system: str | None, country: str | None = None) -> str:
		"""Profile of a measurement system. The country's own profile comes first. Unknown is metric."""
		if measurement_system not in self.profiles:
			return DEFAULT_PROFILE
		return self._country_profiles.get(country or "", {}).get(measurement_system, measurement_system)

	def display_unit(self, profile: str, dimension: str) -> str:
		return self.profiles[profile][dimension]


@cache
def unit_table() -> UnitTable:
	return UnitTable(json.loads(UNITS_FILE.read_text(encoding="utf-8")))


@dataclass(frozen=True, slots=True)
class Quantity:
	"""A measured value. `entered_value` and `entered_unit` are never rewritten."""

	entered_value: Decimal
	entered_unit: str
	dimension: str = field(init=False)
	base_unit: str = field(init=False)
	base_value: Decimal = field(init=False)

	def __post_init__(self):
		table = unit_table()
		entered = _decimal(self.entered_value, "entered value")
		unit = table.unit(self.entered_unit)
		object.__setattr__(self, "entered_value", entered)
		object.__setattr__(self, "dimension", unit.dimension)
		object.__setattr__(self, "base_unit", table.base_unit(unit.dimension))
		object.__setattr__(self, "base_value", _EXACT.multiply(entered, unit.factor))

	def value_in(self, unit: str, *, places: int | None = None) -> Decimal:
		"""The value in another unit of the same dimension. The stored value does not change.

		The entered unit returns the entered value. An exact result is returned as it is. A result
		without an exact decimal form is rounded half to even to `places`, by default the table's.
		"""
		table = unit_table()
		target = table.unit(unit)
		if target.dimension != self.dimension:
			raise ValueError(f"{self.entered_unit} cannot be shown in {unit}.")
		if target.code == self.entered_unit:
			return self.entered_value
		try:
			return _EXACT.divide(self.base_value, target.factor)
		except Inexact:
			pass
		digits = table.places if places is None else places
		rough = Context(prec=60).divide(self.base_value, target.factor)
		return rough.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_EVEN)

	def to_dict(self) -> dict:
		"""Text form for storage. Decimals stay exact."""
		return {
			"entered_value": str(self.entered_value),
			"entered_unit": self.entered_unit,
			"base_unit": self.base_unit,
			"base_value": str(self.base_value),
		}

	@classmethod
	def from_dict(cls, stored: Mapping) -> "Quantity":
		record = cls(_decimal(stored["entered_value"], "entered value"), stored["entered_unit"])
		if stored["base_unit"] != record.base_unit or _decimal(stored["base_value"], "base_value") != record.base_value:
			raise ValueError("The stored base value does not match the conversion table.")
		return record


class QuantityDisplay:
	"""Show a quantity in the unit of the user's display profile.

	The user's measurement system and country come from the shell's resolver by default.
	Tests pass their own readers.
	"""

	def __init__(
		self,
		system_reader: Callable[[str], str | None] | None = None,
		country_reader: Callable[[str], str | None] | None = None,
		table: UnitTable | None = None,
	):
		if system_reader is None or country_reader is None:
			from platform_core.shell.session_locale import MeasurementSystemResolver, user_country

			system_reader = system_reader or MeasurementSystemResolver().for_user
			country_reader = country_reader or user_country
		self._system = system_reader
		self._country = country_reader
		self._table = table

	def for_user(self, quantity: Quantity, user: str) -> tuple[Decimal, str]:
		table = self._table or unit_table()
		profile = table.profile(self._system(user), self._country(user))
		unit = table.display_unit(profile, quantity.dimension)
		return quantity.value_in(unit), unit


def _decimal(raw_number, name: str) -> Decimal:
	if isinstance(raw_number, (bool, float)):
		raise ValueError(f"The {name} must be exact, not a float.")
	try:
		number = Decimal(raw_number) if isinstance(raw_number, (Decimal, int, str)) else None
	except InvalidOperation:
		number = None
	if number is None or not number.is_finite():
		raise ValueError(f"The {name} is not a number.")
	return number
