# SPDX-License-Identifier: MIT
"""CC-P346 sync clients: connect `identity-sync` and `atonota-login` to the trial site."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import sys

from platform_core.tests.cc_p346_trial_site import ATONOTA_LOGIN_ROOT, ISSUER, AttrDict, CCP346TrialSite


class DirectSyncTenantClient:
	"""Connects `identity_sync.Processor` directly to the Frappe tenant site's service endpoints."""

	def __init__(self, site: CCP346TrialSite, default_role_profiles: list[str] | None = None) -> None:
		self._site = site
		self._default_role_profiles = default_role_profiles

	@contextlib.contextmanager
	def _as_identity_sync_service(self, form_fields: dict[str, object]):
		frappe_mod = self._site.frappe
		previous_user = frappe_mod.local.session.user
		previous_claims = getattr(frappe_mod.local, "identity_service_claims", None)
		previous_form = frappe_mod.form_dict
		frappe_mod.local.session.user = "Administrator"
		frappe_mod.local.identity_service_claims = {"azp": "identity-sync", "iss": ISSUER}
		frappe_mod.form_dict = AttrDict(form_fields)
		try:
			yield
		finally:
			frappe_mod.local.session.user = previous_user
			frappe_mod.local.identity_service_claims = previous_claims
			frappe_mod.form_dict = previous_form

	def provision(self, action) -> None:
		profiles = self._default_role_profiles
		payload = {
			"issuer": action.issuer,
			"subject": action.subject,
			"email": action.email,
			"email_verified": action.email_verified,
			"first_name": action.first_name,
			"last_name": action.last_name,
			"enabled": action.enabled,
			"role_profiles": profiles,
		}
		with self._as_identity_sync_service(payload):
			self._site.identity_endpoints.provision(**payload)

	def set_enabled(self, action) -> None:
		payload = {"issuer": action.issuer, "subject": action.subject, "enabled": action.enabled}
		with self._as_identity_sync_service(payload):
			try:
				self._site.identity_endpoints.set_enabled(**payload)
			except Exception as exc:
				if not action.enabled and exc.__class__.__name__ == "IdentityNotFound":
					return
				raise

	def change_email(self, action) -> None:
		payload = {"issuer": action.issuer, "subject": action.subject, "new_email": action.new_email}
		with self._as_identity_sync_service(payload):
			try:
				self._site.identity_endpoints.change_email(**payload)
			except Exception as exc:
				if exc.__class__.__name__ == "IdentityNotFound":
					return
				raise

	def revoke_user_installations(self, action) -> None:
		return None

	def anonymize_user(self, action) -> bool:
		return False


class NoOpPressClient:
	def ensure_team(self, action) -> str:
		return f"team-{action.organization_id}"

	def remove_team_member(self, action) -> None:
		return None

	def anonymize_user(self, action) -> None:
		return None


def _load_atonota_login_cli():
	if str(ATONOTA_LOGIN_ROOT) not in sys.path:
		sys.path.insert(0, str(ATONOTA_LOGIN_ROOT))
	cli_path = ATONOTA_LOGIN_ROOT / "bin" / "atonota-login"
	loader = importlib.machinery.SourceFileLoader("atonota_login_cli_cc_p346", str(cli_path))
	spec = importlib.util.spec_from_loader("atonota_login_cli_cc_p346", loader)
	module = importlib.util.module_from_spec(spec)
	loader.exec_module(module)
	return module
