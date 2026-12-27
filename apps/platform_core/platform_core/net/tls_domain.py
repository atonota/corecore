# SPDX-License-Identifier: MIT
"""CC-P353: internal permission check before the edge obtains an on-demand TLS certificate.

The public edge proxy asks `GET /_internal/tls-domain?domain=<domain>` over its container-local
loopback listener before it starts ACME certificate issuance for an unknown SNI host name.

`BenchDomainRegistry` reads the bench site table (`sites/<site>/site_config.json`) written by
`DomainOwnership.confirm` (CC-74). `TlsDomainPolicy` approves certificate issuance only when:

1. The request arrives through the internal loopback edge listener (`127.0.0.1` or `::1`).
2. The request uses `GET` with a single `domain` query parameter and no extra query keys.
3. The candidate domain is a valid public DNS host name (at least two labels, no wildcard,
   no IP literal, no internal name, and not a bench site folder name).
4. Exactly one valid site on the bench lists the domain in its `domains` configuration, and no
   other site folder has an unreadable configuration or claims the same domain.

Every other request receives an empty 404 response so the edge proxy never requests an ACME
certificate for an unverified domain.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path
import re
from typing import NoReturn

from platform_core.net import site_routing

INTERNAL_PREFIX = "/_internal"
INTERNAL_TLS_DOMAIN_PATH = "/_internal/tls-domain"
MAX_DOMAIN_LENGTH = 253
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class TlsDomainDecision:
	"""Outcome of an on-demand TLS domain check."""

	approved: bool
	domain: str | None = None
	site: str | None = None


def is_internal_path(raw_path: object) -> bool:
	"""True when the HTTP path targets the internal edge namespace."""
	if not isinstance(raw_path, str):
		return False
	return raw_path == INTERNAL_PREFIX or raw_path.startswith(INTERNAL_PREFIX + "/")


def normalize_public_domain(raw_domain: object) -> str | None:
	"""Return a lower-case public DNS name with at least two labels, or None."""
	if not isinstance(raw_domain, str):
		return None
	candidate = raw_domain.strip().lower()
	if candidate.endswith("."):
		candidate = candidate[:-1]
	labels = candidate.split(".")
	if (
		not candidate
		or len(candidate) > MAX_DOMAIN_LENGTH
		or len(labels) < 2
		or not all(_DNS_LABEL.fullmatch(label) for label in labels)
		or site_routing.is_internal_host(candidate)
	):
		return None
	try:
		ipaddress.ip_address(candidate)
	except ValueError:
		return candidate
	return None


def custom_domains_of_config(config: Mapping) -> set[str]:
	"""Return normalized custom domain names from a site's `domains` setting."""
	bound_names: set[str] = set()
	configured = config.get("domains")
	if not isinstance(configured, list):
		return bound_names
	for entry in configured:
		raw_name = entry.get("domain") if isinstance(entry, Mapping) else entry
		normalized = site_routing.normalize_host(raw_name)
		if normalized:
			bound_names.add(normalized)
	return bound_names


class BenchDomainRegistry:
	"""Resolves verified custom domains across the bench site folders."""

	def __init__(
		self,
		sites_path: str | Path,
		read_config=None,
		check_site_folder=None,
	) -> None:
		self._sites_path = Path(sites_path)
		self._read_config = read_config or site_routing.read_site_config
		self._check_site_folder = check_site_folder or site_routing.is_site_folder

	def owner_site(self, raw_domain: object) -> str | None:
		"""Return the single bench site that verified `raw_domain`, or None."""
		domain = normalize_public_domain(raw_domain)
		if domain is None:
			return None
		if self._check_site_folder(self._sites_path, domain):
			return None
		matching_sites: list[str] = []
		try:
			for folder in sorted(self._sites_path.iterdir(), key=lambda entry: entry.name):
				if folder.is_symlink() or not self._check_site_folder(self._sites_path, folder.name):
					continue
				config = self._read_config(self._sites_path, folder.name)
				if config is None:
					return None
				if domain in custom_domains_of_config(config):
					matching_sites.append(folder.name)
					if len(matching_sites) > 1:
						return None
		except OSError:
			return None
		return matching_sites[0] if len(matching_sites) == 1 else None


