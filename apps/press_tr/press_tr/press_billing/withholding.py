# SPDX-License-Identifier: AGPL-3.0
"""CC-P328: a billing operator closes a short-paid invoice with a withholding tax certificate.

A customer that withholds tax pays less than the invoice by bank transfer. The customer sends a
withholding tax certificate for the rest. The operator first records the transfer with
``record_bank_transfer`` (CC-P202), which adds its amount to the team credit. Then the operator
calls ``settle_withholding`` by HTTP or with the ``settle-withholding`` bench command.

- The invoice is the open invoice of the transfer's team. The operator may name it. Otherwise
  the bank description finds it. The match ignores case, spaces, punctuation, Turkish letters
  (``Ş`` and ``S`` are the same) and UTF-8 text that was read as Windows-1252.
- The transfer amount and the certificate amount together must equal the invoice amount
  (``amount_due_with_tax``). Otherwise the request is refused and the answer gives the difference.
- The certificate number, amount and uploaded private file are kept in
  "PTR Withholding Certificate". One transfer and one invoice are settled once.
- The transfer credit pays the invoice. One submitted negative "Adjustment" Balance Transaction
  takes it from the team balance. The invoice turns "Paid". The operator and the reason go to the
  invoice comment. The request runs in one database transaction.
- The withholding rate is not checked. The accountant decides it.
"""

import re
import unicodedata
from decimal import Decimal

import frappe
from frappe import _

from press_tr.press_billing.ops import (
	BALANCE_TRANSACTION_DOCTYPE,
	BANK_TRANSFER_DOCTYPE,
	MAX_IDENTIFIER_LENGTH,
	format_operator_comment,
	parse_positive_amount,
	require_document_name,
	require_reason,
	stored_money,
)

CERTIFICATE_DOCTYPE = "PTR Withholding Certificate"
INVOICE_DOCTYPE = "Invoice"
FILE_DOCTYPE = "File"
OPEN_INVOICE_STATUS = "Unpaid"
PAID_STATUS = "Paid"
PRIVATE_FILE_PREFIX = "/private/files/"
MAX_DESCRIPTION_LENGTH = 500
# list-limit: a team has few open invoices. More candidates than this are refused, not guessed.
MAX_OPEN_INVOICES = 200
ZERO = Decimal("0.00")
TURKISH_LETTERS = str.maketrans(
	{"ı": "i", "İ": "I", "ş": "s", "Ş": "S", "ğ": "g", "Ğ": "G", "ç": "c", "Ç": "C", "ö": "o", "Ö": "O", "ü": "u", "Ü": "U"}
)
NOT_ALPHANUMERIC = re.compile(r"[^A-Z0-9]")
# Bytes of UTF-8 Turkish letters shown as Windows-1252 text start with one of these letters.
BROKEN_ENCODING_MARKS = ("Ã", "Ä", "Å")


class WithholdingTotalMismatchError(frappe.ValidationError):
	http_status_code = 422


class InvoiceReferenceNotFoundError(frappe.ValidationError):
	http_status_code = 422


class InvoiceNotOpenError(frappe.ValidationError):
	http_status_code = 422


class WithholdingConflictError(frappe.ValidationError):
	http_status_code = 422


def repair_encoding(text: str) -> str:
	"""Undo UTF-8 text that a bank export read as Windows-1252, for example ``Ã–`` for ``Ö``."""
	if not any(mark in text for mark in BROKEN_ENCODING_MARKS):
		return text
	try:
		return text.encode("cp1252").decode("utf-8")
	except (UnicodeEncodeError, UnicodeDecodeError):
		return text


def fold_reference(text) -> str:
	"""Upper-case ASCII letters and digits only. ``İnv 0012`` and ``INV-0012`` give ``INV0012``."""
	if not isinstance(text, str):
		return ""
	repaired = repair_encoding(text).translate(TURKISH_LETTERS)
	decomposed = unicodedata.normalize("NFKD", repaired)
	plain = "".join(letter for letter in decomposed if not unicodedata.combining(letter))
	return NOT_ALPHANUMERIC.sub("", plain.upper())


def description_matches_invoice(description, invoice_name) -> bool:
	"""True when the folded invoice number stands in the folded bank description.

	A digit may not touch the number on a digit side, so ``INV-0012`` does not match ``INV-00120``.
	"""
	key = fold_reference(invoice_name)
	text = fold_reference(description)
	if not key or not text:
		return False
	before = r"(?<![0-9])" if key[0].isdigit() else ""
	after = r"(?![0-9])" if key[-1].isdigit() else ""
	return re.search(f"{before}{re.escape(key)}{after}", text) is not None


def require_description(raw_description) -> str:
	if not isinstance(raw_description, str):
		frappe.throw(_("Enter the bank description of the transfer.", context="press_tr"), frappe.ValidationError)
	cleaned = raw_description.strip()
	if not cleaned or len(cleaned) > MAX_DESCRIPTION_LENGTH:
		frappe.throw(_("Enter the bank description of the transfer.", context="press_tr"), frappe.ValidationError)
	return cleaned


