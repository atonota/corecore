# SPDX-License-Identifier: MIT
"""CC-P495 acceptance tests: `customer_support.py` is split by responsibility.

- CC-P495-A: `customer_support.py` and each of its parts stay within the 999-line limit, and the
  old file-length exception is gone.
- CC-P495-B: Every public name of the old module is still reachable from `customer_support`, and
  the support endpoints keep working on the isolated "cc-p385" trial site. A user of another
  company and a user without the ticket permission are still refused.
"""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests import test_cc_p234 as support_harness
from platform_core.tests.test_cc_p385 import CUSTOMER, open_cc_p385_trial

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[4]
LINE_LIMIT = 999
SUPPORT_PARTS = ("support_queue_config", "support_records", "support_adapters")
OTHER_COMPANY = "org-cc-p495-other"

# Every public name the module defined before the split.
PUBLIC_NAMES = """
TICKET_DOCTYPE HELPDESK_APP COMMUNICATION_DOCTYPE FILE_DOCTYPE TRANSLATION_CONTEXT MAX_TICKET_ID_LENGTH
MAX_SUBJECT_LENGTH MAX_MESSAGE_LENGTH MAX_ATTACHMENTS_PER_REPLY MAX_TICKET_MESSAGES
DEFAULT_TICKET_PAGE_LENGTH MAX_TICKET_PAGE_LENGTH CUSTOMER_EDITABLE_STATUSES FILE_KEY_SUBFOLDER
DEFAULT_CUSTOMER_LANGUAGE DEFAULT_CUSTOMER_TIME_ZONE FALLBACK_OPEN_LANGUAGES SUPPORT_QUEUES_FILENAME
DEFAULT_SUPPORT_QUEUES_FILE LOCALES_CONTRACT_FILENAME ALLOWED_CREATE_FIELDS WEEKDAY_NAMES
QUEUE_IDENTIFIER_PATTERN LANGUAGE_TAG_PATTERN TIME_ZONE_PATTERN CLOCK_HHMM_PATTERN
TOP_LEVEL_QUEUE_CONFIG_KEYS QUEUE_RULE_KEYS SupportQueueConfigError DuplicateSupportQueueKeyError
normalize_language_tag is_valid_time_zone CustomerLocaleProfile SupportQueueRule SupportQueueConfig
QueueRoutingDecision check_support_queue_config load_support_queue_config read_support_queue_config_file
SupportUnavailableError require_helpdesk_installed TenantSupportScope SupportTicketRecord
TicketReplyRecord SupportMessageRecord SupportScopeGateway CustomerLocaleReader OpenLanguageDirectory
SupportQueueConfigSource SupportClock HelpdeskTicketGateway ChunkUploadKeyStore FrappeSupportScopeGateway
FrappeCustomerLocaleReader ContractOpenLanguageDirectory FileSupportQueueConfigLoader SystemSupportClock
SupportQueueRouter SupportUploadAccessGateway DirectoryChunkUploadKeyStore FrappeHelpdeskTicketGateway
CustomerSupportService default_customer_support_service site_membership
""".split()


def _line_count(path: Path) -> int:
	content = path.read_bytes()
	return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


class TestCcP495CustomerSupportSplit(unittest.TestCase):
	"""Verify CC-P495-A and CC-P495-B."""

	def test_cc_p495_a_support_module_and_parts_stay_within_the_line_limit(self):
		for name in ("customer_support", *SUPPORT_PARTS):
			with self.subTest(module=name):
				self.assertLessEqual(_line_count(PACKAGE_ROOT / f"{name}.py"), LINE_LIMIT)
		baseline = json.loads(
			(REPO_ROOT / "dev" / "ai_readiness" / "file_length_baseline.json").read_text(encoding="utf-8")
		)
		self.assertNotIn("customer_support.py", json.dumps(baseline))

	def test_cc_p495_b_public_names_and_support_endpoints_stay_the_same(self):
		customer_support = support_harness.customer_support
		missing = [name for name in PUBLIC_NAMES if not hasattr(customer_support, name)]
		self.assertEqual(missing, [])
		# The service and its factory stay in the module that `api/support.py` calls.
		self.assertEqual(customer_support.CustomerSupportService.__module__, customer_support.__name__)
		owners = {getattr(customer_support, name).__module__ for name in ("SupportQueueRouter", "TenantSupportScope")}
		self.assertEqual(owners, {"platform_core.support_adapters", "platform_core.support_records"})

		with open_cc_p385_trial() as trial:
			body = {"subject": "Fatura PDF acilmiyor", "description": "Aralik faturasi bos sayfa gosteriyor."}
			trial.switch_request(
				user=CUSTOMER,
				moment=datetime(2026, 12, 28, 8, 30, tzinfo=UTC),
				idempotency_key=str(uuid4()),
				payload=body,
			)
			created = trial.support_api.create_ticket(**body)
			ticket = trial.helpdesk_records.tickets[created["name"]]
			self.assertEqual(ticket.custom_platform_company, trial.company_id)

			trial.switch_request(user=CUSTOMER, payload={"ticket": created["name"]})
			shown = trial.support_api.get_ticket(ticket=created["name"])
			self.assertEqual((shown["name"], shown["subject"]), (created["name"], body["subject"]))

			permission_error = trial.frappe_runtime.PermissionError
			membership = trial.customer_support_mod.site_membership
			# A member of another company cannot read the ticket on this site.
			with (
				patch.object(membership, "site_organization", lambda: OTHER_COMPANY),
				patch.object(membership, "active_membership", lambda account, organization: False),
				self.assertRaises(permission_error),
			):
				trial.support_api.get_ticket(ticket=created["name"])
			# A user without the ticket permission cannot read it either.
			with (
				patch.object(trial.frappe_runtime, "has_permission", lambda *args, **kwargs: False),
				self.assertRaises(permission_error),
			):
				trial.support_api.get_ticket(ticket=created["name"])


if __name__ == "__main__":
	unittest.main()
