# SPDX-License-Identifier: MIT
"""CC-74: a company proves that it owns a custom domain before the domain opens its site.

Each company has its own Frappe site. The company administrator binds a custom domain in two steps:

1. `DomainOwnership.request` makes a temporary verification value for the domain. The value lives
   in the site's own cache for CHALLENGE_TTL. A new request replaces the old value.
2. The company writes the value into the TXT record `_corecore-challenge.<domain>`.
   `DomainOwnership.confirm` reads that record and compares it with the current value.
   Only an exact match binds the domain. The value is then used up.

A stale value never binds the domain: a replaced value, an expired value, or a value of another site.

Binding adds the domain to the `domains` setting of the site. The CC-68 router
(`site_routing.site_for_host`) reads that setting. A domain that another site already registered,
or another site's folder name, is refused here. If two sites still bind the same name at the same
moment, the router serves neither of them. The safe answer wins.

The TXT record is read through a DNS-over-HTTPS service (JSON API, RFC 8484 style). The server
owner pins it in `domain_verification_resolver` of site_config.json. A tenant cannot change it.
Redirects are off. The domain is only a query parameter, never the host that is called.

CC-P278: a domain with letters outside ASCII is converted with IDNA2008 (`sdk.idn`). The site stores
the Punycode form, for example "xn--irket-idb.com.tr". Each answer also gives `display_domain`, the
Unicode form "şirket.com.tr", for people to read.
"""

import hmac
import ipaddress
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import frappe
import requests
from frappe import _
from frappe.installer import update_site_config

from platform_core.net import site_routing
from platform_core.sdk import idn

RECORD_PREFIX = "_corecore-challenge"
VALUE_PREFIX = "corecore-domain-verification="
CHALLENGE_TTL = timedelta(hours=24)
CACHE_KEY = "platform_core:domain_challenge:"
RESOLVER_SETTING = "domain_verification_resolver"
DEFAULT_RESOLVER = "https://cloudflare-dns.com/dns-query"
RESOLVER_TIMEOUT = 5
MAX_ANSWER_BYTES = 64 * 1024
MAX_DOMAIN = 253
TXT_TYPE = 16
DNS_NOERROR = 0
DNS_NXDOMAIN = 3
ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


class DomainNotAllowed(frappe.ValidationError):
	http_status_code = 400


class DomainTaken(frappe.ValidationError):
	http_status_code = 409


class ChallengeMissing(frappe.ValidationError):
	"""No current verification value: none was made, it expired, or it was made on another site."""

	http_status_code = 409


class OwnershipNotProven(frappe.ValidationError):
	"""The TXT record does not hold the current verification value."""

	http_status_code = 409


class ResolverUnavailable(frappe.ValidationError):
	http_status_code = 503


class ResolverError(Exception):
	"""The DNS-over-HTTPS service gave no usable answer."""


def now() -> datetime:
	return datetime.now(UTC)


def require_admin() -> None:
	"""Only the company administrator binds a domain to the company's site."""
	if frappe.session.user != "Administrator" and not ADMIN_ROLES & set(frappe.get_roles()):
		frappe.throw(
			_("No permission to verify domains.", context="platform_core.net"), frappe.PermissionError
		)


def check_domain(raw: object) -> str:
	"""A public DNS name with at least two labels, in Punycode and lower case (IDNA2008).

	Ports, IPs, wildcards and names that IDNA2008 refuses are refused.
	"""
	try:
		text = idn.to_ascii_domain(raw)
	except idn.InvalidDomainError:
		text = ""
	labels = text.split(".")
	refused = (
		not text
		or len(text) > MAX_DOMAIN
		or len(labels) < 2
		or not all(_LABEL.fullmatch(label) for label in labels)
		or site_routing.is_internal_host(text)
	)
	if not refused:
		try:
			ipaddress.ip_address(text)
			refused = True
		except ValueError:
			pass
	if refused:
		frappe.throw(_("Enter a public domain name.", context="platform_core.net"), DomainNotAllowed)
	return text


def display_domain(domain: str) -> str:
	"""The Unicode form of a stored Punycode domain, for people to read."""
	return idn.to_unicode_domain(domain)


class CacheChallengeStore:
	"""Keeps the verification values in the site's own cache. frappe.cache prefixes keys per site."""

	def get(self, domain: str) -> dict | None:
		challenge = frappe.cache.get_value(CACHE_KEY + domain)
		return challenge if isinstance(challenge, dict) else None

	def put(self, domain: str, record: dict, ttl: timedelta) -> None:
		frappe.cache.set_value(CACHE_KEY + domain, record, expires_in_sec=int(ttl.total_seconds()))

	def delete(self, domain: str) -> None:
		frappe.cache.delete_value(CACHE_KEY + domain)


class DohTxtResolver:
	"""Reads TXT records from a pinned DNS-over-HTTPS JSON service."""

	def __init__(self, url: str, session=None, timeout: float = RESOLVER_TIMEOUT):
		if not isinstance(url, str) or not url.startswith("https://"):
			raise ResolverError("the resolver address must use https")
		self._url = url
		self._session = session or requests
		self._timeout = timeout

	def txt_values(self, name: str) -> list[str]:
		try:
			response = self._session.get(
				self._url,
				params={"name": name, "type": "TXT"},
				headers={"Accept": "application/dns-json"},
				timeout=self._timeout,
				allow_redirects=False,
			)
		except requests.RequestException as error:
			raise ResolverError("request failed") from error
		if response.status_code != 200 or len(response.content or b"") > MAX_ANSWER_BYTES:
			raise ResolverError("unusable response")
		try:
			body = response.json()
		except ValueError as error:
			raise ResolverError("response is not JSON") from error
		status = body.get("Status") if isinstance(body, dict) else None
		if status == DNS_NXDOMAIN:
			return []
		if status != DNS_NOERROR:
			raise ResolverError("DNS error")
		values = []
		for answer in body.get("Answer") or []:
			if (
				isinstance(answer, dict)
				and answer.get("type") == TXT_TYPE
				and isinstance(answer.get("data"), str)
			):
				values.append(txt_text(answer["data"]))
		return values