def require_certificate_number(raw_number) -> str:
	message = _("Enter the number of the withholding tax certificate.", context="press_tr")
	if not isinstance(raw_number, str):
		frappe.throw(message, frappe.ValidationError)
	cleaned = raw_number.strip().upper()
	if not cleaned or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(message, frappe.ValidationError)
	return cleaned


def require_certificate_file(raw_url) -> str:
	message = _("Upload the withholding tax certificate as a private file.", context="press_tr")
	if not isinstance(raw_url, str):
		frappe.throw(message, frappe.ValidationError)
	cleaned = raw_url.strip()
	if not cleaned.startswith(PRIVATE_FILE_PREFIX) or len(cleaned) > MAX_IDENTIFIER_LENGTH:
		frappe.throw(message, frappe.ValidationError)
	return cleaned


class FrappeWithholdingLedger:
	"""Persistence adapter for transfers, invoices, files, certificates and Balance Transactions."""

	def __init__(self, framework):
		self._framework = framework

	def today(self) -> str:
		return str(self._framework.utils.today())

	def bank_transfer(self, name: str):
		return self._framework.db.get_value(
			BANK_TRANSFER_DOCTYPE,
			name,
			["name", "team", "amount", "currency", "balance_transaction"],
			as_dict=True,
			for_update=True,
		)

	def certificate_for_transfer(self, transfer_name: str):
		return self._framework.db.get_value(
			CERTIFICATE_DOCTYPE,
			{"bank_transfer": transfer_name},
			[
				"name",
				"invoice",
				"certificate_number",
				"certificate_amount",
				"paid_amount",
				"invoice_amount",
				"currency",
				"balance_transaction",
			],
			as_dict=True,
		)

	def open_invoices(self, team_name: str) -> list[str]:
		return self._framework.get_all(
			INVOICE_DOCTYPE,
			filters={"team": team_name, "status": OPEN_INVOICE_STATUS},
			pluck="name",
			limit=MAX_OPEN_INVOICES + 1,
		)

	def lock_invoice(self, invoice_name: str):
		return self._framework.get_doc(INVOICE_DOCTYPE, invoice_name, for_update=True)

	def certificate_file(self, file_url: str):
		return self._framework.db.get_value(
			FILE_DOCTYPE,
			{"file_url": file_url},
			["name", "is_private", "owner", "attached_to_doctype", "attached_to_name"],
			as_dict=True,
			for_update=True,
		)

	def insert_certificate(self, values: dict):
		certificate = self._framework.get_doc({"doctype": CERTIFICATE_DOCTYPE, **values})
		try:
			certificate.insert()
		except self._framework.DuplicateEntryError:
			raise WithholdingConflictError(
				_("This transfer, invoice or certificate number is already settled.", context="press_tr")
			)
		return certificate

	def attach_file(self, file_name: str, certificate_name: str) -> None:
		# The operator uploaded the file and the endpoint checked it. Only its link changes here.
		self._framework.db.set_value(
			FILE_DOCTYPE,
			file_name,
			{
				"attached_to_doctype": CERTIFICATE_DOCTYPE,
				"attached_to_name": certificate_name,
				"attached_to_field": "certificate_file",
			},
		)

	def apply_transfer_credit(self, team_document, invoice_name: str, amount: Decimal, currency: str, label: str):
		transaction = self._framework.get_doc(
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": team_document.name,
				"type": "Adjustment",
				"currency": currency,
				"amount": float(-amount),
				"invoice": invoice_name,
				"description": label,
			}
		)
		transaction.insert()
		transaction.submit()
		return transaction.name

	def link_transaction(self, certificate_name: str, transaction_name: str) -> None:
		self._framework.db.set_value(CERTIFICATE_DOCTYPE, certificate_name, "balance_transaction", transaction_name)

	def mark_invoice_paid(self, invoice_document, amount: Decimal, today: str) -> None:
		# Invoice.save would run Press validate and recalculate the totals. Only the payment changes.
		# The endpoint has already checked Invoice write permission.
		self._framework.db.set_value(
			INVOICE_DOCTYPE,
			invoice_document.name,
			{"status": PAID_STATUS, "amount_paid": float(amount), "payment_date": today},
		)

	def add_comment(self, document, operator_user: str, text: str) -> None:
		document.add_comment("Comment", text=text, comment_email=operator_user)

	def mark_replayed(self) -> None:
		headers = getattr(getattr(self._framework, "local", None), "response_headers", None)
		if headers is not None:
			headers["Idempotent-Replayed"] = "true"


