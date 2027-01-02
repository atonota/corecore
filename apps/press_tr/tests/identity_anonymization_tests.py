# SPDX-License-Identifier: AGPL-3.0
"""Account anonymization HTTP tests and linked record redaction checks."""

import hmac
import json
import time
from uuid import uuid4

import frappe
from identity_service_tests import ACCOUNT_ROUTE, ISSUER


class IdentityAnonymizationTests:
	def test_anonymize_user_preserves_linked_records_on_retry(self):
		from frappe.utils.password import set_encrypted_password

		subject = uuid4().hex
		email = f"{subject}@example.test"
		session = self.sign_in(subject, email, uuid4().hex)
		key, secret = uuid4().hex, uuid4().hex
		body = {"issuer": ISSUER, "subject": subject}
		frappe.init("press.localhost")
		frappe.connect()
		try:
			team = frappe.db.get_value("Team", {"user": email}, "name")
			self.assertTrue(team)
			invoice_name = f"anonymization-fixture-{subject}"
			# Persist a representative invoice without running Press billing hooks.
			frappe.get_doc({"doctype": "Invoice", "name": invoice_name, "team": team}).db_insert()
			frappe.db.set_value(
				"Invoice",
				invoice_name,
				{"owner": email, "modified_by": email, "customer_email": email},
				update_modified=False,
			)
			frappe.db.set_value("Team", team, {"billing_name": "Private", "phone_number": "5550100"})
			activity = frappe.get_doc(
				{
					"doctype": "Activity Log",
					"name": f"privacy-{subject}",
					"user": email,
					"full_name": "Private",
					"subject": "Private logged in",
					"ip_address": "198.18.0.1",
				}
			)
			activity.db_insert()
			activity_names = [activity.name]
			self.assertEqual(frappe.db.get_value("Invoice", invoice_name, "owner"), email)
			frappe.db.set_value("User", email, {"api_key": key, "phone": "5550100", "first_name": "Private"})
			set_encrypted_password("User", email, secret, "api_secret")
			contact = frappe.get_doc(
				{
					"doctype": "Contact",
					"user": email,
					"first_name": f"Private {subject}",
					"email_ids": [{"email_id": email, "is_primary": 1}],
					"phone_nos": [{"phone": "5550100", "is_primary_phone": 1}],
				}
			).insert(ignore_permissions=True)
			secondary = frappe.get_doc(
				{
					"doctype": "Contact",
					"first_name": f"Secondary {subject}",
					"email_ids": [
						{"email_id": f"secondary-{subject}@example.test", "is_primary": 1},
						{"email_id": email},
					],
				}
			).insert(ignore_permissions=True)
			address = frappe.get_doc(
				{
					"doctype": "Address",
					"address_title": f"Private {subject}",
					"address_type": "Billing",
					"address_line1": "Private street",
					"city": "Fixture city",
					"country": frappe.db.get_value("Country", {}, "name"),
					"links": [{"link_doctype": "Contact", "link_name": contact.name}],
				}
			).insert(ignore_permissions=True)
			for _iteration in range(125):
				row = frappe.get_doc(
					{
						"doctype": "Activity Log",
						"user": email,
						"full_name": "Private",
					}
				)
				row.db_insert()
				activity_names.append(row.name)
			frappe.db.set_value(
				"Activity Log",
				{"name": ["in", activity_names]},
				{"owner": email, "modified_by": email},
				update_modified=False,
			)
			frappe.db.set_value("Team", team, {"owner": email, "modified_by": email}, update_modified=False)
			self.assertEqual(
				frappe.db.count(
					"Activity Log", {"name": ["in", activity_names], "owner": email, "modified_by": email}
				),
				126,
			)
			from frappe.utils.file_manager import save_file

			profile_file = save_file(
				f"privacy-{subject}.txt", b"private fixture", "User", email, is_private=1
			)
			attachment_note = frappe.get_doc("User", email).add_comment("Attachment", profile_file.file_name)
			public_file = save_file(f"public-{subject}.txt", subject.encode(), None, None, is_private=0)
			frappe.db.set_value("File", public_file.name, "owner", email, update_modified=False)
			shared_file = save_file(
				f"shared-{subject}.txt", f"shared-{subject}".encode(), "Team", team, is_private=0
			)
			frappe.db.set_value("File", shared_file.name, "owner", email, update_modified=False)
			version = frappe.get_doc(
				{
					"doctype": "Version",
					"ref_doctype": "User",
					"docname": email,
					"data": json.dumps({"changed": [["first_name", "Private", "Other"]]}),
				}
			)
			version.db_insert()
			communication = frappe.get_doc(
				{
					"doctype": "Communication",
					"sender": "sender@example.test",
					"recipients": f"Private <{email}>, other@example.test",
					"cc": f"Private <{email}>",
					"bcc": f"other@example.test, {email}",
					"content": "Hello Private",
					"text_content": "Hello Private in plain text",
					"reference_doctype": "User",
					"reference_name": email,
				}
			)
			communication.db_insert()
			comment = frappe.get_doc(
				{
					"doctype": "Comment",
					"comment_type": "Comment",
					"reference_doctype": "User",
					"reference_name": email,
					"content": "Existing comment",
				}
			)
			comment.db_insert()
			queue = frappe.get_doc(
				{
					"doctype": "Email Queue",
					"message": f"To: {email}\n\nHello Private",
					"show_as_cc": f"Private <{email}>, other@example.test",
					"status": "Not Sent",
				}
			)
			queue.db_insert()
			recipient = queue.append("recipients", {"recipient": email})
			recipient.db_insert()
			other_queue = frappe.get_doc({"doctype": "Email Queue", "message": "Unrelated message"})
			other_queue.db_insert()
			other_queue.append("recipients", {"recipient": f"other-{email}"}).db_insert()
			frappe.db.commit()
		finally:
			frappe.destroy()

		self.assertEqual(self.call("anonymize_user", body, self.token(), session)[0], 403)
		for _iteration in range(2):
			started = time.monotonic()
			status, reply = self.call("anonymize_user", body, self.token())
			print(
				f"Account anonymization HTTP execution with 126 activity records: {time.monotonic() - started:.3f}s"
			)
			self.assertEqual(status, 200)
			self.assertEqual(reply["message"], {"anonymized": True, "found": True})

		self.assertEqual(self.exchange("GET", ACCOUNT_ROUTE, session)[0], 403)
		self.assertIn(
			self.exchange("GET", ACCOUNT_ROUTE, {"Authorization": f"token {key}:{secret}"})[0], {401, 403}
		)
		self.sign_in(subject, email, uuid4().hex, expected_status=403)
		frappe.init("press.localhost")
		frappe.connect()
		try:
			self.assertFalse(frappe.db.exists("PTR Identity Link", body))
			self.assertFalse(frappe.db.get_value("Team", team, "enabled"))
			self.assertEqual(
				frappe.db.get_value("Team", team, ["billing_name", "phone_number"]), (None, None)
			)
			self.assertEqual(
				frappe.db.get_value("Activity Log", activity.name, ["full_name", "subject", "ip_address"]),
				("Deleted", "Account activity", None),
			)
			user = frappe.db.get_value("Team", team, "user")
			self.assertNotEqual(user, email)
			self.assertTrue(user.endswith("@invalid.example"))
			secret_key = frappe.conf.press_anonymization_hmac_key or frappe.conf.encryption_key
			expected_digest = hmac.new(
				secret_key.encode(), json.dumps([ISSUER, subject], separators=(",", ":")).encode(), "sha256"
			).hexdigest()
			self.assertEqual(
				frappe.db.get_value("PTR Identity Link", {"user": user}, "subject"), expected_digest
			)
			self.assertEqual(frappe.db.get_value("Team", team, "user"), user)
			self.assertEqual(
				frappe.db.get_value(
					"Invoice", invoice_name, ["team", "owner", "modified_by", "customer_email"]
				),
				(team, email, email, email),
			)
			with self.subTest(finding="E-1"):
				for doctype, name in (("Team", team), ("Activity Log", activity.name)):
					with self.subTest(doctype=doctype):
						self.assertEqual(
							frappe.db.get_value(doctype, name, ["owner", "modified_by"]), (user, user)
						)
				self.assertEqual(
					frappe.db.count(
						"Activity Log", {"name": ["in", activity_names], "owner": user, "modified_by": user}
					),
					126,
				)
			with self.subTest(finding="K-1"):
				for doctype, name in (("Comment", comment.name), ("Communication", communication.name)):
					self.assertEqual(frappe.db.get_value(doctype, name, "reference_name"), user)
					self.assertFalse(
						frappe.db.exists(doctype, {"reference_doctype": "User", "reference_name": email})
					)
			with self.subTest(finding="K-2"):
				self.assertFalse(frappe.db.exists("File", public_file.name))
				self.assertFalse(public_file.exists_on_disk())
				self.assertTrue(frappe.db.exists("File", shared_file.name))
				self.assertTrue(shared_file.exists_on_disk())
			with self.subTest(finding="K-2 retained file data"):
				self.assertFalse(
					frappe.db.exists(
						"Deleted Document",
						{
							"deleted_doctype": "File",
							"deleted_name": ["in", [profile_file.name, public_file.name]],
						},
					)
				)
				self.assertFalse(frappe.db.exists("Comment", attachment_note.name))
			with self.subTest(finding="Email queue redaction"):
				self.assertFalse(frappe.db.get_value("Email Queue", queue.name, "message"))
				self.assertEqual(
					frappe.db.get_value("Email Queue", queue.name, ["show_as_cc", "status"]),
					(f"{user}, other@example.test", "Error"),
				)
				self.assertEqual(
					frappe.db.get_value("Email Queue Recipient", recipient.name, "recipient"), user
				)
				self.assertEqual(
					frappe.db.get_value("Email Queue", other_queue.name, "message"), "Unrelated message"
				)
			with self.subTest(finding="Communication redaction"):
				self.assertEqual(
					frappe.db.get_value(
						"Communication", communication.name, ["cc", "bcc", "content", "text_content"]
					),
					(user, f"other@example.test, {user}", None, None),
				)
			self.assertFalse(frappe.db.exists("User", email))
			doc = frappe.get_doc("User", user)
			self.assertEqual(doc.email, user)
			self.assertEqual(doc.first_name, "Deleted")
			self.assertFalse(doc.phone)
			self.assertFalse(doc.enabled)
			self.assertFalse(doc.api_key)
			self.assertFalse(frappe.db.exists("Contact", contact.name))
			self.assertFalse(frappe.db.exists("Contact", secondary.name))
			self.assertFalse(frappe.db.exists("Address", address.name))
			self.assertFalse(frappe.db.exists("File", profile_file.name))
			self.assertFalse(frappe.db.exists("Version", version.name))
			self.assertEqual(
				frappe.db.get_value("Communication", communication.name, "recipients"),
				f"{user}, other@example.test",
			)
			contacts = frappe.get_all("Contact", filters={"user": user}, pluck="name")
			self.assertTrue(contacts)
			for name in contacts:
				profile = frappe.get_doc("Contact", name)
				self.assertEqual(profile.first_name, "Deleted")
				self.assertFalse(profile.email_ids)
				self.assertFalse(profile.phone_nos)
			self.assertFalse(
				frappe.db.exists(
					"__Auth", {"doctype": "User", "fieldname": "api_secret", "name": ("in", [email, user])}
				)
			)
		finally:
			frappe.destroy()

	def test_anonymize_unknown_identity_is_a_noop(self):
		body = {"issuer": ISSUER, "subject": uuid4().hex}
		self.assertEqual(
			self.call("anonymize_user", body, self.token()),
			(200, {"message": {"anonymized": True, "found": False}}),
		)

	def test_anonymize_requires_identity_sync_token(self):
		body = {"issuer": ISSUER, "subject": uuid4().hex}
		for token in (
			None,
			self.token(authorized_party="press-service"),
			self.token(audience="site-tenant1"),
			self.token(exp=int(time.time()) - 300),
		):
			with self.subTest(token_present=token is not None):
				self.assertEqual(self.call("anonymize_user", body, token)[0], 403)

	def test_anonymize_rejects_extra_fields(self):
		body = {"issuer": ISSUER, "subject": uuid4().hex, "extra": True}
		self.assertEqual(self.call("anonymize_user", body, self.token())[0], 403)