def txt_text(answer_text: str) -> str:
	"""A TXT answer may come as several quoted strings. DNS joins them without a space."""
	parts = _QUOTED.findall(answer_text)
	return "".join(part.replace('\\"', '"').replace("\\\\", "\\") for part in parts) if parts else answer_text


class SiteConfigBinder:
	"""Reads and writes the `domains` setting that the CC-68 router reads."""

	def __init__(self, sites_path: str | Path, site: str, write=update_site_config):
		self._sites_path = Path(sites_path)
		self._site = site
		self._write = write

	def bound(self) -> set[str]:
		return site_routing.registered_names(
			site_routing.read_site_config(self._sites_path, self._site) or {}
		)

	def taken_elsewhere(self, domain: str) -> bool:
		if domain == self._site.lower() or site_routing.is_site_folder(self._sites_path, domain):
			return True
		try:
			for other in self._sites_path.iterdir():
				if other.name == self._site or other.is_symlink():
					continue
				if not site_routing.is_site_folder(self._sites_path, other.name):
					continue
				config = site_routing.read_site_config(self._sites_path, other.name)
				if config is None or domain in site_routing.registered_names(config):
					return True
		except OSError:
			return True
		return False

	def bind(self, domain: str) -> None:
		config = site_routing.read_site_config(self._sites_path, self._site) or {}
		domains = config.get("domains")
		domains = list(domains) if isinstance(domains, list) else []
		domains.append(domain)
		self._write(
			"domains", domains, site_config_path=str(self._sites_path / self._site / site_routing.SITE_CONFIG)
		)


class DomainOwnership:
	"""Makes the verification value and binds the domain when the TXT record matches it."""

	def __init__(self, binder, store, resolver, clock=None, new_token=None, ttl: timedelta = CHALLENGE_TTL):
		self._binder = binder
		self._store = store
		self._resolver = resolver
		self._clock = clock or (lambda: now())
		self._new_token = new_token or (lambda: secrets.token_urlsafe(32))
		self._ttl = ttl

	def request(self, raw_domain: object) -> dict:
		domain = check_domain(raw_domain)
		if domain in self._binder.bound():
			return _answer(domain, bound=True)
		self._refuse_taken(domain)
		expires_at = self._clock() + self._ttl
		token = self._new_token()
		self._store.put(domain, {"token": token, "expires_at": expires_at.isoformat()}, self._ttl)
		return {
			**_answer(domain, bound=False),
			"record_type": "TXT",
			"record_name": record_name(domain),
			"record_value": VALUE_PREFIX + token,
			"expires_at": expires_at.isoformat(),
		}

	def confirm(self, raw_domain: object) -> dict:
		domain = check_domain(raw_domain)
		if domain in self._binder.bound():
			self._store.delete(domain)
			return _answer(domain, bound=True)
		self._refuse_taken(domain)
		expected = self._current_value(domain)
		try:
			values = self._resolver.txt_values(record_name(domain))
		except ResolverError:
			frappe.throw(
				_("The DNS record could not be read. Try again later.", context="platform_core.net"),
				ResolverUnavailable,
			)
		if not any(
			hmac.compare_digest(record_text.strip().encode(), expected.encode()) for record_text in values
		):
			frappe.throw(
				_(
					"The DNS record does not hold the current verification value.",
					context="platform_core.net",
				),
				OwnershipNotProven,
			)
		self._binder.bind(domain)
		self._store.delete(domain)
		return _answer(domain, bound=True)

	def _current_value(self, domain: str) -> str:
		challenge = self._store.get(domain) or {}
		token = challenge.get("token")
		expires_text = challenge.get("expires_at")
		try:
			expires_at = datetime.fromisoformat(expires_text) if isinstance(expires_text, str) else None
		except ValueError:
			expires_at = None
		if not isinstance(token, str) or not token or expires_at is None or self._clock() >= expires_at:
			self._store.delete(domain)
			frappe.throw(
				_("Request a new verification value for this domain.", context="platform_core.net"),
				ChallengeMissing,
			)
		return VALUE_PREFIX + token

	def _refuse_taken(self, domain: str) -> None:
		if self._binder.taken_elsewhere(domain):
			frappe.throw(_("This domain belongs to another site.", context="platform_core.net"), DomainTaken)


def _answer(domain: str, *, bound: bool) -> dict:
	return {"domain": domain, "display_domain": display_domain(domain), "bound": bound}


def record_name(domain: str) -> str:
	return f"{RECORD_PREFIX}.{domain}"


def for_current_site() -> DomainOwnership:
	"""The service with the real site config, cache and pinned DNS-over-HTTPS service."""
	url = frappe.conf.get(RESOLVER_SETTING) or DEFAULT_RESOLVER
	try:
		resolver = DohTxtResolver(url)
	except ResolverError:
		frappe.throw(_("The DNS service is not set up.", context="platform_core.net"), ResolverUnavailable)
	return DomainOwnership(
		SiteConfigBinder(frappe.local.sites_path, frappe.local.site), CacheChallengeStore(), resolver
	)