class TlsDomainPolicy:
	"""Decides whether the edge proxy may request an on-demand certificate for a domain."""

	def __init__(self, registry: BenchDomainRegistry) -> None:
		self._registry = registry

	@staticmethod
	def is_internal_edge_caller(remote_addr: object, forwarded_for: object = None) -> bool:
		"""Accept only requests originating from the edge container's loopback listener."""
		if not isinstance(remote_addr, str) or not remote_addr.strip():
			return False
		try:
			peer_ip = ipaddress.ip_address(remote_addr.strip())
		except ValueError:
			return False

		if forwarded_for is None:
			return peer_ip.is_loopback

		if not isinstance(forwarded_for, str) or not forwarded_for.strip():
			return False
		if not (peer_ip.is_loopback or peer_ip.is_private):
			return False

		hops = [hop.strip() for hop in forwarded_for.split(",")]
		if not hops or any(not hop for hop in hops):
			return False
		for hop in hops:
			try:
				hop_ip = ipaddress.ip_address(hop)
			except ValueError:
				return False
			if not hop_ip.is_loopback:
				return False
		return True

	def evaluate(
		self,
		*,
		method: object,
		query_keys: Collection[str],
		domain_values: Sequence[object],
		remote_addr: object,
		forwarded_for: object = None,
	) -> TlsDomainDecision:
		if method != "GET":
			return TlsDomainDecision(approved=False)
		if not self.is_internal_edge_caller(remote_addr, forwarded_for):
			return TlsDomainDecision(approved=False)
		if set(query_keys) != {"domain"} or len(domain_values) != 1:
			return TlsDomainDecision(approved=False)

		normalized = normalize_public_domain(domain_values[0])
		if normalized is None:
			return TlsDomainDecision(approved=False)
		owner = self._registry.owner_site(normalized)
		if owner is None:
			return TlsDomainDecision(approved=False)
		return TlsDomainDecision(approved=True, domain=normalized, site=owner)


def _clear_guest_cookies() -> None:
	import frappe

	cookie_jar = getattr(frappe.local, "cookie_manager", None)
	if cookie_jar is not None:
		cookie_jar.cookies.clear()
		cookie_jar.to_delete.clear()


def respond_for_request(request: object, sites_path: str | Path) -> NoReturn:
	"""Terminate an `/_internal/*` request with 200 (verified domain) or 404."""
	from werkzeug.exceptions import HTTPException
	from werkzeug.wrappers import Response

	_clear_guest_cookies()
	req_path = getattr(request, "path", "")
	if req_path != INTERNAL_TLS_DOMAIN_PATH:
		raise HTTPException(response=Response("", status=404))

	args = getattr(request, "args", None)
	if args is None:
		raise HTTPException(response=Response("", status=404))
	query_keys = tuple(args.keys())
	if hasattr(args, "getlist"):
		domain_values = tuple(args.getlist("domain"))
	elif "domain" in args:
		domain_values = (args["domain"],)
	else:
		domain_values = ()

	headers = getattr(request, "headers", None) or {}
	policy = TlsDomainPolicy(registry=BenchDomainRegistry(sites_path))
	decision = policy.evaluate(
		method=getattr(request, "method", ""),
		query_keys=query_keys,
		domain_values=domain_values,
		remote_addr=getattr(request, "remote_addr", ""),
		forwarded_for=headers.get("X-Forwarded-For"),
	)
	if not decision.approved:
		raise HTTPException(response=Response("", status=404))

	body = json.dumps({"domain": decision.domain, "verified": True})
	raise HTTPException(response=Response(body, status=200, content_type="application/json"))
