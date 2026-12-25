# SPDX-License-Identifier: MIT
"""CC-205: corporate access is limited to the company's own networks.

Expected behaviour comes from task CC-205:

- CC-205-A: a member signs in from the allowed sample network. The member keeps valid access.
- CC-205-B: a request from an outside network sends a forged forwarding header that names an allowed
  address. The network rule cannot be bypassed.

The tests call `platform_core.identity.session_policy.before_request`, the `before_request` hook
that Frappe runs for every request. The real network rule runs. The Frappe runtime, the session
checks of other tasks and the Keycloak check are test doubles, so no site and no network are needed.

Each example has its own sandbox: an invented site, its own site configuration, request and session.
The examples share no data. When Frappe is not installed, small stand-in modules supply only the
imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]


def _real_frappe() -> bool:
	# Another test may leave a stand-in module named "frappe". Only the installed package counts.
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__")
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()
# Documentation ranges (RFC 5737). They are invented sample networks.
ALLOWED_NETWORK = "198.51.100.0/24"
ALLOWED_ADDRESS = "198.51.100.25"
OUTSIDE_ADDRESS = "203.0.113.77"
PROXY_ADDRESS = "10.20.0.5"


class PermissionDeniedError(Exception):
	http_status_code = 403


class SessionEndedError(Exception):
	http_status_code = 401


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench."""
	frappe = _module(
		"frappe",
		PermissionError=PermissionDeniedError,
		SessionExpired=SessionEndedError,
		_=lambda text, context=None: text,
		local=SimpleNamespace(),
		conf={},
	)
	frappe_utils = _module(
		"frappe.utils",
		cint=int,
		cstr=str,
		now_datetime=None,
		time_diff_in_seconds=None,
	)
	frappe.utils = frappe_utils
	identity = _module("platform_core.identity")
	identity.__path__ = [str(PACKAGE / "identity")]
	return {
		"frappe": frappe,
		"frappe.utils": frappe_utils,
		"platform_core.identity": identity,
		"platform_core.identity.site_membership": _module(
			"platform_core.identity.site_membership",
			membership_ended=None,
			session_values=None,
			EXEMPT_USERS=frozenset({"", "Guest", "Administrator"}),
		),
		"platform_core.identity.keycloak_session": _module(
			"platform_core.identity.keycloak_session", ensure_active=None, forget=None
		),
		"platform_core.shell.api": _module("platform_core.shell.api", forget_user_bootstrap=None),
		"platform_core.site_guard": _module(
			"platform_core.site_guard", bind_current_session=None, verify_current_request=None
		),
	}


def _load():
	names = ("platform_core.identity.session_policy", "platform_core.identity.network_policy")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


session_policy, network_policy = _load()


class Sandbox:
	"""One company's site with its own configuration, one request and one cookie session."""

	def __init__(self, site: str, user: str, config: dict, remote_addr: str, headers: dict):
		self.request = SimpleNamespace(
			remote_addr=remote_addr, headers=dict(headers), path="/api/method/ping", form={}, args={}
		)
		# The session is bound to this site and member, like a real sign-in (CC-06).
		binding = {session_policy.SITE_FIELD: site, session_policy.MEMBER_FIELD: user}
		self.session = {"sid": f"{site}-sid", "user": user, "data": binding}
		self.frappe = SimpleNamespace(
			conf=dict(config),
			local=SimpleNamespace(site=site, request=self.request, session=self.session),
			form_dict={},
			PermissionError=PermissionDeniedError,
			SessionExpired=SessionEndedError,
			_=lambda text, context=None: text,
			log_error=Mock(),
		)
		self.ensure_active = Mock(return_value=True)
		self.mark_activity = Mock()
		self.end_session = Mock(side_effect=SessionEndedError)

	def run_hook(self):
		"""Runs the real `before_request` hook with this sandbox as the Frappe runtime."""
		keycloak = SimpleNamespace(ensure_active=self.ensure_active, forget=Mock())
		with (
			patch.object(session_policy, "frappe", self.frappe),
			patch.object(network_policy, "frappe", self.frappe),
			patch.object(session_policy, "verify_current_request", Mock()),
			patch.object(session_policy.site_membership, "membership_ended", Mock(return_value=False)),
			patch.object(session_policy, "_lifespan_reached", Mock(return_value=False)),
			patch.object(session_policy, "_idle_limit_reached", Mock(return_value=False)),
			# CC-200 refreshes cached permissions; this sandbox checks the network policy only.
			patch.object(session_policy, "refresh_access", Mock(return_value=False)),
			# CC-75 company status is another rule. The company of this sandbox is active.
			patch.object(
				session_policy.company_status,
				"service",
				Mock(return_value=SimpleNamespace(access_open=Mock(return_value=True))),
			),
			patch.object(session_policy, "mark_activity", self.mark_activity),
			patch.object(session_policy, "end_session", self.end_session),
			patch.dict(sys.modules, {"platform_core.identity.keycloak_session": keycloak}),
			patch.object(
				importlib.import_module("platform_core.identity"), "keycloak_session", keycloak, create=True
			),
		):
			return session_policy.before_request()


