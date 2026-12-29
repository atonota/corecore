# SPDX-License-Identifier: MIT
"""Unit and entry-point tests for internal on-demand TLS domain checks (CC-P353).

Exercises `platform_core.net.tls_domain` (`BenchDomainRegistry`, `TlsDomainPolicy`) and its
wiring inside `platform_core.net.site_routing.pin_request_site` alongside the real custom domain
verification flow (`platform_core.api.domains.request_domain_verification` and
`confirm_domain_verification`).

CC-P353-A (verified custom domain): after DNS TXT confirmation binds the custom domain to a site,
the internal endpoint returns HTTP 200 so the edge proxy may obtain a certificate on demand.
CC-P353-B (unverified custom domain): an unknown or pending-challenge domain returns HTTP 404 so
the edge proxy never requests a certificate.
"""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests import test_cc_74 as cc74

SITE_ALPHA = "company-alpha.app.cc-p353.test"
SITE_BETA = "company-beta.app.cc-p353.test"
VERIFIED_DOMAIN_A = "portal.verified-alpha.cc-p353.test"
UNVERIFIED_DOMAIN_B = "portal.unverified-beta.cc-p353.test"
PENDING_DOMAIN_B = "portal.pending-beta.cc-p353.test"


class FakeQueryArgs(dict):
	"""Werkzeug-compatible query mapping supporting both .get() and .getlist()."""

	def __init__(self, pairs: tuple[tuple[str, str], ...] = ()) -> None:
		super().__init__()
		self._pairs = list(pairs)
		for key, entry in self._pairs:
			if key not in self:
				self[key] = entry

	def getlist(self, key: str) -> list[str]:
		return [entry for pair_key, entry in self._pairs if pair_key == key]


class StandInResponse:
	def __init__(
		self,
		response: str | bytes = "",
		status: int = 200,
		content_type: str = "text/plain; charset=utf-8",
	) -> None:
		if isinstance(response, bytes):
			self._text = response.decode("utf-8")
		else:
			self._text = str(response)
		self.status_code = int(status)
		self.content_type = content_type

	def get_data(self, as_text: bool = False) -> str | bytes:
		return self._text if as_text else self._text.encode("utf-8")


class StandInHttpException(Exception):
	def __init__(self, response: StandInResponse | None = None) -> None:
		super().__init__()
		self.response = response


class StandInNotFound(StandInHttpException):
	def __init__(self) -> None:
		super().__init__(StandInResponse("", status=404))


def build_internal_request(
	*,
	host: str,
	path: str = "/_internal/tls-domain",
	method: str = "GET",
	query_pairs: tuple[tuple[str, str], ...] = (),
	remote_addr: str = "127.0.0.1",
	forwarded_for: str | None = None,
) -> SimpleNamespace:
	headers = {"Host": host}
	if forwarded_for is not None:
		headers["X-Forwarded-For"] = forwarded_for
	return SimpleNamespace(
		host=host,
		path=path,
		method=method,
		args=FakeQueryArgs(query_pairs),
		headers=headers,
		remote_addr=remote_addr,
	)


