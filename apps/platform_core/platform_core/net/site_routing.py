# SPDX-License-Identifier: MIT
"""CC-68: a domain opens only the site that registered it.

Frappe 16 picks the site of a request from the X-Frappe-Site-Name header or the Host header
(frappe/app.py, init_request). A web server in front can fill that header. With
`serve_default_site`, the bench web server sends a host that names no site to the default site.
That fallback must never open a company's site for a domain the company did not register.
The domain of site A must never open site B either.

The registered site table is the bench sites folder. A site answers to:

- its own folder name,
- every name in its `domains` setting (`bench setup add-domain` writes this list),
- the host of its `host_name` setting.

`pin_request_site` is the first `before_request` hook. It looks the request host up in that
table and fixes the answer on `frappe.local.request_site` for the rest of the request. A host
that no site or two sites registered gets a bare 404. The 404 names no site.
"""

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

import frappe
from werkzeug.exceptions import NotFound

SITE_CONFIG = "site_config.json"


class UnknownDomainError(LookupError):
	"""No site, or more than one site, registered this domain."""


def normalize_host(raw: object) -> str | None:
	"""Return the bare host name in lower case, without the port and the final dot."""
	if not isinstance(raw, str):
		return None
	text = raw.strip()
	if not text or any(char.isspace() for char in text):
		return None
	try:
		host = urlsplit(f"//{text}").hostname
	except ValueError:
		return None
	if not host:
		return None
	return host.rstrip(".").lower() or None


class SiteDirectory:
	"""The registered site table: each domain maps to exactly one site."""

	def __init__(self, registrations: Iterable[tuple[str, str]]):
		owners: dict[str, set[str]] = {}
		for domain, site in registrations:
			host = normalize_host(domain)
			if host:
				owners.setdefault(host, set()).add(site)
		self._owners = owners

	@classmethod
	def from_sites_path(cls, sites_path: str | Path) -> "SiteDirectory":
		registrations = []
		for folder in sorted(Path(sites_path).iterdir()):
			config = _read_site_config(folder)
			if config is None:
				continue
			registrations.extend((domain, folder.name) for domain in _registered_names(folder.name, config))
		return cls(registrations)

	def resolve(self, host: object) -> str:
		owners = self._owners.get(normalize_host(host) or "", set())
		if len(owners) != 1:
			raise UnknownDomainError(host)
		return next(iter(owners))


def _read_site_config(folder: Path) -> Mapping | None:
	path = folder / SITE_CONFIG
	if not path.is_file():
		return None
	try:
		text = path.read_text(encoding="utf-8")
	except OSError:
		return None
	try:
		config = json.loads(text)
	except ValueError:
		# A broken config registers nothing. Frappe cannot open that site either.
		return None
	return config if isinstance(config, Mapping) else None


def _registered_names(site: str, config: Mapping) -> list[str]:
	names = [site]
	domains = config.get("domains")
	if isinstance(domains, list):
		for entry in domains:
			# `bench setup add-domain` writes a plain name, or a mapping when it also stores SSL files.
			domain = entry.get("domain") if isinstance(entry, Mapping) else entry
			if isinstance(domain, str):
				names.append(domain)
	host_name = config.get("host_name")
	if isinstance(host_name, str) and host_name.strip():
		host = urlsplit(host_name.strip() if "//" in host_name else f"//{host_name.strip()}").hostname
		if host:
			names.append(host)
	return names


def pin_request_site() -> None:
	"""before_request: open the site only for a domain that this site alone registered."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	directory = SiteDirectory.from_sites_path(frappe.local.sites_path)
	try:
		# The same host that Frappe reads (frappe.utils.get_request_host).
		site = directory.resolve(request.host or request.headers.get("Host", ""))
	except UnknownDomainError:
		raise NotFound() from None
	if site != frappe.local.site:
		# Frappe opened another site: a forged site header, or the default site fallback.
		raise NotFound()
	frappe.local.request_site = site
