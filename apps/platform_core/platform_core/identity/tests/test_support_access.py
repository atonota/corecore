"""G-59, G-82 and CC-27: support access needs valid institution consent, record scope and operator identity.

The rule is checked on verified `ops-bff` token claims (oidc_verify has already checked the
signature, `exp`, `iss`, the single `aud` and `azp`) and through `SupportAccessService`, which
takes its collaborators through its constructor. These tests need no Frappe site.
"""

import unittest

from platform_core.identity.support_access import (
	OPS_BFF,
	CallableClock,
	InMemoryApprovalStore,
	RecordScope,
	SupportAccessDeniedError,
	SupportAccessService,
	SupportApproval,
	SupportSession,
	authorize,
)

ISSUER = "https://id.example.test/realms/platform"
NOW = 1_800_000_000.0


def _claims(**changes):
	claims = {"iss": ISSUER, "sub": "operator-1", "azp": OPS_BFF, "aud": "site-tenant1", "exp": NOW + 60}
	claims.update(changes)
	return {name: claim for name, claim in claims.items() if claim is not None}


def _session(**changes):
	values = {
		"name": "SUP-0001",
		"status": "Active",
		"operator_issuer": ISSUER,
		"operator_subject": "operator-1",
		"consent_given_at": NOW - 600,
		"consent_expires_at": NOW + 600,
		"consent_revoked_at": None,
	}
	values.update(changes)
	return SupportSession(**values)


class SupportConsentTest(unittest.TestCase):
	def assert_denied(self, reason, claims=None, session="default"):
		session = _session() if session == "default" else session
		with self.assertRaises(SupportAccessDeniedError) as caught:
			authorize(claims or _claims(), session, now=NOW)
		self.assertEqual(caught.exception.reason, reason)
		self.assertEqual(caught.exception.http_status_code, 403)

	def test_active_consented_session_is_allowed(self):
		grant = authorize(_claims(), _session(), now=NOW)
		self.assertEqual(grant["support_session"], "SUP-0001")
		self.assertTrue(grant["read_only"])

	def test_no_session_is_denied(self):
		self.assert_denied("no_support_session", session=None)

	def test_session_without_consent_is_denied(self):
		self.assert_denied("no_consent", session=_session(consent_given_at=None))

	def test_expired_consent_is_denied(self):
		self.assert_denied("consent_expired", session=_session(consent_expires_at=NOW))
		self.assert_denied("consent_expired", session=_session(consent_expires_at=None))

	def test_revoked_consent_is_denied(self):
		self.assert_denied("consent_revoked", session=_session(consent_revoked_at=NOW - 1))

	def test_consent_given_in_the_future_is_denied(self):
		self.assert_denied("no_consent", session=_session(consent_given_at=NOW + 5))

	def test_closed_session_is_denied(self):
		for status in ("Closed", "Requested", "Expired", "", None):
			with self.subTest(status=status):
				self.assert_denied("session_not_active", session=_session(status=status))

	def test_other_service_token_is_denied(self):
		for azp in ("identity-sync", "press-service", "agent-service", None):
			with self.subTest(azp=azp):
				self.assert_denied("not_support_service", claims=_claims(azp=azp))


class OperatorIdentityTest(unittest.TestCase):
	def test_the_operator_identity_is_carried_into_the_grant(self):
		grant = authorize(_claims(), _session(), now=NOW)
		self.assertEqual(grant["operator"], {"issuer": ISSUER, "subject": "operator-1"})

	def test_another_operator_cannot_use_the_session(self):
		with self.assertRaises(SupportAccessDeniedError) as caught:
			authorize(_claims(sub="operator-2"), _session(), now=NOW)
		self.assertEqual(caught.exception.reason, "operator_mismatch")

	def test_the_same_subject_from_another_issuer_is_another_operator(self):
		with self.assertRaises(SupportAccessDeniedError) as caught:
			authorize(_claims(iss="https://other.example.test/realms/platform"), _session(), now=NOW)
		self.assertEqual(caught.exception.reason, "operator_mismatch")

	def test_a_token_without_subject_is_denied(self):
		for sub in (None, "", 7):
			with self.subTest(sub=sub), self.assertRaises(SupportAccessDeniedError) as caught:
				authorize(_claims(sub=sub), _session(), now=NOW)
			self.assertEqual(caught.exception.reason, "operator_mismatch")

	def test_the_grant_cannot_change_the_session(self):
		session = _session()
		grant = authorize(_claims(), session, now=NOW)
		grant["operator"]["subject"] = "operator-2"
		self.assertEqual(authorize(_claims(), session, now=NOW)["operator"]["subject"], "operator-1")


