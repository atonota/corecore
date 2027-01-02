# SPDX-License-Identifier: MIT
"""Customer journey on the ready ERPNext campaign schedule (CC-P709, HYB-MKT01).

ERPNext 16.64.1 already runs the journey. A Campaign keeps the steps in its Campaign Email
Schedule rows (`send_after_days`, `email_template`). One Email Campaign row starts these steps for
one recipient. ERPNext's own `send_email_to_leads_or_contacts` sends each step on its day, skips a
step when the Contact has `unsubscribed` set, and `unsubscribe_recipient` marks the Email Campaign
as Unsubscribed (erpnext/crm/doctype/email_campaign/email_campaign.py). This module adds no
schedule, no table and no send code.

The only gap: Email Campaign takes a Lead, a Contact or an Email Group, while Frappe CRM keeps
people in CRM Lead and CRM Deal. This adapter resolves a CRM record to the Contact that already
holds the person, so no ERPNext Lead copy is made. The Contact stays the single owner of the
address and of the consent flag. The adapter never reads a workspace, so a hidden ERPNext CRM menu
changes nothing. `frappe` is passed in, so the domain rules run with a stand-in in tests.
"""

EMAIL_CAMPAIGN = "Email Campaign"
CONTACT = "Contact"
CRM_DEAL = "CRM Deal"
CRM_LEAD = "CRM Lead"
SOURCES = (CONTACT, CRM_DEAL, CRM_LEAD)


def resolve_contact(frappe, reference_doctype: str, reference_name: str) -> str:
	"""Return the existing Contact behind a Contact, CRM Deal or CRM Lead, never a new record."""
	if reference_doctype not in SOURCES:
		frappe.throw(frappe._("A journey starts from a Contact, a CRM Deal or a CRM Lead."), frappe.ValidationError)
	if reference_doctype == CONTACT:
		return reference_name
	source = frappe.get_doc(reference_doctype, reference_name)
	source.check_permission("read")
	contact = None
	if reference_doctype == CRM_DEAL:
		rows = sorted(source.get("contacts") or [], key=lambda row: not row.get("is_primary"))
		contact = rows[0].get("contact") if rows else source.get("contact")
	elif source.get("email"):
		contact = frappe.db.get_value(
			"Contact Email", {"email_id": source.get("email"), "parenttype": CONTACT}, "parent"
		)
	if not contact:
		frappe.throw(
			frappe._("{0} {1} has no Contact. The journey does not copy CRM records.").format(
				reference_doctype, reference_name
			),
			frappe.ValidationError,
		)
	return contact


def start_journey(
	frappe, campaign: str, reference_doctype: str, reference_name: str, start_date: str, sender: str | None = None
) -> dict:
	"""Open one ERPNext Email Campaign for the Contact; ERPNext checks create permission and consent."""
	contact = resolve_contact(frappe, reference_doctype, reference_name)
	frappe.get_doc(CONTACT, contact).check_permission("read")
	journey = frappe.get_doc(
		{
			"doctype": EMAIL_CAMPAIGN,
			"campaign_name": campaign,
			"email_campaign_for": CONTACT,
			"recipient": contact,
			"start_date": start_date,
			"sender": sender,
		}
	).insert()
	return {
		"email_campaign": journey.name,
		"contact": contact,
		"status": journey.status,
		"end_date": str(journey.end_date),
	}
