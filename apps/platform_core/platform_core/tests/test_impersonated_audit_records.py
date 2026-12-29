# SPDX-License-Identifier: MIT
"""A support operator who acts as the tenant administrator cannot read the raw audit records.

The operator has an own report with pseudonyms and without IP addresses (CC-P361, KVKK). The
administrator's list and file show user names and IP addresses, so the impersonated session must
not reach them (CC-P228, CC-P231).
"""

import unittest
from types import SimpleNamespace

from platform_core.identity import impersonation

ACCESS_API = "platform_core.api.access."
# The last two are older entries of the same list. A tail on the path opened them too.
REFUSED_METHODS = (
	ACCESS_API + "list_audit_records",
	ACCESS_API + "export_audit_records",
	ACCESS_API + "list_ai_action_logs",
	ACCESS_API + "create_api_key",
	"platform_core.api.ai.issue_agent_token",
)
PATH_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")


class RecordingGateway(impersonation.FrappeImpersonationSessionGateway):
	"""The real request matcher on one bound session. It keeps the refusals."""

	def __init__(self, path: str, form_fields: dict) -> None:
		runtime = SimpleNamespace(
			local=SimpleNamespace(site="audit.example.test", request=SimpleNamespace(path=path)),
			session=SimpleNamespace(
				user="admin@example.test",
				sid="impersonated-sid",
				data={"impersonated_by": "support@example.test"},
			),
			form_dict=form_fields,
			get_request_header=lambda _name: None,
		)
		super().__init__(runtime)
		self.refusals: list[str] = []

	def is_revoked_sid(self, _sid: str) -> bool:
		return False

	def get_impersonation_binding(self, _sid: str) -> object:
		return object()

	def deny(self, message: str) -> None:
		self.refusals.append(message)


class ImpersonatedAuditRecordsTest(unittest.TestCase):
	def requests(self, method: str):
		# The router runs the first part of the path and ignores the rest.
		for tail in ("", "/", "/x", "/x/y"):
			yield from ((prefix + method + tail, {}) for prefix in PATH_PREFIXES)
		yield "/", {"cmd": method}

	def test_the_methods_are_refused_in_every_call_form(self):
		for method in REFUSED_METHODS:
			for path, form_fields in self.requests(method):
				with self.subTest(path=path, form_fields=form_fields):
					gateway = RecordingGateway(path, form_fields)
					service = impersonation.SupportImpersonationService(
						consent_store=None,
						session_gateway=gateway,
						press_verifier=None,
						audit_recorder=None,
					)

					self.assertTrue(gateway.is_forbidden_impersonated_request())
					self.assertTrue(service.check_request())
					self.assertEqual(
						gateway.refusals, ["This operation is not permitted during impersonation."]
					)

	def test_an_ordinary_read_stays_open(self):
		for path, form_fields in self.requests(ACCESS_API + "list_audit_records_summary"):
			with self.subTest(path=path, form_fields=form_fields):
				self.assertFalse(RecordingGateway(path, form_fields).is_forbidden_impersonated_request())


if __name__ == "__main__":
	unittest.main()