class WithholdingSettlementService:
	"""Domain service that closes one invoice with one bank transfer and one certificate."""

	def __init__(self, ledger: FrappeWithholdingLedger):
		self._ledger = ledger

	def settle(
		self,
		*,
		operator_user: str,
		team_document,
		transfer,
		invoice_name: str | None,
		bank_description,
		certificate_number,
		certificate_amount,
		certificate_file,
		reason,
	) -> dict:
		description = require_description(bank_description)
		number = require_certificate_number(certificate_number)
		amount = parse_positive_amount(certificate_amount)
		file_url = require_certificate_file(certificate_file)
		normalized_reason = require_reason(reason)

		existing = self._ledger.certificate_for_transfer(transfer.name)
		if existing is not None:
			return self._replay(existing, transfer, invoice_name, description, number, amount)

		chosen = self._find_invoice(team_document.name, invoice_name, description)
		invoice = self._ledger.lock_invoice(chosen)
		invoice.check_permission("write")
		if (
			invoice.get("team") != team_document.name
			or invoice.get("status") != OPEN_INVOICE_STATUS
			or invoice.get("docstatus") not in (0, 1)
		):
			raise InvoiceNotOpenError(_("Only an unpaid invoice of this team can be settled.", context="press_tr"))
		currency = transfer.currency
		if invoice.get("currency") != currency:
			raise InvoiceNotOpenError(
				_("The transfer currency does not match the invoice currency.", context="press_tr")
			)

		paid = stored_money(transfer.amount)
		invoice_amount = stored_money(invoice.get("amount_due_with_tax"))
		difference = invoice_amount - paid - amount
		if difference != ZERO:
			raise WithholdingTotalMismatchError(
				_(
					"The transfer and the certificate do not add up to the invoice amount. Difference: {0} {1}.",
					context="press_tr",
				).format(f"{difference:.2f}", currency)
			)
		if stored_money(team_document.get_balance()) < paid:
			raise WithholdingConflictError(
				_("The credit of this transfer is already used.", context="press_tr")
			)

		uploaded = self._ledger.certificate_file(file_url)
		if (
			uploaded is None
			or uploaded.is_private != 1
			or uploaded.owner != operator_user
			or uploaded.attached_to_name
		):
			frappe.throw(
				_("Upload the withholding tax certificate as a private file.", context="press_tr"),
				frappe.ValidationError,
			)

		certificate = self._ledger.insert_certificate(
			{
				"team": team_document.name,
				"invoice": invoice.name,
				"bank_transfer": transfer.name,
				"bank_description": description,
				"certificate_number": number,
				"certificate_amount": float(amount),
				"certificate_file": file_url,
				"paid_amount": float(paid),
				"invoice_amount": float(invoice_amount),
				"currency": currency,
				"reason": normalized_reason,
			}
		)
		self._ledger.attach_file(uploaded.name, certificate.name)
		transaction = self._ledger.apply_transfer_credit(
			team_document,
			invoice.name,
			paid,
			currency,
			f"Bank transfer {transfer.name} and withholding certificate {number} for invoice {invoice.name}",
		)
		self._ledger.link_transaction(certificate.name, transaction)
		self._ledger.mark_invoice_paid(invoice, invoice_amount, self._ledger.today())
		comment = (
			f"{format_operator_comment(operator_user, normalized_reason)}\n"
			f"Withholding certificate: {number} {amount:.2f} {currency}\n"
			f"Bank transfer: {transfer.name} {paid:.2f} {currency}"
		)
		self._ledger.add_comment(invoice, operator_user, comment)
		return self._answer(certificate.name, invoice.name, number, amount, paid, invoice_amount, currency, transaction)

	def _find_invoice(self, team_name: str, invoice_name: str | None, description: str) -> str:
		not_found = InvoiceReferenceNotFoundError(
			_("The bank description does not name one unpaid invoice of this team.", context="press_tr")
		)
		if invoice_name is not None:
			if not description_matches_invoice(description, invoice_name):
				raise not_found
			return invoice_name
		candidates = self._ledger.open_invoices(team_name)
		if len(candidates) > MAX_OPEN_INVOICES:
			raise not_found
		matched = [name for name in candidates if description_matches_invoice(description, name)]
		if len(matched) != 1:
			raise not_found
		return matched[0]

	@staticmethod
	def _answer(name, invoice, number, amount, paid, invoice_amount, currency, transaction) -> dict:
		return {
			"name": name,
			"invoice": invoice,
			"status": PAID_STATUS,
			"certificate_number": number,
			"certificate_amount": f"{amount:.2f}",
			"paid_amount": f"{paid:.2f}",
			"invoice_amount": f"{invoice_amount:.2f}",
			"currency": currency,
			"balance_transaction": transaction,
		}

	def _replay(self, existing, transfer, invoice_name, description, number, amount) -> dict:
		same_invoice = (
			existing.invoice == invoice_name
			if invoice_name is not None
			else description_matches_invoice(description, existing.invoice)
		)
		if (
			not same_invoice
			or existing.certificate_number != number
			or stored_money(existing.certificate_amount) != amount
		):
			raise WithholdingConflictError(
				_("This transfer, invoice or certificate number is already settled.", context="press_tr")
			)
		self._ledger.mark_replayed()
		return self._answer(
			existing.name,
			existing.invoice,
			existing.certificate_number,
			stored_money(existing.certificate_amount),
			stored_money(existing.paid_amount),
			stored_money(existing.invoice_amount),
			existing.currency,
			existing.balance_transaction,
		)


def require_transfer_name(raw_name) -> str:
	return require_document_name(raw_name, _("Choose the recorded bank transfer.", context="press_tr"))
