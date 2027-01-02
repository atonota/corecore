# SPDX-License-Identifier: MIT
"""Tests of the e-mail, contact and address rows that `anonymize_user` changes (O-27)."""

import frappe

from platform_core.identity.tests import anonymization_cases as cases
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.anonymization_cases import DELETED, NAMESAKE


class TestAnonymizeUserContacts(cases.AnonymizationTestCase):
	def test_communication_redacts_only_the_deleted_sender(self):
		body = "<p>Shared name and personal signature</p>"
		phone = "+90 000 000 00 01"
		names = {}
		for sender, recipient in ((DELETED, NAMESAKE), (NAMESAKE, DELETED)):
			message = frappe.get_doc(
				{
					"doctype": "Communication",
					"communication_type": "Communication",
					"sent_or_received": "Sent",
					"subject": "Sender privacy fixture",
					"sender": sender,
					"recipients": recipient,
					"sender_full_name": frappe.db.get_value("User", DELETED, "full_name"),
					"content": body,
					"phone_no": phone,
				}
			).insert()
			names[sender] = message.name
			self.addCleanup(frappe.delete_doc, "Communication", message.name, force=True)
		h.refresh()
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		fields = ["content", "phone_no"]
		with self.subTest(sender="namesake"):
			self.assertEqual(frappe.db.get_value("Communication", names[NAMESAKE], fields), (body, phone))
		with self.subTest(sender="deleted"):
			content, phone_no = frappe.db.get_value("Communication", names[DELETED], fields)
			self.assertEqual(content, "[REDACTED]")
			self.assertFalse(phone_no)

	def test_namesake_sender_and_direct_user_address(self):
		message = frappe.get_doc(
			{
				"doctype": "Communication",
				"subject": "Fixture",
				"sender": NAMESAKE,
				"sender_full_name": frappe.db.get_value("User", DELETED, "full_name"),
				"recipients": DELETED,
				"communication_type": "Communication",
				"sent_or_received": "Received",
			}
		).insert()
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": "Private fixture",
				"address_type": "Office",
				"address_line1": "Private street",
				"city": "Fixture city",
				"country": self.address_country,
				"links": [{"link_doctype": "User", "link_name": DELETED}],
			}
		).insert()
		self.addCleanup(frappe.delete_doc, "Communication", message.name, force=True)
		self.addCleanup(frappe.delete_doc, "Address", address.name, force=True)
		h.refresh()
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertEqual(
			frappe.db.get_value("Communication", message.name, "sender_full_name"), message.sender_full_name
		)
		self.assertNotEqual(frappe.db.get_value("Address", address.name, "address_line1"), "Private street")

	def test_only_the_exact_address_changes_in_e_mail_fields(self):
		similar = f"x.{DELETED}, {DELETED}.ornek"
		communication = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"subject": "Ornek konu",
				"sender": NAMESAKE,
				"recipients": f"{similar}, {DELETED}",
				"content": "Ornek ileti",
			}
		).insert(ignore_permissions=True)
		other = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"subject": "Benzer adres",
				"sender": NAMESAKE,
				"recipients": similar,
				"content": "Ornek ileti",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(frappe.db.delete, "Communication", {"name": ("in", [communication.name, other.name])})
		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:300])
		anon = response.json["message"]["user"]
		h.refresh()
		recipients = [
			a.strip()
			for a in frappe.db.get_value("Communication", communication.name, "recipients").split(",")
		]
		self.assertEqual(recipients, [f"x.{DELETED}", f"{DELETED}.ornek", anon])
		self.assertEqual(frappe.db.get_value("Communication", other.name, "recipients"), similar)

	def test_shared_contact_and_address_keep_the_other_persons_data(self):
		# Deletion rule: in shared records only the deleted person's own fields are anonymized.
		shared = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Ortak",
				"last_name": "Kayit",
				"email_ids": [
					{"email_id": DELETED, "is_primary": 1},
					{"email_id": NAMESAKE, "is_primary": 0},
				],
				"phone_nos": [{"phone": "+90 000 000 00 01", "is_primary_phone": 1}],
			}
		).insert(ignore_permissions=True)
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": "Ortak Is Adresi",
				"address_type": "Office",
				"address_line1": "Ornek Cadde 1",
				"city": "Ornekkent",
				"country": self.address_country,
				"email_id": DELETED,
				"links": [{"link_doctype": "Contact", "link_name": shared.name}],
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(
			frappe.delete_doc,
			"Address",
			address.name,
			force=True,
			ignore_permissions=True,
			ignore_missing=True,
		)
		self.addCleanup(
			frappe.delete_doc,
			"Contact",
			shared.name,
			force=True,
			ignore_permissions=True,
			ignore_missing=True,
		)
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		contact = frappe.get_doc("Contact", shared.name)
		self.assertEqual((contact.first_name, contact.last_name), ("Ortak", "Kayit"))
		self.assertEqual([row.email_id for row in contact.email_ids], [NAMESAKE])
		self.assertEqual([row.phone for row in contact.phone_nos], ["+90 000 000 00 01"])
		kept = frappe.db.get_value(
			"Address", address.name, ["address_title", "address_line1", "city", "email_id"], as_dict=True
		)
		self.assertEqual(
			(kept.address_title, kept.address_line1, kept.city),
			("Ortak Is Adresi", "Ornek Cadde 1", "Ornekkent"),
		)
		self.assertNotEqual(kept.email_id, DELETED)

	def test_address_with_an_apostrophe_is_another_persons_address(self):
		other = f"ekip'{DELETED}"
		communication = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"subject": "Kesme isareti",
				"sender": NAMESAKE,
				"recipients": f"{other}, {DELETED}",
				"cc": other,
				"content": f"Yaz: {other}",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Communication", communication.name, "owner", DELETED, update_modified=False)
		frappe.db.commit()
		self.addCleanup(frappe.db.delete, "Communication", {"name": communication.name})
		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:300])
		anon = response.json["message"]["user"]
		h.refresh()
		row = frappe.db.get_value(
			"Communication", communication.name, ["recipients", "cc", "content"], as_dict=True
		)
		self.assertEqual([a.strip() for a in row.recipients.split(",")], [other, anon])
		self.assertEqual(row.cc, other)
		self.assertIn(other, row.content)

	def test_contact_linked_to_a_business_record_is_shared(self):
		# Merge review 3: one e-mail does not prove the record is the person's. A Contact linked to a
		# business record is shared: only the person's e-mail goes, the company phone and file stay.
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Sirket",
				"last_name": "Iletisim",
				"email_ids": [{"email_id": DELETED, "is_primary": 1}],
				"phone_nos": [{"phone": "+90 000 000 00 02", "is_primary_phone": 1}],
				"links": [{"link_doctype": "ToDo", "link_name": self.todo.name}],
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.addCleanup(
			frappe.delete_doc,
			"Contact",
			contact.name,
			force=True,
			ignore_permissions=True,
			ignore_missing=True,
		)
		attached = self._file("sirket.txt", "Contact", contact.name)
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		kept = frappe.get_doc("Contact", contact.name)
		self.assertEqual((kept.first_name, kept.last_name), ("Sirket", "Iletisim"))
		self.assertEqual([row.phone for row in kept.phone_nos], ["+90 000 000 00 02"])
		self.assertEqual(kept.email_ids, [])
		self.assertNotEqual(kept.email_id, DELETED)
		self.assertTrue(frappe.db.exists("File", attached))

	def test_recipient_name_with_a_comma_is_one_recipient(self):
		other = f'"Diger,  Kisi"  <{NAMESAKE}>'
		recipients = f'"Ornekoglu, Ayse" <{DELETED}>, {other}'
		communication = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"subject": "Virgullu ad",
				"sender": NAMESAKE,
				"recipients": recipients,
				"content": "Ornek ileti",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value(
			"Communication", communication.name, "recipients", recipients, update_modified=False
		)
		frappe.db.commit()
		self.addCleanup(frappe.db.delete, "Communication", {"name": communication.name})
		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:300])
		anon = response.json["message"]["user"]
		h.refresh()
		saved_recipients = frappe.db.get_value("Communication", communication.name, "recipients")
		self.assertNotIn(DELETED, saved_recipients)
		self.assertNotIn("Ornekoglu", saved_recipients)
		self.assertIn(anon, saved_recipients)
		self.assertTrue(saved_recipients.endswith(other), saved_recipients)