class TestCC205CorporateNetworkPolicy(unittest.TestCase):
	def test_cc_205_a_member_on_allowed_test_network_keeps_access(self):
		sandbox = Sandbox(
			site="cc205-izinli.example.test",
			user="cc205.izinli.uye@example.test",
			config={
				network_policy.ALLOWED_NETWORKS_KEY: [ALLOWED_NETWORK],
				network_policy.TRUSTED_PROXIES_KEY: [PROXY_ADDRESS],
			},
			remote_addr=PROXY_ADDRESS,
			headers={"X-Forwarded-For": ALLOWED_ADDRESS},
		)

		sandbox.run_hook()

		# The session stays open and the request counts as the member's activity.
		sandbox.end_session.assert_not_called()
		sandbox.ensure_active.assert_called_once()
		sandbox.mark_activity.assert_called_once_with(sandbox.session["sid"], sandbox.session["user"])
		self.assertEqual(sandbox.frappe.local.session["user"], "cc205.izinli.uye@example.test")

	def test_cc_205_b_forged_header_from_outside_network_cannot_bypass_rule(self):
		sandbox = Sandbox(
			site="cc205-sahte-baslik.example.test",
			user="cc205.dis.ag@example.test",
			config={
				network_policy.ALLOWED_NETWORKS_KEY: [ALLOWED_NETWORK],
				network_policy.TRUSTED_PROXIES_KEY: [PROXY_ADDRESS],
			},
			# The client connects directly from an outside network and forges every forwarding header.
			remote_addr=OUTSIDE_ADDRESS,
			headers={
				"X-Forwarded-For": ALLOWED_ADDRESS,
				"X-Real-IP": ALLOWED_ADDRESS,
				"Forwarded": f"for={ALLOWED_ADDRESS}",
			},
		)
		# Frappe copies the first X-Forwarded-For value into `request_ip`. The rule must not read it.
		sandbox.frappe.local.request_ip = ALLOWED_ADDRESS

		with self.assertRaises(PermissionDeniedError):
			sandbox.run_hook()

		sandbox.ensure_active.assert_not_called()
		sandbox.mark_activity.assert_not_called()

	def test_cc_205_b_forged_address_behind_trusted_proxy_cannot_bypass_rule(self):
		sandbox = Sandbox(
			site="cc205-vekil.example.test",
			user="cc205.vekil@example.test",
			config={
				network_policy.ALLOWED_NETWORKS_KEY: [ALLOWED_NETWORK],
				network_policy.TRUSTED_PROXIES_KEY: [PROXY_ADDRESS],
			},
			# The proxy appends the real client address. The forged value stays on the left.
			remote_addr=PROXY_ADDRESS,
			headers={"X-Forwarded-For": f"{ALLOWED_ADDRESS}, {OUTSIDE_ADDRESS}"},
		)

		with self.assertRaises(PermissionDeniedError):
			sandbox.run_hook()
		sandbox.mark_activity.assert_not_called()


class TestCC205ClientAddress(unittest.TestCase):
	"""The address rule on its own: the server peer decides, never a header from an untrusted peer."""

	def test_untrusted_peer_ignores_forwarding_header(self):
		address = network_policy.client_address(OUTSIDE_ADDRESS, ALLOWED_ADDRESS, [PROXY_ADDRESS])
		self.assertEqual(str(address), OUTSIDE_ADDRESS)

	def test_trusted_peer_reads_rightmost_untrusted_hop(self):
		address = network_policy.client_address(
			PROXY_ADDRESS, f"{OUTSIDE_ADDRESS}, {ALLOWED_ADDRESS}, 10.20.0.6", [PROXY_ADDRESS, "10.20.0.6"]
		)
		self.assertEqual(str(address), ALLOWED_ADDRESS)

	def test_invalid_hop_gives_no_address(self):
		self.assertIsNone(network_policy.client_address(PROXY_ADDRESS, "not-an-ip", [PROXY_ADDRESS]))

	def test_site_without_policy_allows_every_network(self):
		self.assertTrue(network_policy.is_allowed({}, OUTSIDE_ADDRESS, ""))

	def test_invalid_policy_fails_closed(self):
		config = {network_policy.ALLOWED_NETWORKS_KEY: ["not-a-network"]}
		self.assertFalse(network_policy.is_allowed(config, ALLOWED_ADDRESS, ""))
		self.assertFalse(
			network_policy.is_allowed({network_policy.ALLOWED_NETWORKS_KEY: "x"}, ALLOWED_ADDRESS, "")
		)


if __name__ == "__main__":
	unittest.main()
