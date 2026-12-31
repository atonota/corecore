# SPDX-License-Identifier: MIT
"""Exercise the support write guard after the whole Frappe request authentication chain."""

import time
from unittest.mock import patch

import frappe
import frappe.handler
from frappe.sessions import Session, delete_session
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import impersonation, session_policy, support_jobs, support_session
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests import test_impersonation_write_hooks as write_hooks


class TestSupportHTTP(FrappeAPITestCase):
	def open_cookie(self, *, support):
		previous = frappe.local.session
		try:
			session = Session(user=h.AYSE, user_type="Website User")
			self.addCleanup(delete_session, sid=session.sid, user=h.AYSE, reason="Test cleanup")
			session.data.data.update(session_policy.site_binding(h.AYSE))
			if support:
				session.set_impersonated(h.MEHMET)
			else:
				session.update(force=True)
		finally:
			frappe.local.session = previous
		client = h.new_client()
		client.set_cookie("sid", session.sid, domain=frappe.local.site)
		return client, session.sid

	def bind_support(self, sid):
		now = time.time()
		consent = impersonation.ImpersonationConsent(
			consent_id=frappe.generate_hash(),
			site=frappe.local.site,
			support_session=write_hooks.SUPPORT_RECORD,
			target_user=h.AYSE,
			consented_at=now - 1,
			expires_at=now + 600,
			status=impersonation.ACTIVE_STATUS,
		)
		binding = impersonation.ActiveImpersonationBinding(
			sid=sid,
			site=consent.site,
			support_session=consent.support_session,
			press_consent="test-consent",
			consent_version=1,
			session_key="test-session-key-fake",
			user_consent_id=consent.consent_id,
			impersonated_by=h.MEHMET,
			target_user=consent.target_user,
			operator_issuer=h.ISSUER,
			operator_subject=write_hooks.OPERATOR_SUBJECT,
			keycloak_session_id="test-keycloak-session",
			reason="Fictional support request",
			started_at=now,
			ends_at=consent.expires_at,
		)
		self.addCleanup(
			frappe.cache.delete_value,
			[
				impersonation.CONSENT_KEY_PREFIX + consent.consent_id,
				impersonation.CONSENT_SIDS_SET_PREFIX + consent.consent_id,
				impersonation.BINDING_SID_PREFIX + sid,
			],
		)
		impersonation.FrappeImpersonationConsentStore().update(consent, now=now)
		impersonation.FrappeImpersonationSessionGateway().save_impersonation_binding(binding)

	def test_support_marker_survives_the_full_request_and_a_server_user_change(self):
		self.enterContext(h.SiteSettings({"support_session_user": h.MEHMET, "identity_keycloak_only": 1}))
		if impersonation.SUPPORT_SESSION_ROLE not in frappe.get_roles(h.MEHMET):
			operator = frappe.get_doc("User", h.MEHMET)
			operator.add_roles(impersonation.SUPPORT_SESSION_ROLE)
			self.addCleanup(h.refresh)
			self.addCleanup(operator.remove_roles, impersonation.SUPPORT_SESSION_ROLE)
		support_client, sid = self.open_cookie(support=True)
		self.bind_support(sid)
		member_client, _member_sid = self.open_cookie(support=False)
		observed = []
		execute = frappe.handler.execute_cmd

		def run_as_server(*args, **kwargs):
			# Let the existing RPC run after all auth_hooks. No test endpoint is registered.
			user = execute(*args, **kwargs)
			frappe.set_user("Administrator")
			marker = getattr(frappe.local, "plt_support_sid", None)
			# Compare here so a failed test never prints the cookie value.
			marker_matches = None if marker is None else marker == sid
			marks = support_jobs.job_marks()
			name = "Support HTTP " + frappe.generate_hash(length=8)
			frappe.db.savepoint("support_http")
			try:
				frappe.get_doc({"doctype": "Role", "role_name": name}).insert()
				role_write = "inserted"
			except frappe.PermissionError as error:
				expected = frappe._(
					"This record type cannot be modified during impersonation.",
					context=impersonation.TRANSLATION_CONTEXT,
				)
				if str(error) != expected:
					raise
				role_write = "refused"
			finally:
				exists = bool(frappe.db.exists("Role", name))
				frappe.db.rollback(save_point="support_http")
			observed.append((marker_matches, marks, role_write, exists))
			return user

		with (
			patch.object(frappe.handler, "execute_cmd", run_as_server),
			patch.object(
				support_session, "_call_press", return_value={"consent": "test-consent", "expires_in": 600}
			),
		):
			for client in (support_client, member_client):
				response = h.request(client.get, "/api/method/frappe.auth.get_logged_user")
				self.assertEqual(response.status_code, 200)
				self.assertEqual(response.json["message"], h.AYSE)
		self.assertEqual(
			observed,
			[
				(True, {support_jobs.META_KEY: write_hooks.SUPPORT_RECORD}, "refused", False),
				(None, {}, "inserted", True),
			],
		)
