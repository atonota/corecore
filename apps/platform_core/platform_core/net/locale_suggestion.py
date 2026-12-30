# SPDX-License-Identifier: MIT
"""CC-P272: suggest a language and a region to a guest. Never redirect.

The guest page shows an optional strip such as "This site is also in German (Austria)". The
server only builds the suggestion and its reason. The visitor decides. This module never sends a
redirect, never changes a language path prefix and never touches the edge proxy rules.

Inputs:

- the Accept-Language header (RFC 9110, section 12.5.4), in quality order,
- the region of a `GeoRegionProvider`. The product provider reads a country header that a
  trusted edge proxy sets. A site may plug in another provider with the `geo_region_provider` hook.

Language choice, in this order:

1. The first requested language whose base subtag is open (`accept_language`).
2. The closest open relative of a requested language (`closest_open_language`). For example,
   Azerbaijani is not open, so Turkish is suggested.
3. The language of the default locale (`default_language`).

Region choice: the provider region (`geo_region`), then the region of the chosen Accept-Language
tag (`accept_language`), then the region of the default locale (`default_locale`). Only a country
listed in `contracts/locales.json` counts.

A search engine bot gets no suggestion, so every bot gets the same reply and the indexed page
never depends on where the crawler runs.
"""

import ipaddress
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Protocol, runtime_checkable

# Copy of contracts/locales.json. The app is installed without that folder.
# contracts/tests/test_notification_locale_copy.py checks the same values in notification_email.
OPEN_LANGUAGES = ("en", "tr")
DEFAULT_LOCALE = "en-GB"
COUNTRIES_FILE = Path(__file__).resolve().parents[1] / "config" / "measurement_systems.json"

# Closest open relative of a closed language. Only mutually close languages are listed: the Oghuz
# Turkic languages read closest to Turkish. A row only applies when its target is open.
CLOSE_LANGUAGES: Mapping[str, tuple[str, ...]] = {
	"az": ("tr",),
	"gag": ("tr",),
	"tk": ("tr",),
	"crh": ("tr",),
	"sco": ("en",),
}

# User-Agent words of search engine and preview crawlers. Matching is case-insensitive.
BOT_MARKERS = (
	"bot",
	"crawler",
	"spider",
	"slurp",
	"mediapartners-google",
	"adsbot",
	"apis-google",
	"google-inspectiontool",
	"bingpreview",
	"facebookexternalhit",
	"yandex",
	"baiduspider",
	"lighthouse",
)

_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
_REGION = re.compile(r"^[A-Z]{2}$")
_RANGE = re.compile(r"^(?P<tag>[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*|\*)$")
_QUALITY = re.compile(r"^q=(?P<q>0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$", re.IGNORECASE)
MAX_RANGES = 32


@dataclass(frozen=True)
class VisitorRequest:
	"""The parts of a guest request that the suggestion reads."""

	headers: Mapping[str, str]
	remote_addr: str | None = None

	def header(self, name: str) -> str:
		header_value = self.headers.get(name)
		if header_value is None:
			lower = name.lower()
			header_value = next((v for k, v in self.headers.items() if k.lower() == lower), None)
		return header_value if isinstance(header_value, str) else ""


@runtime_checkable
class GeoRegionProvider(Protocol):
	"""Finds the ISO 3166-1 alpha-2 region of a visitor. Returns None when it does not know."""

	def region_for(self, visitor: VisitorRequest) -> str | None: ...


@cache
def known_regions() -> frozenset[str]:
	"""The countries of contracts/locales.json (the app copy in config/measurement_systems.json)."""
	table = json.loads(COUNTRIES_FILE.read_text(encoding="utf-8"))
	return frozenset(table["countries"])


def clean_region(raw: object) -> str | None:
	if not isinstance(raw, str):
		return None
	region = raw.strip().upper()
	return region if _REGION.match(region) and region in known_regions() else None


def contract_open_languages() -> tuple[str, ...]:
	return OPEN_LANGUAGES


def site_open_languages(settings: Mapping) -> tuple[str, ...]:
	"""The site's `open_languages` setting when it holds valid codes. Otherwise the contract list."""
	configured = settings.get("open_languages")
	if isinstance(configured, list):
		codes = tuple(
			dict.fromkeys(
				code.strip().lower()
				for code in configured
				if isinstance(code, str) and _LANGUAGE.match(code.strip().lower())
			)
		)
		if codes:
			return codes
	return OPEN_LANGUAGES


