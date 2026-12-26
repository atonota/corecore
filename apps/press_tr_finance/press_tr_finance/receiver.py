# SPDX-License-Identifier: MIT
"""Map one paid Press invoice to one ERPNext document.

The event and document table is ``contracts/press_tr_finance-events.md``. The receiver keeps
one ``PTF Press Invoice`` row per Press invoice. Its name is the Press invoice name, so a
second delivery finds the first document and writes nothing.
"""

import json
from dataclasses import dataclass
from datetime import date

import frappe
from frappe import _

SETTINGS_DOCTYPE = "PTF Settings"
LINK_DOCTYPE = "PTF Press Invoice"
SALES_INVOICE = "Sales Invoice"
PAYMENT_ENTRY = "Payment Entry"
CREDIT_TOP_UP = "Prepaid Credits"
SALES_INVOICE_TYPES = frozenset({"Subscription", "Service", "Summary", "Partnership Fees"})
CREDIT_DOCUMENT_TYPES = frozenset({SALES_INVOICE, PAYMENT_ENTRY})
SAVEPOINT = "ptf_press_invoice"


def parse_json_object(text, field, allow_empty=False):
	"""Read one JSON form value. Press sends ``doc.as_json()`` text."""
	if isinstance(text, dict):
		return text
	try:
		parsed = json.loads(text) if isinstance(text, str) and text.strip() else None
	except ValueError:
		parsed = None
	if parsed in (None, "") and allow_empty:
		return {}
	if not isinstance(parsed, dict):
		frappe.throw(_("The {0} value must be a JSON object.").format(field), frappe.ValidationError)
	return parsed


@dataclass(frozen=True)
class ReceiverSettings:
	company: str
	sales_item: str
	credit_top_up_document_type: str
	credit_top_up_account: str

	@classmethod
	def load(cls):
		values = frappe.db.get_singles_dict(SETTINGS_DOCTYPE) or {}
		return cls(
			company=values.get("company") or "",
			sales_item=values.get("sales_item") or "",
			credit_top_up_document_type=values.get("credit_top_up_document_type") or "",
			credit_top_up_account=values.get("credit_top_up_account") or "",
		)