class TlsDomainPolicyTests(cc74.DomainSiteCase):
	def setUp(self) -> None:
		super().setUp()
		self.sites.add(SITE_ALPHA)
		self.sites.add(SITE_BETA)
		wrappers_mod = types.ModuleType("werkzeug.wrappers")
		wrappers_mod.Response = StandInResponse
		self.stand_ins["werkzeug.exceptions"].HTTPException = StandInHttpException
		self.stand_ins["werkzeug.exceptions"].NotFound = StandInNotFound
		self.stand_ins["werkzeug.wrappers"] = wrappers_mod
		with patch.dict(sys.modules, self.stand_ins):
			sys.modules.pop("platform_core.net.tls_domain", None)
			sys.modules.pop("platform_core.net.site_routing", None)
			self.tls_domain = importlib.import_module("platform_core.net.tls_domain")
			self.site_routing = importlib.import_module("platform_core.net.site_routing")

	def verify_domain_for_site(self, site_name: str, domain_name: str) -> None:
		self.frappe.local.site = site_name
		challenge = self.endpoints.request_domain_verification(domain=domain_name)
		txt_record = f"_corecore-challenge.{domain_name}"
		self.dns.txt[txt_record] = [challenge["record_value"]]
		confirmation = self.endpoints.confirm_domain_verification(domain=domain_name)
		self.assertEqual(
			confirmation, {"domain": domain_name, "display_domain": domain_name, "bound": True}
		)

	def invoke_pin_request_site(self, request_stub: SimpleNamespace, open_site: str = SITE_ALPHA):
		cookie_jar = SimpleNamespace(cookies={"sid": "guest"}, to_delete=["sid"])
		fake_local = SimpleNamespace(
			sites_path=self.sites.path,
			site=open_site,
			request=request_stub,
			cookie_manager=cookie_jar,
		)
		self.stand_ins["frappe"].local = fake_local
		with patch.dict(sys.modules, self.stand_ins):
			try:
				self.site_routing.pin_request_site()
			except StandInHttpException as http_stop:
				return http_stop.response, cookie_jar
		self.fail("Expected pin_request_site to terminate the internal TLS domain request")

	def test_cc_p353_a_verified_custom_domain_is_approved_across_bench_sites(self) -> None:
		# Verify the custom domain on SITE_BETA, while the edge probes through SITE_ALPHA (__FIRST_SITE__).
		self.verify_domain_for_site(SITE_BETA, VERIFIED_DOMAIN_A)

		registry = self.tls_domain.BenchDomainRegistry(self.sites.path)
		policy = self.tls_domain.TlsDomainPolicy(registry=registry)
		decision = policy.evaluate(
			method="GET",
			query_keys=("domain",),
			domain_values=(VERIFIED_DOMAIN_A.upper() + ".",),
			remote_addr="172.20.0.3",
			forwarded_for="127.0.0.1",
		)
		self.assertTrue(decision.approved)
		self.assertEqual(decision.domain, VERIFIED_DOMAIN_A)
		self.assertEqual(decision.site, SITE_BETA)

		request_stub = build_internal_request(
			host=SITE_ALPHA,
			query_pairs=(("domain", VERIFIED_DOMAIN_A),),
			remote_addr="172.20.0.3",
			forwarded_for="127.0.0.1",
		)
		response, cookie_jar = self.invoke_pin_request_site(request_stub, open_site=SITE_ALPHA)
		self.assertIsNotNone(response)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(
			json.loads(response.get_data(as_text=True)),
			{"domain": VERIFIED_DOMAIN_A, "verified": True},
		)
		self.assertEqual(cookie_jar.cookies, {})
		self.assertEqual(cookie_jar.to_delete, [])

	def test_cc_p353_b_unverified_and_pending_domains_are_refused(self) -> None:
		# Start a TXT challenge for PENDING_DOMAIN_B without confirming it; leave UNVERIFIED_DOMAIN_B untouched.
		self.frappe.local.site = SITE_BETA
		challenge = self.endpoints.request_domain_verification(domain=PENDING_DOMAIN_B)
		self.assertFalse(challenge["bound"])

		for candidate in (UNVERIFIED_DOMAIN_B, PENDING_DOMAIN_B, SITE_ALPHA, SITE_BETA):
			with self.subTest(domain=candidate):
				request_stub = build_internal_request(
					host=SITE_ALPHA,
					query_pairs=(("domain", candidate),),
					remote_addr="172.20.0.3",
					forwarded_for="127.0.0.1",
				)
				response, _cookie_jar = self.invoke_pin_request_site(request_stub, open_site=SITE_ALPHA)
				self.assertIsNotNone(response)
				self.assertEqual(response.status_code, 404)
				self.assertEqual(response.get_data(as_text=True), "")

	def test_external_callers_bad_methods_and_ambiguous_domains_are_refused(self) -> None:
		self.verify_domain_for_site(SITE_ALPHA, VERIFIED_DOMAIN_A)

		external_cases = (
			{"remote_addr": "203.0.113.25", "forwarded_for": None},
			{"remote_addr": "172.20.0.3", "forwarded_for": "203.0.113.25"},
			{"remote_addr": "172.20.0.3", "forwarded_for": "127.0.0.1, 203.0.113.25"},
			{"remote_addr": "172.20.0.3", "forwarded_for": None},
		)
		for caller in external_cases:
			with self.subTest(caller=caller):
				request_stub = build_internal_request(
					host=SITE_ALPHA,
					query_pairs=(("domain", VERIFIED_DOMAIN_A),),
					**caller,
				)
				response, _cookie_jar = self.invoke_pin_request_site(request_stub)
				self.assertEqual(response.status_code, 404)

		bad_requests = (
			build_internal_request(
				host=SITE_ALPHA,
				method="POST",
				query_pairs=(("domain", VERIFIED_DOMAIN_A),),
			),
			build_internal_request(
				host=SITE_ALPHA,
				query_pairs=(("domain", VERIFIED_DOMAIN_A), ("domain", VERIFIED_DOMAIN_A)),
			),
			build_internal_request(
				host=SITE_ALPHA,
				query_pairs=(("domain", VERIFIED_DOMAIN_A), ("extra", "1")),
			),
			build_internal_request(
				host=SITE_ALPHA,
				query_pairs=(("domain", "*.cc-p353.test"),),
			),
			build_internal_request(
				host=SITE_ALPHA,
				query_pairs=(("domain", "192.0.2.10"),),
			),
			build_internal_request(
				host=SITE_ALPHA,
				path="/_internal/other",
				query_pairs=(("domain", VERIFIED_DOMAIN_A),),
			),
		)
		for bad_req in bad_requests:
			with self.subTest(path=bad_req.path, method=bad_req.method):
				response, _cookie_jar = self.invoke_pin_request_site(bad_req)
				self.assertEqual(response.status_code, 404)

		# Duplicate ownership across two sites must fail closed (404).
		duplicate_cfg = self.sites.config(SITE_BETA)
		duplicate_cfg["domains"] = [VERIFIED_DOMAIN_A]
		(self.sites.path / SITE_BETA / "site_config.json").write_text(
			json.dumps(duplicate_cfg),
			encoding="utf-8",
		)
		conflict_req = build_internal_request(
			host=SITE_ALPHA,
			query_pairs=(("domain", VERIFIED_DOMAIN_A),),
		)
		conflict_resp, _cookie_jar = self.invoke_pin_request_site(conflict_req)
		self.assertEqual(conflict_resp.status_code, 404)

		# Unknown Host header is refused by site_for_host before any internal check.
		unknown_host_req = build_internal_request(
			host="unknown-host.cc-p353.test",
			query_pairs=(("domain", VERIFIED_DOMAIN_A),),
		)
		fake_local = SimpleNamespace(
			sites_path=self.sites.path,
			site=SITE_ALPHA,
			request=unknown_host_req,
			cookie_manager=None,
		)
		self.stand_ins["frappe"].local = fake_local
		with patch.dict(sys.modules, self.stand_ins):
			with self.assertRaises(StandInNotFound):
				self.site_routing.pin_request_site()


if __name__ == "__main__":
	unittest.main()
