# SPDX-License-Identifier: MIT
"""Corporate access only from the company's own networks (CC-205).

A company may limit its site to its own networks. The site setting `enterprise_allowed_networks`
lists those networks as CIDR text, for example ["198.51.100.0/24", "2001:db8:10::/48"]. The setting
lives only on the server. A request can never change it.

`session_policy.before_request` calls `enforce` on every request of a signed-in user, cookie and token
identities alike. A request from another network gets 403 `PermissionError`. The session stays: the
member keeps access when the member comes back to an allowed network. Guest requests are not checked,
so the sign-in pages still open.

The client address comes from the server, never from a client header:

- The address is the TCP peer that the WSGI server reports (`request.remote_addr`).
- Frappe copies the first `X-Forwarded-For` value into `frappe.local.request_ip`. Any client can write
  that value, so this rule never reads it.
- The peer may be a reverse proxy listed in the site setting `enterprise_trusted_proxies`. Only then is
  `X-Forwarded-For` read, from right to left. The first hop that is not a trusted proxy is the client.
  Values left of that hop come from the client and are ignored. `Forwarded` and `X-Real-IP` are never read.

A site without `enterprise_allowed_networks`, or with an empty list, has no network rule. A setting that
cannot be read closes the site to every network (fail closed) and writes an error log.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

import frappe

ALLOWED_NETWORKS_KEY = "enterprise_allowed_networks"
TRUSTED_PROXIES_KEY = "enterprise_trusted_proxies"
FORWARDED_FOR_HEADER = "X-Forwarded-For"
EXEMPT_USERS = frozenset({"", "Guest"})
DENIAL_MESSAGE = "Access from this network is not allowed for this company."
TRANSLATION_CONTEXT = "platform_core.identity.network_policy"
# A proxy chain longer than this is not read. It is treated as an unknown client.
MAX_FORWARDED_HOPS = 16


class PolicyConfigError(ValueError):
	"""The network setting of the site cannot be read."""


def _address(text: object) -> IPv4Address | IPv6Address | None:
	if not isinstance(text, str):
		return None
	candidate = text.strip()
	if candidate.startswith("[") and candidate.endswith("]"):
		candidate = candidate[1:-1]
	try:
		parsed = ip_address(candidate)
	except ValueError:
		return None
	# An IPv4 client seen through an IPv6 socket counts as the IPv4 address.
	mapped = getattr(parsed, "ipv4_mapped", None)
	return mapped or parsed


def _networks(raw: object) -> list:
	if raw is None:
		return []
	if not isinstance(raw, (list, tuple)):
		raise PolicyConfigError("not a list")
	networks = []
	for entry in raw:
		if not isinstance(entry, str):
			raise PolicyConfigError("entry is not text")
		try:
			networks.append(ip_network(entry.strip(), strict=False))
		except ValueError:
			raise PolicyConfigError("invalid network") from None
	return networks


def _inside(address, networks: Iterable) -> bool:
	return any(address.version == network.version and address in network for network in networks)


def client_address(remote_addr: object, forwarded_for: object, trusted_proxies: Iterable[object]):
	"""The client address of a request, or None when it cannot be known.

	`remote_addr` is the server's TCP peer. `forwarded_for` is read only when that peer is a trusted proxy.
	"""
	peer = _address(remote_addr)
	if peer is None:
		return None
	proxies = _networks(list(trusted_proxies))
	if not _inside(peer, proxies):
		return peer
	raw_hops = forwarded_for.split(",") if isinstance(forwarded_for, str) else []
	hops = [hop.strip() for hop in raw_hops if hop.strip()]
	if len(hops) > MAX_FORWARDED_HOPS:
		return None
	for hop in reversed(hops):
		address = _address(hop)
		if address is None:
			return None
		if not _inside(address, proxies):
			return address
	# Every hop is a trusted proxy: the request started inside the proxy network.
	return peer


def is_allowed(config: Mapping, remote_addr: object, forwarded_for: object) -> bool:
	"""True when the site has no network rule or the client address is inside an allowed network.

	Raises nothing. A setting that cannot be read gives False.
	"""
	try:
		allowed = _networks(config.get(ALLOWED_NETWORKS_KEY))
		if not allowed:
			return True
		address = client_address(remote_addr, forwarded_for, config.get(TRUSTED_PROXIES_KEY) or [])
	except PolicyConfigError:
		return False
	return address is not None and _inside(address, allowed)


def enforce(request, user: str | None) -> None:
	"""Refuses a signed-in user's request from a network outside the company's networks (403)."""
	if request is None or not user or user in EXEMPT_USERS:
		return
	config = frappe.conf or {}
	if config.get(ALLOWED_NETWORKS_KEY) in (None, [], ()):
		return
	headers = getattr(request, "headers", None) or {}
	if is_allowed(config, getattr(request, "remote_addr", None), headers.get(FORWARDED_FOR_HEADER)):
		return
	try:
		_networks(config.get(ALLOWED_NETWORKS_KEY))
		_networks(config.get(TRUSTED_PROXIES_KEY) or [])
	except PolicyConfigError:
		frappe.log_error(title=frappe._("Enterprise network setting is invalid", context=TRANSLATION_CONTEXT))
	raise frappe.PermissionError(frappe._(DENIAL_MESSAGE, context=TRANSLATION_CONTEXT))
