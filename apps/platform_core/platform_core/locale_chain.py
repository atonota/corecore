# SPDX-License-Identifier: MIT
"""One locale chain for the bootstrap, labels and notification emails (CC-P268).

The first layer with a language wins: the session (`_lang` of the request), the user
(`User.language`), the department, the tenant (`System Settings.language`), the system
(`default_language` in the site configuration) and en-GB. Apps add the department layer with the
`locale_layer_resolvers` hook. The core declares no entry, so the layer stays empty.

A language counts only when it is open. A closed language is skipped in every layer and the next
layer is used, so a user who picked a language before it closed sees the company language. A
trial language, such as Arabic, is open only on a trial site (CC-P427). The
chosen tag, its CLDR parent locales and en-GB form the fallback chain. Example: tr-TR gives
tr-TR, tr and en-GB.

This module imports only Frappe, so the notification email code can use it without the shell.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import frappe

# Decision 44: British English when the user and the tenant have no language.
DEFAULT_LANGUAGE_TAG = "en-GB"
# Copy of open_languages in contracts/locales.json. The app is installed without that folder.
# contracts/tests/test_notification_locale_copy.py fails when the copy differs.
OPEN_LANGUAGES = ("en", "tr")
# Copy of trial_languages in contracts/locales.json (CC-P427). They open only on a trial site, to
# try right-to-left text end to end. They are not for sale, so a live site never opens them.
TRIAL_LANGUAGES = ("ar",)
# Key of the site environment in the site configuration. Without it the site is live.
SITE_ENVIRONMENT_CONFIG_KEY = "site_environment"
LIVE_ENVIRONMENTS = frozenset({"", "live", "prod", "production"})
# Apps add the department layer with this hook. Each entry is a function path. The function
# takes the user and returns a language tag or None. The core declares no entry (CC-P268).
LOCALE_LAYER_HOOK = "locale_layer_resolvers"
# Key of the system-wide language in the site or bench configuration.
SYSTEM_LANGUAGE_CONFIG_KEY = "default_language"
# Parent locales that differ from truncation, from CLDR supplemental parentLocales. A None
# parent means the root, so the chain goes on with the default. Other tags drop their last subtag.
CLDR_PARENT_LOCALES = {
	**dict.fromkeys(
		("en-AU", "en-CA", "en-GB", "en-IE", "en-IN", "en-MT", "en-NZ", "en-SG", "en-ZA", "en-150"),
		"en-001",
	),
	**dict.fromkeys(("en-AT", "en-BE", "en-CH", "en-DE", "en-DK", "en-FI", "en-NL", "en-SE"), "en-150"),
	**dict.fromkeys(
		(
			"es-AR",
			"es-BO",
			"es-CL",
			"es-CO",
			"es-CR",
			"es-CU",
			"es-DO",
			"es-EC",
			"es-GT",
			"es-HN",
			"es-MX",
			"es-NI",
			"es-PA",
			"es-PE",
			"es-PR",
			"es-PY",
			"es-SV",
			"es-US",
			"es-UY",
			"es-VE",
		),
		"es-419",
	),
	**dict.fromkeys(
		("pt-AO", "pt-CH", "pt-CV", "pt-GQ", "pt-GW", "pt-LU", "pt-MO", "pt-MZ", "pt-ST", "pt-TL"),
		"pt-PT",
	),
	**dict.fromkeys(("az-Arab", "az-Cyrl", "bs-Cyrl", "sr-Latn", "uz-Arab", "uz-Cyrl", "zh-Hant"), None),
	"zh-Hant-MO": "zh-Hant-HK",
}
# Currency of a market. A market without a row gives no currency.
LANGUAGE_TAG = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}|[0-9]{3}))?$")


@dataclass(frozen=True)
class LocaleChain:
	"""The chosen locale, the layer that gave it and the tags to try for a translation."""

	language_tag: str
	language: str
	region: str | None
	layer: str
	fallback_chain: tuple[str, ...]


LocaleLayer = tuple[str, Callable[[str], Any]]


class LocaleChainResolver:
	"""Choose a locale from ordered layers. The first layer with an open, valid tag wins (CC-P268)."""

	def __init__(
		self,
		layers: Sequence[LocaleLayer],
		*,
		open_languages: Iterable[str] | None = None,
	):
		self._layers = tuple(layers)
		if not all(isinstance(name, str) and callable(read) for name, read in self._layers):
			raise TypeError("Each locale layer needs a name and a reader.")
		self._open = frozenset(OPEN_LANGUAGES if open_languages is None else open_languages)

	def resolve(self, user: str) -> LocaleChain:
		for name, read in self._layers:
			parsed = parse_language_tag(read(user))
			if parsed is None or parsed[1] not in self._open:
				continue
			return LocaleChain(*parsed, layer=name, fallback_chain=tuple(fallback_chain(parsed[0])))
		tag, language, region = parse_language_tag(DEFAULT_LANGUAGE_TAG)
		return LocaleChain(tag, language, region, "default", tuple(fallback_chain(tag)))

	@classmethod
	def for_site(cls, site=None, *, with_session: bool = True) -> "LocaleChainResolver":
		"""Layers of a Frappe site: session, user, department, tenant and system.

		`site` is the caller's `frappe` module. The default is the module imported here.
		"""
		site = site or frappe
		layers: list[LocaleLayer] = (
			[("session", lambda _user: _session_language(site))] if with_session else []
		)
		layers.append(("user", lambda user: site.db.get_value("User", user, "language")))
		layers.extend(("department", resolver) for resolver in _department_resolvers(site))
		layers.append(("tenant", lambda _user: site.db.get_single_value("System Settings", "language")))
		layers.append(("system", lambda _user: _site_config(site).get(SYSTEM_LANGUAGE_CONFIG_KEY)))
		return cls(layers, open_languages=site_open_languages(site))


def resolve_locale_chain(user: str, *, site=None, with_session: bool = True) -> LocaleChain:
	"""The one locale rule of the site (CC-P268).

	Order: session, user, department, tenant, system, en-GB. A notification email passes
	`with_session=False`, so the sender's request never picks the recipient's language.
	"""
	return LocaleChainResolver.for_site(site, with_session=with_session).resolve(user)


def is_trial_site(site=None) -> bool:
	"""True when the site config names a trial environment, such as "alpha" (CC-P427).

	A site without the setting, or outside a site context, counts as live.
	"""
	try:
		environment = _site_config(site or frappe).get(SITE_ENVIRONMENT_CONFIG_KEY)
	except (AttributeError, RuntimeError):
		return False
	return str(environment or "").strip().lower() not in LIVE_ENVIRONMENTS


def site_open_languages(site=None) -> tuple[str, ...]:
	"""Open languages of the site: the contract list, plus the trial languages on a trial site."""
	return OPEN_LANGUAGES + TRIAL_LANGUAGES if is_trial_site(site) else OPEN_LANGUAGES


def is_open_language(raw_tag, site=None) -> bool:
	"""True when the language of the tag is open. Example: en-US is open, de-CH is closed.

	Arabic is open only on a trial site (CC-P427).
	"""
	parsed = parse_language_tag(raw_tag)
	return parsed is not None and parsed[1] in site_open_languages(site)


def fallback_chain(language_tag: str) -> list[str]:
	"""The tag, its CLDR parent locales, then en-GB. Example: de-AT gives de-AT, de, en-GB.

	The -u- part only sets formats (CC-P269), so it is not in the chain: tr-TR-u-hc-h12 gives tr-TR.
	"""
	parsed = parse_language_tag(language_tag)
	chain: list[str] = []
	tag = parsed[0].partition("-u-")[0] if parsed else None
	while tag and tag not in chain:
		chain.append(tag)
		tag = CLDR_PARENT_LOCALES[tag] if tag in CLDR_PARENT_LOCALES else tag.rpartition("-")[0]
	if DEFAULT_LANGUAGE_TAG not in chain:
		chain.append(DEFAULT_LANGUAGE_TAG)
	return chain


def _session_language(site):
	form = getattr(getattr(site, "local", None), "form_dict", None) or {}
	return form.get("_lang")


def _department_resolvers(site) -> list[Callable[[str], Any]]:
	get_hooks = getattr(site, "get_hooks", None)
	if not callable(get_hooks):
		return []
	return [site.get_attr(path) for path in get_hooks(LOCALE_LAYER_HOOK) or []]


def _site_config(site) -> Mapping:
	config = getattr(site, "conf", None)
	return config if isinstance(config, Mapping) else {}


def unicode_keywords(extension: str) -> dict[str, str] | None:
	"""Read Unicode key/type pairs, including multi-part calendars. Reject duplicate keys."""
	parts = extension.split("-")
	keywords = {}
	index = 0
	while index < len(parts):
		key = parts[index]
		if not re.fullmatch(r"[a-z0-9][a-z]", key) or key in keywords:
			return None
		index += 1
		start = index
		while index < len(parts) and re.fullmatch(r"[a-z0-9]{3,8}", parts[index]):
			index += 1
		if start == index:
			return None
		keywords[key] = "-".join(parts[start:index])
	return keywords


def parse_language_tag(raw_tag) -> tuple[str, str, str | None] | None:
	"""Normalize the interface tag while keeping the language and region independent of -u-."""
	if not isinstance(raw_tag, str) or not raw_tag.isascii():
		return None
	base, separator, extension = raw_tag.strip().lower().replace("_", "-").partition("-u-")
	if separator and unicode_keywords(extension) is None:
		return None
	parts = base.split("-")
	normal = [parts[0]]
	for part in parts[1:]:
		normal.append(part.title() if len(part) == 4 else part.upper())
	tag = "-".join(normal)
	match = LANGUAGE_TAG.fullmatch(tag)
	if not match:
		return None
	region = match.group(3)
	return tag + separator + extension, match.group(1), region if region and region.isalpha() else None