class PressInvoiceReceiver:
	def __init__(self, settings):
		self.settings = settings

	def receive(self, team, address, invoice):
		frappe.has_permission(LINK_DOCTYPE, "read", throw=True)
		press_invoice = self.require_text(invoice, "name", "invoice")
		existing = self.existing_document(press_invoice)
		if existing:
			return existing

		document_type = self.document_type(invoice)
		self.validate(team, invoice, document_type)
		frappe.has_permission(document_type, "create", throw=True)
		frappe.has_permission(LINK_DOCTYPE, "create", throw=True)

		frappe.db.savepoint(SAVEPOINT)
		customer = self.customer(team)
		customer_address = self.customer_address(customer, address)
		if document_type == SALES_INVOICE:
			document = self.sales_invoice(customer, customer_address, invoice)
		else:
			document = self.payment_entry(customer, invoice)
		try:
			frappe.get_doc(
				{
					"doctype": LINK_DOCTYPE,
					"press_invoice": press_invoice,
					"press_team": team["name"],
					"press_invoice_type": invoice.get("type") or "",
					"document_type": document_type,
					"document_name": document.name,
				}
			).insert()
		except frappe.DuplicateEntryError:
			# A parallel delivery stored this Press invoice first. Its document wins.
			frappe.db.rollback(save_point=SAVEPOINT)
			return self.existing_document(press_invoice)
		return document.name

	@staticmethod
	def require_text(values, field, source):
		text_value = values.get(field)
		if not isinstance(text_value, str) or not text_value.strip():
			frappe.throw(_("The {0} value has no {1}.").format(source, field), frappe.ValidationError)
		return text_value

	@staticmethod
	def existing_document(press_invoice):
		return frappe.db.get_value(LINK_DOCTYPE, press_invoice, "document_name")

	def document_type(self, invoice):
		invoice_type = invoice.get("type")
		if invoice_type in SALES_INVOICE_TYPES:
			return SALES_INVOICE
		if invoice_type == CREDIT_TOP_UP:
			chosen = self.settings.credit_top_up_document_type
			if not chosen:
				frappe.throw(
					_(
						"No document type is chosen for credit top-ups. Choose one in {0}. "
						"Nothing was written for Press invoice {1}."
					).format(SETTINGS_DOCTYPE, invoice.get("name")),
					frappe.ValidationError,
					title=_("Credit top-up document type missing"),
				)
			if chosen not in CREDIT_DOCUMENT_TYPES:
				frappe.throw(
					_("{0} is not a supported credit top-up document type.").format(chosen),
					frappe.ValidationError,
				)
			return chosen
		frappe.throw(
			_("Press invoice type {0} has no document mapping.").format(invoice_type),
			frappe.ValidationError,
		)

	def validate(self, team, invoice, document_type):
		if invoice.get("status") != "Paid":
			frappe.throw(_("Only a paid Press invoice can be received."), frappe.ValidationError)
		self.require_text(team, "name", "team")
		if invoice.get("team") and invoice["team"] != team["name"]:
			frappe.throw(_("The invoice belongs to another Press team."), frappe.ValidationError)
		self.require_text(invoice, "currency", "invoice")
		if not self.settings.company:
			frappe.throw(_("Choose the company in {0}.").format(SETTINGS_DOCTYPE), frappe.ValidationError)
		if document_type == SALES_INVOICE and not self.settings.sales_item:
			frappe.throw(_("Choose the sales item in {0}.").format(SETTINGS_DOCTYPE), frappe.ValidationError)
		if document_type == PAYMENT_ENTRY:
			if not self.settings.credit_top_up_account:
				frappe.throw(
					_("Choose the credit top-up account in {0}.").format(SETTINGS_DOCTYPE),
					frappe.ValidationError,
				)
			if self.amount(invoice.get("amount_paid")) <= 0:
				frappe.throw(_("The paid amount must be above zero."), frappe.ValidationError)

	@staticmethod
	def amount(raw_amount):
		try:
			return float(raw_amount or 0)
		except (TypeError, ValueError):
			frappe.throw(_("An invoice amount is not a number."), frappe.ValidationError)

	def customer(self, team):
		existing = frappe.db.get_value("Customer", {"custom_ptf_press_team": team["name"]}, "name")
		if existing:
			return existing
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": team.get("billing_name") or team["name"],
				"customer_type": "Company",
				"custom_ptf_press_team": team["name"],
			}
		).insert()
		return customer.name

	@staticmethod
	def customer_address(customer, address):
		existing = frappe.db.get_value(
			"Dynamic Link",
			{"parenttype": "Address", "link_doctype": "Customer", "link_name": customer},
			"parent",
		)
		if existing or not address.get("address_line1"):
			return existing
		fields = ("address_title", "address_line1", "address_line2", "city", "state", "pincode", "country")
		values = {field: address.get(field) for field in fields if address.get(field)}
		values.update(
			{
				"doctype": "Address",
				"address_type": "Billing",
				"is_primary_address": 1,
				"links": [{"link_doctype": "Customer", "link_name": customer}],
			}
		)
		return frappe.get_doc(values).insert().name

	def conversion_rate(self, currency):
		company_currency = frappe.db.get_value("Company", self.settings.company, "default_currency")
		return 1 if currency == company_currency else None

	def sales_invoice(self, customer, customer_address, invoice):
		lines = []
		for row in invoice.get("items") or []:
			quantity = self.amount(row.get("quantity")) or 1
			description = row.get("description") or invoice["name"]
			lines.append(
				{
					"item_code": self.settings.sales_item,
					"item_name": description[:140],
					"description": description,
					"qty": quantity,
					"rate": self.amount(row.get("rate")),
				}
			)
		if not lines:
			lines.append(
				{
					"item_code": self.settings.sales_item,
					"item_name": invoice["name"],
					"description": invoice["name"],
					"qty": 1,
					"rate": self.amount(invoice.get("total")),
				}
			)
		values = {
			"doctype": SALES_INVOICE,
			"customer": customer,
			"company": self.settings.company,
			"currency": invoice["currency"],
			"po_no": invoice["name"],
			"remarks": _("Press invoice {0}").format(invoice["name"]),
			"items": lines,
		}
		rate = self.conversion_rate(invoice["currency"])
		if rate:
			values["conversion_rate"] = rate
		if customer_address:
			values["customer_address"] = customer_address
		discount = self.amount(invoice.get("total_discount_amount"))
		if discount > 0:
			values["apply_discount_on"] = "Net Total"
			values["discount_amount"] = discount
		return frappe.get_doc(values).insert()

	def payment_entry(self, customer, invoice):
		paid = self.amount(invoice.get("amount_paid"))
		values = {
			"doctype": PAYMENT_ENTRY,
			"payment_type": "Receive",
			"party_type": "Customer",
			"party": customer,
			"company": self.settings.company,
			"paid_to": self.settings.credit_top_up_account,
			"paid_amount": paid,
			"received_amount": paid,
			"reference_no": invoice["name"],
			"reference_date": date.today().isoformat(),
			"remarks": _("Press credit top-up {0}").format(invoice["name"]),
		}
		if self.conversion_rate(invoice["currency"]):
			values["source_exchange_rate"] = 1
			values["target_exchange_rate"] = 1
		return frappe.get_doc(values).insert()
