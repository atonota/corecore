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
clock. Domain aliases require a scan of the other sites to reject duplicate ownership. It fixes the answer on `frappe.local.request_site` for the rest of the request.
Any other host gets a bare 404 that names no site.

Frappe has already loaded the site and its session before the hook runs. The two earlier hooks
read no site records. The request gets no page and no data from the site.

Internal callers must opt in per site. Set site_header_peers to trusted peer IPs and site_header_hosts in site_config.json to the
exact internal host names used by the bench, for example ["127.0.0.1", "::1"]. The reverse
proxy must replace any client-supplied site header. Never trust a public IP as an internal host.
"""

import ipaddress
import json
import re
from collections.abc import Mapping
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

import frappe
from werkzeug.exceptions import NotFound

from platform_core.net.site_changes import SiteChanges

from platform_core.net import tls_domain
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
	"""Only local names, loopback addresses and private unicast addresses qualify."""
	if host == "localhost" or host.endswith(".localhost"):
		return True
	try:
		address = ipaddress.ip_address(host)
	except ValueError:
		return False
	return address.is_loopback or (
		address.is_private and not (address.is_unspecified or address.is_multicast or address.is_reserved)
	)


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


def read_site_config(sites_path: str | Path, site: str) -> Mapping | None:
	"""Distinguish an unreadable site from a valid site without aliases."""
	try:
		text = (Path(sites_path) / site / SITE_CONFIG).read_text(encoding="utf-8")
		config = json.loads(text)
	except (OSError, ValueError):
		return None
	return config if isinstance(config, Mapping) else None


def is_site_folder(sites_path: str | Path, name: str) -> bool:
	try:
		return (Path(sites_path) / name / SITE_CONFIG).is_file()
	except OSError:
		# An unreadable folder still counts as taken. Refusing is the safe answer.
		return True


class AliasIndex:
	"""Keep one bench per worker. Never publish a partial or changing ownership table."""

	def __init__(self, observe):
		self._observe = observe
		self._lock = Lock()
		self._changes = None
		self._root = None
		self._owners = {}

	def lookup(self, root: Path, name: str) -> str | None:
		with self._lock:
			if self._changes is not None:
				if self._root == root and not self._changes.changed():
					return self._owners.get(name)
				self._changes.close()
				self._changes = None

			changes = self._observe()
			try:
				changes.watch(root, directory=True)
				owners = {}
				for folder in root.iterdir():
					if folder.is_symlink() or not folder.is_dir():
						continue
					changes.watch(folder, directory=True)
					if not is_site_folder(root, folder.name):
						continue
					changes.watch(folder / SITE_CONFIG)
					config = read_site_config(root, folder.name)
					if config is None:
						return None
					for alias in registered_names(config):
						# Site folders always take precedence over aliases.
						if alias in owners or is_site_folder(root, alias):
							owners[alias] = None
						elif (root / alias).is_symlink():
							raise OSError("Cannot track a linked alias directory")
						else:
							owners[alias] = folder.name
				if changes.changed():
					return None
				self._root = root
				self._owners = owners
				self._changes = changes
				return self._owners.get(name)
			finally:
				if self._changes is not changes:
					changes.close()


_aliases = AliasIndex(SiteChanges)


def site_for_host(
	sites_path: str | Path, site: str, host: object, site_header: object = None, peer: str | None = None
) -> str | None:
	"""Return `site` when the open site may answer this host. Return None otherwise."""
	name = normalize_host(host)
	if not name:
		return None
	if name == site.lower():
		return site
	if is_internal_host(name):
		config = read_site_config(sites_path, site) or {}
		peers = config.get("site_header_peers")
		if not peer or not isinstance(peers, list) or peer not in peers:
			return None
		allowed = config.get("site_header_hosts")
		if not isinstance(allowed, list) or name not in allowed:
			return None
		return site if isinstance(site_header, str) and site_header.strip() == site else None
	try:
		owner = _aliases.lookup(Path(sites_path).absolute(), name)
	except OSError:
		# Unsupported filesystem or exhausted watch limit. Use the original safe scan.
		return _scan_alias(sites_path, site, name)
	return site if owner == site else None


def _scan_alias(sites_path: str | Path, site: str, name: str) -> str | None:
	if is_site_folder(sites_path, name):
		return None
	if name not in registered_names(read_site_config(sites_path, site) or {}):
		return None
	try:
		for other in Path(sites_path).iterdir():
			if other.name == site or other.is_symlink() or not is_site_folder(sites_path, other.name):
				continue
			other_config = read_site_config(sites_path, other.name)
			if other_config is None or name in registered_names(other_config):
				return None
	except OSError:
		return None
	return site


def pin_request_site() -> None:
	"""before_request: serve the site only for a host that this site registered."""
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	# The same host that Frappe reads (frappe.utils.get_request_host).
	host = request.host or request.headers.get("Host", "")
	site = site_for_host(
		frappe.local.sites_path,
		frappe.local.site,
		host,
		request.headers.get(SITE_HEADER),
		request.remote_addr,
	)
	if site is None:
		# The web server opened the default site for an unknown domain, or another site's domain.
		raise NotFound()
	frappe.local.request_site = site
	if tls_domain.is_internal_path(getattr(request, "path", "")):
		tls_domain.respond_for_request(request, frappe.local.sites_path)
