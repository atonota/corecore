# SPDX-License-Identifier: MIT
"""Country codes that exist only inside this system (owner decision D-20).

ISO 3166-1 has no code for Northern Cyprus. The product uses a code from the range that ISO leaves
to users. Another service reads such a code as unknown or as something else. So a private code is
refused before a billing address, a tax quote or a payment uses it.

The list is `private_countries` in `config/country_formats.json`, a copy of contracts/locales.json.
"""

import json
from functools import cache
from pathlib import Path

COUNTRY_FORMATS_FILE = Path(__file__).resolve().parent / "config" / "country_formats.json"


@cache
def private_countries() -> frozenset[str]:
	return frozenset(json.loads(COUNTRY_FORMATS_FILE.read_text(encoding="utf-8"))["private_countries"])


def is_private_country(country: object) -> bool:
	return isinstance(country, str) and country.strip().upper() in private_countries()


def refuse_private_country(*countries: object) -> None:
	"""Raise ValueError when a country code of a call to an outside service is private."""
	for country in countries:
		if is_private_country(country):
			raise ValueError("a private country code cannot leave this system")