class InstitutionScopedSupportTest(unittest.TestCase):
	def test_token_authorization_enforces_organization_and_record_scope(self):
		scoped_session = _session(
			organization="org-alpha",
			scope=(RecordScope("Trial Note", "Ö1"),),
			approved_by="approver@alpha.test",
			reason="Check record O1",
		)
		grant = authorize(
			_claims(),
			scoped_session,
			now=NOW,
			organization="org-alpha",
			target=("Trial Note", "Ö1"),
		)
		self.assertEqual(grant["organization"], "org-alpha")
		self.assertEqual(grant["scope"], [{"doctype": "Trial Note", "record_name": "Ö1"}])

		with self.assertRaises(SupportAccessDeniedError) as wrong_org:
			authorize(
				_claims(), scoped_session, now=NOW, organization="org-beta", target=("Trial Note", "Ö1")
			)
		self.assertEqual(wrong_org.exception.reason, "organization_mismatch")

		with self.assertRaises(SupportAccessDeniedError) as wrong_record:
			authorize(
				_claims(), scoped_session, now=NOW, organization="org-alpha", target=("Trial Note", "Ö2")
			)
		self.assertEqual(wrong_record.exception.reason, "out_of_scope")

	def test_wildcards_and_restricted_doctypes_are_rejected_in_scope(self):
		for bad_doctype, bad_record, expected_reason in (
			("*", "Ö1", "invalid_scope"),
			("Trial Note", "*", "invalid_scope"),
			("", "Ö1", "invalid_scope"),
			("Trial Note", "   ", "invalid_scope"),
			("User", "member@example.test", "restricted_doctype"),
			("OAuth Bearer Token", "tok-1", "restricted_doctype"),
			("PLT Tenant Settings", "PLT Tenant Settings", "restricted_doctype"),
		):
			with self.subTest(doctype=bad_doctype, record=bad_record):
				with self.assertRaises(SupportAccessDeniedError) as caught:
					RecordScope(bad_doctype, bad_record)
				self.assertEqual(caught.exception.reason, expected_reason)

	def test_approval_serialization_round_trip_preserves_approver_and_scope(self):
		store = InMemoryApprovalStore()
		clock_now = [NOW]

		class StubContext:
			def __init__(self) -> None:
				self.actor = "operator@example.test"

			def current_user(self) -> str:
				return self.actor

			def current_organization(self) -> str:
				return "org-roundtrip"

			def current_site(self) -> str:
				return "roundtrip.example.test"

			def roles_of(self, user: str) -> tuple[str, ...]:
				return ("Tenant Admin",) if user == "approver@example.test" else ("PLT Support Session",)

			def user_enabled(self, user: str) -> bool:
				return True

			def is_eligible_operator(self, user: str) -> bool:
				return user == "operator@example.test"

			def can_approve(self, user: str, organization: str) -> bool:
				return user == "approver@example.test" and organization == "org-roundtrip"

		class StubRecords:
			def read_record(self, doctype: str, record_name: str) -> dict[str, object]:
				return {"doctype": doctype, "name": record_name, "fields": {"title": "Sample"}}

		context = StubContext()
		service = SupportAccessService(
			store=store,
			context=context,
			records=StubRecords(),
			clock=CallableClock(lambda: clock_now[0]),
		)

		for bad_reason in ("", "   ", "\x00bad"):
			with self.assertRaises(SupportAccessDeniedError) as caught_reason:
				service.submit_request(
					operator="operator@example.test",
					reason=bad_reason,
					scope=[("Trial Note", "Ö1")],
					expires_at=NOW + 600,
				)
			self.assertEqual(caught_reason.exception.reason, "invalid_reason")

		for bad_expiry in (NOW, NOW - 1, NOW + 25 * 3600, float("nan")):
			with self.assertRaises(SupportAccessDeniedError) as caught_expiry:
				service.submit_request(
					operator="operator@example.test",
					reason="Check expiry bounds",
					scope=[("Trial Note", "Ö1")],
					expires_at=bad_expiry,
				)
			self.assertEqual(caught_expiry.exception.reason, "invalid_expiry")

		pending = service.submit_request(
			operator="operator@example.test",
			reason="Inspect single record",
			scope=[("Trial Note", "Ö1"), {"doctype": "Trial Note", "record_name": "Ö1"}],
			expires_at=NOW + 600,
		)
		self.assertEqual(len(pending.scope), 1)

		clock_now[0] = NOW + 15
		context.actor = "approver@example.test"
		approved = service.approve_request(pending.approval_id)
		restored = SupportApproval.from_dict(approved.to_dict())
		self.assertEqual(restored, approved)


if __name__ == "__main__":
	unittest.main()