class EdgeHeaderGeoRegionProvider:
	"""Reads the country header that the site's edge proxy sets.

	The site names the header in `geo_region_header` and the proxy addresses in `geo_region_peers`.
	A header from any other address is ignored, so a visitor cannot pick a region for another peer.
	"""

	def __init__(self, header: str | None, trusted_peers: Iterable[str]):
		self.header = header
		self.trusted_peers = frozenset(trusted_peers)

	@classmethod
	def from_settings(cls, settings: Mapping) -> "EdgeHeaderGeoRegionProvider":
		header = settings.get("geo_region_header")
		peers = settings.get("geo_region_peers")
		valid_peers = []
		for peer in peers if isinstance(peers, list) else ():
			try:
				valid_peers.append(str(ipaddress.ip_address(peer)))
			except ValueError:
				continue
		return cls(header.strip() if isinstance(header, str) and header.strip() else None, valid_peers)

	def region_for(self, visitor: VisitorRequest) -> str | None:
		if not self.header or not visitor.remote_addr:
			return None
		try:
			peer = str(ipaddress.ip_address(visitor.remote_addr))
		except ValueError:
			return None
		if peer not in self.trusted_peers:
			return None
		return clean_region(visitor.header(self.header))


def is_search_bot(user_agent: str) -> bool:
	"""A missing User-Agent counts as a bot. Browsers always send one."""
	text = user_agent.strip().lower()
	return not text or any(marker in text for marker in BOT_MARKERS)


def parse_accept_language(header: str) -> list[tuple[str, str | None]]:
	"""(language, region) pairs in quality order. Ranges with q=0, `*` and bad syntax are dropped."""
	ranked = []
	for position, part in enumerate(header.split(",")[:MAX_RANGES]):
		pieces = [piece.strip() for piece in part.split(";")]
		match = _RANGE.match(pieces[0])
		if not match or pieces[0] == "*":
			continue
		quality = 1.0
		for parameter in pieces[1:]:
			found = _QUALITY.match(parameter)
			if not found:
				quality = -1.0
				break
			quality = float(found["q"])
		if quality <= 0:
			continue
		subtags = match["tag"].split("-")
		language = subtags[0].lower()
		region = next((tag.upper() for tag in subtags[1:] if len(tag) == 2 and tag.isalpha()), None)
		ranked.append((-quality, position, language, region))
	ranked.sort()
	return [(language, region) for _q, _position, language, region in ranked]


@dataclass(frozen=True)
class LocaleSuggestion:
	locale: str | None
	language: str | None
	region: str | None
	language_reason: str | None
	region_reason: str | None

	def as_payload(self) -> dict:
		if self.locale is None:
			return {"suggestion": None, "reason": None}
		return {
			"suggestion": {"locale": self.locale, "language": self.language, "region": self.region},
			"reason": {"language": self.language_reason, "region": self.region_reason},
		}


EMPTY_SUGGESTION = LocaleSuggestion(None, None, None, None, None)


class LocaleSuggester:
	"""Builds the suggestion. All sources come in through the constructor."""

	def __init__(
		self,
		open_languages: Iterable[str],
		region_provider: GeoRegionProvider,
		default_locale: str = DEFAULT_LOCALE,
	):
		self.open_languages = tuple(open_languages)
		self.region_provider = region_provider
		default_language, _sep, default_region = default_locale.partition("-")
		self.default_language = default_language
		self.default_region = default_region or None

	def suggest(self, visitor: VisitorRequest) -> LocaleSuggestion:
		if is_search_bot(visitor.header("User-Agent")):
			return EMPTY_SUGGESTION
		ranges = parse_accept_language(visitor.header("Accept-Language"))
		language, tag_region, language_reason = self._language(ranges)
		region, region_reason = self._region(visitor, tag_region)
		locale = f"{language}-{region}" if region else language
		return LocaleSuggestion(locale, language, region, language_reason, region_reason)

	def _language(self, ranges: list[tuple[str, str | None]]) -> tuple[str, str | None, str]:
		for language, region in ranges:
			if language in self.open_languages:
				return language, region, "accept_language"
		for language, region in ranges:
			for relative in CLOSE_LANGUAGES.get(language, ()):
				if relative in self.open_languages:
					return relative, region, "closest_open_language"
		fallback = self.default_language if self.default_language in self.open_languages else None
		fallback = fallback or (self.open_languages[0] if self.open_languages else self.default_language)
		region = next((region for _language, region in ranges if region), None)
		return fallback, region, "default_language"

	def _region(self, visitor: VisitorRequest, tag_region: str | None) -> tuple[str | None, str | None]:
		if region := clean_region(self.region_provider.region_for(visitor)):
			return region, "geo_region"
		if region := clean_region(tag_region):
			return region, "accept_language"
		if region := clean_region(self.default_region):
			return region, "default_locale"
		return None, None
