import frappe
from frappe.model.document import Document


class PTRIyzicoPaymentRecord(Document):
	pass


def on_doctype_update():
	# contracts/idempotency.md section 3: the key is unique together with the team, for good.
	frappe.db.add_unique(
		"PTR Iyzico Payment Record",
		["team", "idempotency_key"],
		constraint_name="unique_team_idempotency_key",
	)
