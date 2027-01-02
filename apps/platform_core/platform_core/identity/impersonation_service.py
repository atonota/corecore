# SPDX-License-Identifier: MIT
"""Rules of consent-bound impersonation and of its write audit trail (SA-28, SA-44, CC-P231).

The service reaches Frappe only through the ports in `impersonation_model`.
`platform_core.identity.impersonation` builds it with the Frappe adapters and re-exports it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
import secrets
import time
from typing import Any

from platform_core.identity.impersonation_model import (
	ACTIVE_STATUS,
	DEFAULT_CONSENT_SECONDS,
	IMPERSONATE_SCOPE,
	INTERNAL_AUDIT_DOCTYPES,
	MAX_CONSENT_SECONDS,
	MAX_IDENTIFIER_LENGTH,
	MAX_REASON_LENGTH,
	PRIVILEGED_TARGET_ROLES,
	RESTRICTED_WRITE_DOCTYPES,
	REVOKED_STATUS,
	SUPPORT_SESSION_DOCTYPE,
	SUPPORT_SESSION_ROLE,
	ActiveImpersonationBinding,
	ImpersonationConsent,
	ImpersonationConsentStore,
	ImpersonationSessionGateway,
	_clean_text,
	_finite_timestamp,
	_recording_impersonation_audit,
)


class SupportImpersonationService:
	"""Domain service governing consent-bound tenant user impersonation and its write audit trail."""

	def __init__(
		self,
		*,
		consent_store: ImpersonationConsentStore,
		session_gateway: ImpersonationSessionGateway,
		press_verifier: Callable[[str, str], Mapping[str, object]],
		audit_recorder: Callable[[Mapping[str, object]], None],
		clock: Callable[[], float] | None = None,
	) -> None:
		self._consents = consent_store
		self._gateway = session_gateway
		self._press_verifier = press_verifier
		self._audit = audit_recorder
		self._clock = (lambda: time.time()) if clock is None else clock

	def _now(self) -> float:
		current_epoch = _finite_timestamp(self._clock())
		if current_epoch is None:
			self._gateway.deny("The support session is not authorized.")
			return 0.0
		return current_epoch

	def _require_eligible_target_user(self, candidate_user: object) -> str:
		cleaned_user = _clean_text(candidate_user, max_length=MAX_IDENTIFIER_LENGTH)
		support_account = self._gateway.configured_support_user()
		if (
			not cleaned_user
			or cleaned_user in {"Guest", "Administrator"}
			or cleaned_user == support_account
		):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		if not self._gateway.user_enabled(cleaned_user):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		target_roles = set(self._gateway.roles_of(cleaned_user))
		if PRIVILEGED_TARGET_ROLES & target_roles or SUPPORT_SESSION_ROLE in target_roles:
			self._gateway.deny("A System Manager account cannot be impersonated.")
			return ""
		if not self._gateway.member_allowed_on_site(cleaned_user):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		return cleaned_user

	def grant_consent(
		self,
		*,
		support_session: object,
		expires_in: object = DEFAULT_CONSENT_SECONDS,
	) -> dict[str, object]:
		"""Record explicit impersonation consent from the signed-in target user for one support session."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("Impersonation consent requires a direct user session.")
		actor = self._require_eligible_target_user(self._gateway.current_user())
		site_name = self._gateway.current_site()
		if not site_name:
			self._gateway.deny("The support session is not authorized.")

		cleaned_session_id = _clean_text(support_session, max_length=MAX_IDENTIFIER_LENGTH)
		if not cleaned_session_id:
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}
		if isinstance(expires_in, bool) or not isinstance(expires_in, int) or not 1 <= expires_in <= MAX_CONSENT_SECONDS:
			self._gateway.deny("Impersonation consent duration is not valid.")
			return {}

		now_epoch = self._now()
		snapshot = self._gateway.get_support_session(cleaned_session_id)
		if (
			snapshot is None
			or snapshot.site != site_name
			or snapshot.ended
			or now_epoch >= snapshot.expires_at
			or IMPERSONATE_SCOPE not in snapshot.scopes
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		capped_expiry = min(now_epoch + float(expires_in), snapshot.expires_at)
		if capped_expiry <= now_epoch:
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		consent = ImpersonationConsent(
			consent_id=f"IMP-{secrets.token_hex(12)}",
			site=site_name,
			support_session=snapshot.record_name,
			target_user=actor,
			consented_at=now_epoch,
			expires_at=capped_expiry,
			status=ACTIVE_STATUS,
		)
		self._consents.save(consent, now=now_epoch)
		self._audit(
			{
				"event": "impersonation_consent_granted",
				"consent_id": consent.consent_id,
				"support_session": snapshot.record_name,
				"consent": snapshot.press_consent,
				"operator_issuer": snapshot.operator_issuer,
				"operator_subject": snapshot.operator_subject,
				"target_user": actor,
				"expires_at": capped_expiry,
				"reference_doctype": SUPPORT_SESSION_DOCTYPE,
				"reference_name": snapshot.record_name,
			}
		)
		return {
			"consent_id": consent.consent_id,
			"support_session": consent.support_session,
			"target_user": consent.target_user,
			"status": consent.status,
			"expires_in": max(1, int(capped_expiry - now_epoch)),
		}

	def revoke_consent(self, *, support_session: object = None) -> dict[str, object]:
		"""Withdraw target-user impersonation consent and terminate bound server sessions at once."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("Impersonation consent requires a direct user session.")
		actor = self._gateway.current_user()
		site_name = self._gateway.current_site()
		if not actor or actor in {"Guest", "Administrator"} or not site_name:
			self._gateway.deny("Impersonation consent requires a direct user session.")
			return {}

		now_epoch = self._now()
		candidates: list[ImpersonationConsent] = []
		if support_session not in (None, ""):
			cleaned_session_id = _clean_text(support_session, max_length=MAX_IDENTIFIER_LENGTH)
			if not cleaned_session_id:
				self._gateway.deny("No active impersonation consent was found.")
				return {}
			# The user can give one support session a second consent while a session still runs
			# under the first one. Revoking must end all of them.
			candidates.extend(
				consent
				for consent in self._consents.list_for_user(site_name, actor)
				if consent.support_session == cleaned_session_id
			)
			# Before the user index was a Redis set, two grants at the same moment could lose an entry.
			# Impersonation reads the pair, so the consent of the pair must be revoked too.
			paired = self._consents.get_for_pair(site_name, cleaned_session_id, actor)
			if paired is not None and all(paired.consent_id != consent.consent_id for consent in candidates):
				candidates.append(paired)
		else:
			candidates.extend(self._consents.list_for_user(site_name, actor))

		revoked_ids: list[str] = []
		terminated_sessions = 0
		unconfirmed = False
		for existing in candidates:
			updated = existing
			if existing.status != REVOKED_STATUS or existing.revoked_at is None:
				updated = replace(
					existing,
					status=REVOKED_STATUS,
					revoked_at=now_epoch,
					revoked_by=actor,
				)
				self._consents.update(updated, now=now_epoch)
			# Also for a consent that is already revoked: the earlier request can have failed halfway.
			terminated_sessions += self._end_sessions_of(updated.consent_id)
			# The cache client hides a failed write, so the stored consent is read back.
			stored = self._consents.get_by_id(updated.consent_id)
			if stored is None or stored.status != REVOKED_STATUS:
				unconfirmed = True
				continue
			revoked_ids.append(updated.consent_id)
			if self._consents.is_revoke_recorded(updated.consent_id):
				continue
			self._audit(
				{
					"event": "impersonation_consent_revoked",
					"consent_id": updated.consent_id,
					"support_session": updated.support_session,
					"target_user": actor,
					"revoked_at": updated.revoked_at,
					"reference_doctype": SUPPORT_SESSION_DOCTYPE,
					"reference_name": updated.support_session,
				}
			)
			self._gateway.persist_records()
			self._consents.mark_revoke_recorded(updated.consent_id)

		if unconfirmed:
			self._gateway.deny("The impersonation consent could not be revoked. Try again.")
			return {}
		if not revoked_ids:
			self._gateway.deny("No active impersonation consent was found.")
			return {}
		return {
			"status": REVOKED_STATUS,
			"target_user": actor,
			"revoked_consents": revoked_ids,
			"ended_sessions": terminated_sessions,
		}

	def _end_sessions_of(self, consent_id: str) -> int:
		"""End every session of one consent that still has a binding and return their number."""
		ended = 0
		for active_sid in self._gateway.list_impersonation_sids_for_consent(consent_id):
			if self._gateway.get_impersonation_binding(active_sid) is None:
				continue
			self._gateway.terminate_impersonated_session(active_sid, reason="Impersonation consent revoked")
			ended += 1
		return ended

	def impersonate(self, *, user: object, reason: object) -> dict[str, object]:
		"""Open a consent-bound impersonation session from an active scoped support session."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("The support session is not authorized.")
		caller = self._gateway.current_user()
		caller_sid = self._gateway.current_sid()
		site_name = self._gateway.current_site()
		support_account = self._gateway.configured_support_user()
		if (
			not caller
			or caller in {"Guest", "Administrator"}
			or not support_account
			or caller != support_account
			or not caller_sid
			or caller_sid == "Guest"
			or not site_name
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		if not self._gateway.user_enabled(caller):
			self._gateway.deny("The support session is not authorized.")
			return {}
		caller_roles = set(self._gateway.roles_of(caller))
		if PRIVILEGED_TARGET_ROLES & caller_roles or SUPPORT_SESSION_ROLE not in caller_roles:
			self._gateway.deny("The support session is not authorized.")
			return {}
		if not self._gateway.has_impersonate_permission(caller):
			self._gateway.deny("The support session is not authorized.")
			return {}

		now_epoch = self._now()
		support_binding = self._gateway.get_active_support_binding(caller_sid)
		if (
			support_binding is None
			or support_binding.site != site_name
			or support_binding.support_user != caller
			or now_epoch >= support_binding.ends_at
			or IMPERSONATE_SCOPE not in support_binding.scopes
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		press_reply = self._press_verifier(support_binding.session_key, site_name)
		if press_reply.get("consent") != support_binding.press_consent:
			self._gateway.deny("The support session is not authorized.")
			return {}
		press_remaining = press_reply.get("expires_in")
		if type(press_remaining) is not int or press_remaining <= 0:
			self._gateway.deny("The support session is not authorized.")
			return {}

		cleaned_reason = _clean_text(reason, max_length=MAX_REASON_LENGTH, allow_newlines=True)
		if not cleaned_reason:
			self._gateway.deny("Enter a valid reason for impersonation.")
			return {}

		checked_target = self._require_eligible_target_user(user)
		user_consent = self._consents.get_for_pair(
			site_name,
			support_binding.record_name,
			checked_target,
		)
		if user_consent is None or not user_consent.is_active_at(now_epoch):
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}

		effective_end = min(
			support_binding.ends_at,
			user_consent.expires_at,
			now_epoch + float(press_remaining),
		)
		if effective_end <= now_epoch:
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}

		new_sid = self._gateway.switch_to_impersonated_session(
			previous_sid=caller_sid,
			target_user=checked_target,
			support_user=caller,
			support_session=support_binding.record_name,
			operator_issuer=support_binding.operator_issuer,
			operator_subject=support_binding.operator_subject,
			keycloak_session_id=support_binding.keycloak_session_id,
			reason=cleaned_reason,
		)
		impersonation_binding = ActiveImpersonationBinding(
			sid=new_sid,
			site=site_name,
			support_session=support_binding.record_name,
			press_consent=support_binding.press_consent,
			consent_version=support_binding.consent_version,
			session_key=support_binding.session_key,
			user_consent_id=user_consent.consent_id,
			impersonated_by=caller,
			target_user=checked_target,
			operator_issuer=support_binding.operator_issuer,
			operator_subject=support_binding.operator_subject,
			keycloak_session_id=support_binding.keycloak_session_id,
			reason=cleaned_reason,
			started_at=now_epoch,
			ends_at=effective_end,
		)
		self._gateway.save_impersonation_binding(impersonation_binding)
		# A revoke during the switch looks for sessions before this binding exists. The binding is written
		# first and the consent is read again after it, so one of the two requests always sees the other.
		current_consent = self._consents.get_by_id(user_consent.consent_id)
		if current_consent is None or not current_consent.is_active_at(self._now()):
			# Recorded first, because ending the session commits the transaction.
			try:
				self._audit(
					{
						"event": "impersonation_closed_at_start",
						"support_session": support_binding.record_name,
						"consent": support_binding.press_consent,
						"consent_version": support_binding.consent_version,
						"user_consent": user_consent.consent_id,
						"operator_issuer": support_binding.operator_issuer,
						"operator_subject": support_binding.operator_subject,
						"keycloak_session_id": support_binding.keycloak_session_id,
						"impersonated_by": caller,
						"acting_as": checked_target,
						"reason": cleaned_reason,
						"reference_doctype": "User",
						"reference_name": checked_target,
					}
				)
			finally:
				self._gateway.terminate_impersonated_session(new_sid, reason="Impersonation consent revoked")
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}
		self._audit(
			{
				"event": "impersonation_started",
				"support_session": support_binding.record_name,
				"consent": support_binding.press_consent,
				"consent_version": support_binding.consent_version,
				"user_consent": user_consent.consent_id,
				"operator_issuer": support_binding.operator_issuer,
				"operator_subject": support_binding.operator_subject,
				"keycloak_session_id": support_binding.keycloak_session_id,
				"impersonated_by": caller,
				"acting_as": checked_target,
				"reason": cleaned_reason,
				"reference_doctype": "User",
				"reference_name": checked_target,
			}
		)
		return {
			"user": checked_target,
			"impersonated_by": caller,
			"support_session": support_binding.record_name,
			"expires_in": max(1, int(effective_end - now_epoch)),
		}

	def check_request(self) -> bool:
		"""Verify an active impersonation session on every request; return True when handled."""
		sid = self._gateway.current_sid()
		impersonator = self._gateway.current_impersonator()
		binding = self._gateway.get_impersonation_binding(sid)
		is_revoked_marker = (
			self._gateway.is_revoked_sid(sid)
			if hasattr(self._gateway, "is_revoked_sid")
			else False
		)
		if binding is None and impersonator is None and not is_revoked_marker:
			return False

		now_epoch = self._now()
		if is_revoked_marker or binding is None:
			if sid and sid != "Guest":
				self._gateway.terminate_impersonated_session(
					sid,
					reason="Impersonation consent revoked",
				)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if self._gateway.has_authorization_header() or self._gateway.is_forbidden_impersonated_request():
			self._gateway.deny("This operation is not permitted during impersonation.")
			return True

		site_name = self._gateway.current_site()
		active_user = self._gateway.current_user()
		support_account = self._gateway.configured_support_user()
		if (
			site_name != binding.site
			or active_user != binding.target_user
			or not support_account
			or binding.impersonated_by != support_account
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation session binding mismatch",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if now_epoch >= binding.ends_at:
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation consent expired",
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		# Re-check both target user eligibility (never System Manager) and support user roles.
		target_roles = set(self._gateway.roles_of(binding.target_user))
		caller_roles = set(self._gateway.roles_of(binding.impersonated_by))
		if (
			not self._gateway.user_enabled(binding.target_user)
			or PRIVILEGED_TARGET_ROLES & target_roles
			or not self._gateway.member_allowed_on_site(binding.target_user)
			or not self._gateway.user_enabled(binding.impersonated_by)
			or PRIVILEGED_TARGET_ROLES & caller_roles
			or SUPPORT_SESSION_ROLE not in caller_roles
			or not self._gateway.has_impersonate_permission(binding.impersonated_by)
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation role policy violated",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		user_consent = self._consents.get_by_id(binding.user_consent_id)
		if (
			user_consent is None
			or user_consent.site != site_name
			or user_consent.support_session != binding.support_session
			or user_consent.target_user != binding.target_user
			or not user_consent.is_active_at(now_epoch)
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation consent revoked",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		snapshot = self._gateway.get_support_session(binding.support_session)
		if snapshot is not None and (snapshot.ended or now_epoch >= snapshot.expires_at):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Support consent expired",
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		try:
			press_reply = self._press_verifier(binding.session_key, site_name)
			if press_reply.get("consent") != binding.press_consent:
				raise PermissionError("Consent mismatch")
			remaining = press_reply.get("expires_in")
			if type(remaining) is not int or remaining <= 0:
				raise PermissionError("Consent expired")
		except Exception as verification_err:
			revoked_err_name = type(verification_err).__name__
			is_revoked_press = revoked_err_name == "_ConsentRevokedError"
			self._gateway.terminate_impersonated_session(
				sid,
				reason=(
					"Support consent revoked"
					if is_revoked_press
					else "Support consent expired"
					if now_epoch >= binding.ends_at
					else "Support session verification failed"
				),
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if hasattr(self._gateway, "keep_support_sid"):
			self._gateway.keep_support_sid(sid)
		return True

	def _binding_for_write(self) -> ActiveImpersonationBinding | None:
		"""Return the open binding, or None in a normal session. Refuse when the session has ended."""
		sid = self._gateway.current_sid()
		binding = self._gateway.get_impersonation_binding(sid)
		if binding is None and self._gateway.current_impersonator() is None:
			sid = self._gateway.kept_support_sid() if hasattr(self._gateway, "kept_support_sid") else ""
			if not sid:
				return None
			binding = self._gateway.get_impersonation_binding(sid)
		if (
			binding is None
			or self._now() >= binding.ends_at
			or (hasattr(self._gateway, "is_revoked_sid") and self._gateway.is_revoked_sid(sid))
		):
			self._gateway.deny("The impersonation session has ended.")
		return binding

	def guard_write(self, document: Any, *, merge: bool = False, delete: bool = False) -> None:
		"""Refuse writes to identity, role, permission, credential and audit types during impersonation.

		A merge of two records is refused for every type. Frappe rewrites the links to the old record in SQL,
		also in `User Permission`, so no document event could protect those records.

		The session can add a log record, as every request does, also after it ended. It never changes or
		deletes one. A session that ended writes nothing else, and the refusal comes before the write.
		"""
		if _recording_impersonation_audit.get():
			return
		doctype_name = getattr(document, "doctype", None)
		is_log = isinstance(doctype_name, str) and doctype_name in INTERNAL_AUDIT_DOCTYPES
		read_insert_state = getattr(document, "is_new", None)
		is_restricted = isinstance(doctype_name, str) and doctype_name in RESTRICTED_WRITE_DOCTYPES
		if is_log and not is_restricted and not delete and (not callable(read_insert_state) or read_insert_state()):
			return
		if self._binding_for_write() is None:
			return
		if is_log or is_restricted:
			self._gateway.deny("This record type cannot be modified during impersonation.")
		if merge:
			self._gateway.deny("This operation is not permitted during impersonation.")

	def record_write(self, document: Any, *, action: str, previous_name: object = None) -> None:
		"""Record every application write during impersonation with the support session and operator.

		`previous_name` is the name before a rename. The other actions have no such detail.
		"""
		if _recording_impersonation_audit.get():
			return
		doctype_name = getattr(document, "doctype", None)
		if not isinstance(doctype_name, str) or not doctype_name or doctype_name in INTERNAL_AUDIT_DOCTYPES:
			return
		binding = self._binding_for_write()
		if binding is None:
			return
		record_name = str(getattr(document, "name", None) or "")
		rename_detail = {} if previous_name is None else {"previous_name": str(previous_name)}
		self._audit(
			{
				"event": "impersonated_write",
				"action": action,
				**rename_detail,
				"support_session": binding.support_session,
				"consent": binding.press_consent,
				"consent_version": binding.consent_version,
				"user_consent": binding.user_consent_id,
				"operator_issuer": binding.operator_issuer,
				"operator_subject": binding.operator_subject,
				"keycloak_session_id": binding.keycloak_session_id,
				"impersonated_by": binding.impersonated_by,
				"acting_as": binding.target_user,
				"reference_doctype": doctype_name,
				"reference_name": record_name,
			}
		)
