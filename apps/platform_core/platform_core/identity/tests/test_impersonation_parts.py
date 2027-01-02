# SPDX-License-Identifier: MIT
"""CC-P497: `impersonation.py` is split by responsibility, and its callers see no change.

The tests read only the source files. They use no site, no network and no production data.
"""

from pathlib import Path
import re
import unittest

from platform_core.identity import impersonation, impersonation_model, impersonation_service

IDENTITY = Path(__file__).resolve().parents[1]
LINE_LIMIT = 999
# Every module-level name that `impersonation.py` defined before the split (CC-P497 baseline).
NAMES_BEFORE_SPLIT = frozenset(
	{
		"ACTIVE_STATUS",
		"BINDING_SID_PREFIX",
		"CONSENT_KEY_PREFIX",
		"CONSENT_PAIR_PREFIX",
		"CONSENT_SIDS_PREFIX",
		"CONSENT_SIDS_SET_PREFIX",
		"CONSENT_USER_PREFIX",
		"CONSENT_USER_SET_PREFIX",
		"DEFAULT_CONSENT_SECONDS",
		"FORBIDDEN_IMPERSONATED_METHODS",
		"IMPERSONATE_SCOPE",
		"IMPERSONATION_CACHE_PREFIX",
		"INTERNAL_AUDIT_DOCTYPES",
		"MAX_CONSENT_SECONDS",
		"MAX_IDENTIFIER_LENGTH",
		"MAX_REASON_LENGTH",
		"PRIVILEGED_TARGET_ROLES",
		"RESTRICTED_WRITE_DOCTYPES",
		"REVOKE_RECORDED_PREFIX",
		"REVOKED_SID_PREFIX",
		"REVOKED_STATUS",
		"REVOKED_TOMBSTONE_SECONDS",
		"SUPPORT_SESSION_DOCTYPE",
		"SUPPORT_SESSION_ROLE",
		"TRANSLATION_CONTEXT",
		"ActiveImpersonationBinding",
		"ActiveSupportBinding",
		"FrappeImpersonationAuditRecorder",
		"FrappeImpersonationConsentStore",
		"FrappeImpersonationSessionGateway",
		"ImpersonationConsent",
		"ImpersonationConsentStore",
		"ImpersonationSessionGateway",
		"InMemoryImpersonationConsentStore",
		"SupportImpersonationService",
		"SupportSessionSnapshot",
		"_add_index_entry",
		"_clean_text",
		"_finite_timestamp",
		"_index_entries",
		"_press_check_session",
		"_recording_impersonation_audit",
		"_resolve_change_action",
		"audit_impersonated_delete",
		"audit_impersonated_rename",
		"audit_impersonated_write",
		"default_impersonation_service",
		"guard_impersonated_write",
		"normalize_scope_tokens",
	}
)


class ImpersonationPartsTests(unittest.TestCase):
	def test_every_part_stays_under_the_line_limit(self) -> None:
		parts = sorted(IDENTITY.glob("impersonation*.py"))
		self.assertEqual(
			[part.name for part in parts],
			["impersonation.py", "impersonation_model.py", "impersonation_service.py"],
		)
		for part in parts:
			with self.subTest(part=part.name):
				self.assertLessEqual(part.read_text(encoding="utf-8").count("\n"), LINE_LIMIT)

	def test_the_old_module_keeps_every_name(self) -> None:
		self.assertEqual(NAMES_BEFORE_SPLIT - set(vars(impersonation)), set())

	def test_moved_names_are_the_same_objects(self) -> None:
		for name in NAMES_BEFORE_SPLIT:
			for part in (impersonation_model, impersonation_service):
				if hasattr(part, name):
					with self.subTest(name=name, part=part.__name__):
						self.assertIs(getattr(impersonation, name), getattr(part, name))
		# The write guard and the gateway must share one flag, or audit writes would be refused.
		self.assertIs(
			impersonation._recording_impersonation_audit, impersonation_service._recording_impersonation_audit
		)

	def test_hook_paths_still_resolve(self) -> None:
		hooks = (IDENTITY.parent / "hooks.py").read_text(encoding="utf-8")
		paths = set(re.findall(r'"platform_core\.identity\.impersonation\.(\w+)"', hooks))
		self.assertTrue(paths)
		for name in paths:
			with self.subTest(name=name):
				self.assertTrue(callable(getattr(impersonation, name)))


if __name__ == "__main__":
	unittest.main()
