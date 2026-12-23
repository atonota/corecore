# SPDX-License-Identifier: MIT
"""CC-68: a domain opens only the site that registered it.

Frappe 16 picks the site of a request from the X-Frappe-Site-Name header or the Host header
(frappe/app.py, init_request). A web server in front can fill that header. With
`serve_default_site`, the bench web server sends a host that names no site to the default site.
That fallback must never serve a company's site for a domain the company did not register.
The domain of site A must never serve site B either.

The registered site table is the bench sites folder. A site answers to:

- its own folder name,
- every name in its `domains` setting (the Press agent and `bench setup add-domain` write it),
- the host of its `host_name` setting.

A folder name always belongs to its own folder. No other site can claim it.

`pin_request_site` runs in `before_request`, right after the G-40 guard and the Server-Timing
clock. It reads only the open site's own `site_config.json`, so the cost does not grow with the
number of sites. It fixes the answer on `frappe.local.request_site` for the rest of the request.
Any other host gets a bare 404 that names no site.

Frappe has already loaded the site and its session before the hook runs. The two earlier hooks
read no site records. The request gets no page and no data from the site.

One exception keeps internal callers working. A request to a localhost name or an IP address
that names the open site in X-Frappe-Site-Name is served. Browser tests, socket.io and benches
that give each site its own port call this way. No public domain name matches this rule.
"""

import ipaddress
import json
import re
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import frappe
from werkzeug.exceptions import NotFound

SITE_CONFIG = "site_config.json"
SITE_HEADER = "X-Frappe-Site-Name"
# A plain DNS name or a bracketed IPv6 address, each with an optional port. Nothing else.
_HOST = re.compile(
	r"(?:(?P<name>[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)|\[(?P<ipv6>[0-9a-f:.]+)\])(?::[0-9]{1,5})?"
)


def normalize_host(raw: object) -> str | None:
	"""Return the bare host in lower case, or None for anything that is not a clean host."""
	if not isinstance(raw, str):
		return None
	text = raw.strip().lower()
	match = _HOST.fullmatch(text[:-1] if text.endswith(".") else text)
	if not match:
		return None
	if match["ipv6"] is not None:
		try:
			return str(ipaddress.IPv6Address(match["ipv6"]))
		except ValueError:
			return None
	name = match["name"]
	return None if ".." in name else name


def is_internal_host(host: str) -> bool:
	"""True for an IP address or a localhost name. A public domain name is never internal."""
	if host == "localhost" or host.endswith(".localhost"):
		return True
	try:
		ipaddress.ip_address(host)
	except ValueError:
		return False
	return True


def registered_names(config: Mapping) -> set[str]:
	"""The names that a site registered in its own settings. Its folder name is not included."""
	names = set()
	domains = config.get("domains")
	if isinstance(domains, list):
		for entry in domains:
			# The Press agent writes a plain name. `bench setup add-domain` can write a mapping.
			domain = entry.get("domain") if isinstance(entry, Mapping) else entry
			if host := normalize_host(domain):
				names.add(host)
	host_name = config.get("host_name")
	if isinstance(host_name, str) and host_name.strip():
		text = host_name.strip()
		try:
			netloc = urlsplit(text if "//" in text else f"//{text}").netloc
		except ValueError:
			netloc = ""
		if host := normalize_host(netloc):
			names.add(host)
	return names


def read_site_config(sites_path: str | Path, site: str) -> Mapping:
	"""The site's own site_config.json, without common_site_config.json. A broken file is empty."""
	try:
		text = (Path(sites_path) / site / SITE_CONFIG).read_text(encoding="utf-8")
	except OSError:
		return {}
	try:
		config = json.loads(text)
	except ValueError:
		return {}
	return config if isinstance(config, Mapping) else {}


def is_site_folder(sites_path: str | Path, name: str) -> bool:
	try:
		return (Path(sites_path) / name / SITE_CONFIG).is_file()
	except OSError:
		# An unreadable folder still counts as taken. Refusing is the safe answer.
		return True


def site_for_host(sites_path: str | Path, site: str, host: object, site_header: object = None) -> str | None:
	"""Return `site` when the open site may answer this host. Return None otherwise."""
	name = normalize_host(host)
	if not name:
		return None
	if name == site.lower():
		return site
	if is_internal_host(name):
		# Only the explicit site header of an internal caller selects the site here.
		return site if isinstance(site_header, str) and site_header.strip() == site else None
	if is_site_folder(sites_path, name):
		# The name is another site's folder name. That site owns it.
		return None
	return site if name in registered_names(read_site_config(sites_path, site)) else None


def pin_request_site() -> None:
	"""before_request: serve the site only for a host that this site registered."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	# The same host that Frappe reads (frappe.utils.get_request_host).
	host = request.host or request.headers.get("Host", "")
	site = site_for_host(frappe.local.sites_path, frappe.local.site, host, request.headers.get(SITE_HEADER))
	if site is None:
		# The web server opened the default site for an unknown domain, or another site's domain.
		raise NotFound()
	frappe.local.request_site = site
