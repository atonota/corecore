# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `platform_core.api.support` (CC-P234)."""

from __future__ import annotations

import base64
import unittest
from datetime import timedelta
from uuid import uuid4

from platform_core.tests.test_cc_p233 import open_cc_p233_trial
from platform_core.tests.test_cc_p234 import open_cc_p234_trial
from platform_core.tests.test_cc_p315 import open_cc_p315_trial
from platform_core.tests.test_cc_p385 import CUSTOMER, open_cc_p385_trial
from platform_core.tests.test_cc_p386 import TestCcP386SlaEscalation, open_cc_p386_trial


class TestSupportEndpointAccess(unittest.TestCase):
	"""Verify guest denial, foreign company/site denial and revoked membership refusal."""

	def test_create_ticket_guest_denied(self):
		with open_cc_p315_trial(site_name="cc-p315-auth-a.example.test") as trial:
			body = {"subject": "Misafir kaydi", "description": "Acilmamali"}
			trial.switch_request(user="Guest", idempotency_key=str(uuid4()), payload=body)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.create_ticket(**body)
			self.assertEqual(trial.helpdesk.tickets, {})

	def test_create_ticket_foreign_data_denied(self):
		with open_cc_p315_trial(site_name="cc-p315-auth-b.example.test") as trial:
			body = {"subject": "Baska sirket uyeligi", "description": "Yetkisiz kullanici"}
			trial.creatable_users.add("outsider@other.example.test")
			trial.switch_request(
				user="outsider@other.example.test",
				idempotency_key=str(uuid4()),
				payload=body,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.create_ticket(**body)
			self.assertEqual(trial.helpdesk.tickets, {})

	def refuse_reading(self, reader: str) -> None:
		"""A customer opens a ticket, then `reader` asks for it and gets a permission error."""
		with open_cc_p385_trial() as trial:
			body = {"subject": "Fatura sorusu", "description": "Yalniz musteri okur"}
			trial.switch_request(user=CUSTOMER, idempotency_key=str(uuid4()), payload=body)
			ticket = trial.support_api.create_ticket(**body)["name"]
			trial.switch_request(user=reader, idempotency_key=None, payload={"ticket": ticket})
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.get_ticket(ticket=ticket)

	def refuse_listing(self, reader: str) -> None:
		"""A customer opens a ticket, then `reader` lists tickets and gets a permission error."""
		with open_cc_p233_trial() as trial:
			body = {"subject": "Fatura sorusu", "description": "Yalniz musteri listeler"}
			trial.switch_request(user=CUSTOMER, idempotency_key=str(uuid4()), payload=body)
			trial.support_api.create_ticket(**body)
			trial.switch_request(user=reader, idempotency_key=None, payload={})
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.list_tickets()

	def test_list_tickets_guest_denied(self):
		self.refuse_listing("Guest")

	def test_list_tickets_foreign_data_denied(self):
		self.refuse_listing("outsider@other.example.test")

	def test_get_ticket_guest_denied(self):
		self.refuse_reading("Guest")

	def test_get_ticket_foreign_data_denied(self):
		self.refuse_reading("outsider@other.example.test")

	def test_add_reply_guest_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-a.test") as trial:
			trial.helpdesk.seed_ticket(
				name="HD-401",
				company=trial.company_id,
				site=trial.site_name,
				subject="Ornek kayit",
				description="Aciklama",
			)
			body = {"ticket": "HD-401", "message": "Misafir yaniti"}
			trial.switch_request(user="Guest", idempotency_key=str(uuid4()), payload=body)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.add_reply(**body)
			self.assertEqual(trial.helpdesk.replies, [])

	def test_add_reply_foreign_data_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-b.test") as trial:
			trial.helpdesk.seed_ticket(
				name="HD-402",
				company="org-foreign-company",
				site="foreign.example.test",
				subject="Yabanci kayit",
				description="Baska sirket",
			)
			body = {"ticket": "HD-402", "message": "Yabanci kayda yanit"}
			trial.switch_request(
				user="deniz@cc-p234.example.test",
				idempotency_key=str(uuid4()),
				payload=body,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.add_reply(**body)
			self.assertEqual(trial.helpdesk.replies, [])

	def test_upload_attachment_chunk_guest_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-c.test") as trial:
			trial.helpdesk.seed_ticket(
				name="HD-403",
				company=trial.company_id,
				site=trial.site_name,
				subject="Ornek kayit",
				description="Aciklama",
			)
			body = {
				"ticket": "HD-403",
				"file_name": "not.txt",
				"content": base64.b64encode(b"ornek").decode("ascii"),
			}
			trial.switch_request(user="Guest", idempotency_key=str(uuid4()), payload=body)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.upload_attachment_chunk(**body)
			self.assertEqual(trial.helpdesk.files, {})

	def test_upload_attachment_chunk_foreign_data_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-d.test") as trial:
			trial.helpdesk.seed_ticket(
				name="HD-404",
				company="org-foreign-company",
				site=trial.site_name,
				subject="Yabanci kayit",
				description="Baska sirket",
			)
			body = {
				"ticket": "HD-404",
				"file_name": "not.txt",
				"content": base64.b64encode(b"ornek").decode("ascii"),
			}
			trial.switch_request(
				user="deniz@cc-p234.example.test",
				idempotency_key=str(uuid4()),
				payload=body,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.upload_attachment_chunk(**body)
			self.assertEqual(trial.helpdesk.files, {})

	def test_update_ticket_guest_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-e.test") as trial:
			seeded = trial.helpdesk.seed_ticket(
				name="HD-405",
				company=trial.company_id,
				site=trial.site_name,
				subject="Ornek kayit",
				description="Aciklama",
			)
			body = {"ticket": "HD-405", "version": seeded.modified, "subject": "Misafir degisikligi"}
			trial.switch_request(user="Guest", payload=body)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.update_ticket(**body)
			self.assertEqual(seeded.subject, "Ornek kayit")

	def test_update_ticket_foreign_data_denied(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-f.test") as trial:
			seeded = trial.helpdesk.seed_ticket(
				name="HD-406",
				company="org-foreign-company",
				site=trial.site_name,
				subject="Yabanci baslik",
				description="Baska sirket",
			)
			body = {"ticket": "HD-406", "version": "stale-version", "subject": "Yetkisiz degisiklik"}
			trial.switch_request(user="deniz@cc-p234.example.test", payload=body)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.update_ticket(**body)
			self.assertNotIn("conflict", trial.response_container)
			self.assertEqual(seeded.subject, "Yabanci baslik")

	def refuse_escalation(self, caller: str, caller_roles: list[str]) -> None:
		"""A ticket is past its SLA time, then `caller` starts the check and gets a permission error."""
		with open_cc_p386_trial() as trial:
			TestCcP386SlaEscalation().open_ticket_with_sla(trial)
			trial.clock.set_moment(trial.clock.now() + timedelta(days=1))
			trial.escalation_roles[caller] = caller_roles
			trial.switch_request(user=caller, payload={})
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.escalate_overdue_tickets()
			self.assertEqual(trial.frappe_records.todos, [])
			self.assertEqual(trial.frappe_records.notifications, [])

	def test_escalate_overdue_tickets_guest_denied(self):
		self.refuse_escalation("Guest", [])

	def test_escalate_overdue_tickets_foreign_data_denied(self):
		# A user of another company has no role here. A role without Helpdesk ticket write access is not enough.
		self.refuse_escalation("outsider@other.example.test", [])
		self.refuse_escalation("outsider@other.example.test", ["Agent Manager"])

	def test_revoked_membership_is_refused_on_replay(self):
		with open_cc_p234_trial(site_name="cc-p234-auth-g.test") as trial:
			trial.helpdesk.seed_ticket(
				name="HD-407",
				company=trial.company_id,
				site=trial.site_name,
				subject="Uyelik kaydi",
				description="Aciklama",
			)
			replay_key = str(uuid4())
			body = {"ticket": "HD-407", "message": "Ilk yanit"}
			trial.switch_request(
				user="deniz@cc-p234.example.test",
				idempotency_key=replay_key,
				payload=body,
			)
			trial.support_api.add_reply(**body)
			self.assertEqual(len(trial.helpdesk.replies), 1)

			trial.active_memberships.clear()
			trial.switch_request(
				user="deniz@cc-p234.example.test",
				idempotency_key=replay_key,
				payload=body,
			)
			with self.assertRaises(trial.frappe_runtime.PermissionError):
				trial.support_api.add_reply(**body)


if __name__ == "__main__":
	unittest.main()
