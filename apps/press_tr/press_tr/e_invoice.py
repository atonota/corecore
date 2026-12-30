# SPDX-License-Identifier: AGPL-3.0
"""CC-P212: the e-invoice result of a Press invoice (G-22, SA-35).

The operations site issues the e-invoice through its provider. It then sends the result to Press
over the private network. Press never talks to GIB (the Turkish Revenue Administration) itself.

- ``record_result`` checks the HMAC signature before it reads the body or any record. The
  signature covers the timestamp header and the raw body, and the timestamp must be fresh, so a
  copied request stops working after ``MAX_CLOCK_SKEW`` seconds. A missing or wrong signature is
  401 and changes nothing.
- An approved result stores the PDF and the XML as private files of the invoice. Press's own
  ``invoice_pdf`` field then points to the approved PDF, so every Press invoice download serves it.
- An approved invoice keeps its ETTN (the unique e-invoice number). Only a rejected or cancelled
  e-invoice may be replaced by a new ETTN.
- ``approved_pdf`` returns the approved PDF of one invoice of one team. An invoice of another team
  and an invoice without an approved e-invoice get the same "not found" answer.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import time
import uuid

import frappe

INVOICE_DOCTYPE = "Invoice"
FILE_DOCTYPE = "File"
SIGNING_KEY_SETTING = "press_e_invoice_result_secret"
SIGNING_KEY_MIN_LENGTH = 32
SIGNATURE_HEADER = "X-PTR-Signature"
TIMESTAMP_HEADER = "X-PTR-Timestamp"
MAX_CLOCK_SKEW = 300
SIGNATURE = re.compile(r"[0-9a-f]{64}")
TIMESTAMP = re.compile(r"[0-9]{1,12}")
INVOICE_NAME = re.compile(r"[^\s/\\]{1,140}")
TYPES = ("E-Invoice", "E-Archive")
APPROVED, PENDING, REJECTED, CANCELLED = "Approved", "Pending", "Rejected", "Cancelled"
STATUSES = (PENDING, APPROVED, REJECTED, CANCELLED)
# A new ETTN may replace only a document that GIB did not keep.
REPLACEABLE = ("", None, PENDING, REJECTED, CANCELLED)
BODY_FIELDS = {"invoice", "e_invoice_type", "ettn", "gib_status", "pdf", "xml"}
MAX_FILE_BYTES = 10 * 1024 * 1024
RESULT_FIELDS = ("e_invoice_type", "ettn", "gib_status", "e_invoice_pdf", "e_invoice_xml")


class InvalidSignatureError(frappe.PermissionError):
	http_status_code = 401


class ResultNotConfiguredError(frappe.ValidationError):
	http_status_code = 503


class ResultInvalidError(frappe.ValidationError):
	http_status_code = 422


class ResultConflictError(frappe.ValidationError):
	http_status_code = 409


def _refuse_signature():
	raise InvalidSignatureError(frappe._("The e-invoice result is not signed.", context="press_tr"))


def _invalid():
	raise ResultInvalidError(frappe._("The e-invoice result is not valid.", context="press_tr"))


def _not_found():
	frappe.throw(
		frappe._("The approved e-invoice PDF was not found.", context="press_tr"), frappe.DoesNotExistError
	)


def signing_key() -> str:
	configured = getattr(frappe.conf, SIGNING_KEY_SETTING, None)
	if not isinstance(configured, str) or len(configured) < SIGNING_KEY_MIN_LENGTH:
		raise ResultNotConfiguredError(frappe._("The e-invoice result is not set up.", context="press_tr"))
	return configured


def verify(raw, timestamp, signature) -> None:
	"""Refuse the request with 401 unless the timestamp is fresh and the signature is right."""
	key = signing_key()
	if not isinstance(raw, bytes) or not isinstance(timestamp, str) or not isinstance(signature, str):
		_refuse_signature()
	if not TIMESTAMP.fullmatch(timestamp) or not SIGNATURE.fullmatch(signature):
		_refuse_signature()
	if abs(time.time() - int(timestamp)) > MAX_CLOCK_SKEW:
		_refuse_signature()
	expected = hmac.new(key.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
	if not hmac.compare_digest(expected, signature):
		_refuse_signature()


def _file(encoded, prefix: bytes) -> bytes:
	if not isinstance(encoded, str) or not encoded:
		_invalid()
	try:
		content = base64.b64decode(encoded, validate=True)
	except (binascii.Error, ValueError):
		_invalid()
	if (
		not content
		or len(content) > MAX_FILE_BYTES
		or not content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(prefix)
	):
		_invalid()
	return content


def read_result(raw) -> dict:
	"""Return the checked fields of a result body. Anything unexpected is 422."""
	try:
		body = json.loads(raw)
	except (ValueError, TypeError):
		body = None
	if not isinstance(body, dict) or set(body) - BODY_FIELDS:
		_invalid()
	invoice, kind, status = body.get("invoice"), body.get("e_invoice_type"), body.get("gib_status")
	if not isinstance(invoice, str) or not INVOICE_NAME.fullmatch(invoice):
		_invalid()
	if kind not in TYPES or status not in STATUSES:
		_invalid()
	try:
		ettn = str(uuid.UUID(body.get("ettn")))
	except (AttributeError, TypeError, ValueError):
		_invalid()
	checked = {"invoice": invoice, "e_invoice_type": kind, "ettn": ettn, "gib_status": status}
	if status == APPROVED:
		checked["pdf"] = _file(body.get("pdf"), b"%PDF-")
		checked["xml"] = _file(body.get("xml"), b"<")
	return checked


def _attach(invoice: str, field: str, file_name: str, content: bytes) -> str:
	# ignore-permissions: runs only after verify() checked the operations site signature; the caller has no session.
	document = frappe.get_doc(
		{
			"doctype": FILE_DOCTYPE,
			"file_name": file_name,
			"attached_to_doctype": INVOICE_DOCTYPE,
			"attached_to_name": invoice,
			"attached_to_field": field,
			"is_private": 1,
			"content": content,
		}
	).insert(ignore_permissions=True)
	return document.file_url


def record_result(raw, timestamp, signature) -> dict:
	"""Write one signed e-invoice result to its Press invoice. A repeated result changes nothing."""
	verify(raw, timestamp, signature)
	reported = read_result(raw)
	name = reported["invoice"]
	invoice = frappe.get_doc(INVOICE_DOCTYPE, name, for_update=True)
	if invoice.get("status") == "Draft":
		raise ResultConflictError(frappe._("The invoice is not issued yet.", context="press_tr"))
	current_ettn, current_status = invoice.get("ettn"), invoice.get("gib_status")
	if current_ettn and current_ettn != reported["ettn"] and current_status not in REPLACEABLE:
		raise ResultConflictError(
			frappe._("The invoice already has an approved e-invoice.", context="press_tr")
		)
	if (
		current_ettn == reported["ettn"]
		and current_status == APPROVED
		and reported["gib_status"] not in (APPROVED, CANCELLED)
	):
		raise ResultConflictError(
			frappe._("The invoice already has an approved e-invoice.", context="press_tr")
		)
	answer = {"invoice": name, "ettn": reported["ettn"], "gib_status": reported["gib_status"]}
	same = (current_ettn, current_status, invoice.get("e_invoice_type")) == (
		reported["ettn"],
		reported["gib_status"],
		reported["e_invoice_type"],
	)
	if same and (reported["gib_status"] != APPROVED or invoice.get("e_invoice_pdf")):
		return answer | {"changed": False}
	values = {field: reported[field] for field in ("e_invoice_type", "ettn", "gib_status")}
	if reported["gib_status"] == APPROVED:
		values["e_invoice_pdf"] = _attach(name, "e_invoice_pdf", f"{reported['ettn']}.pdf", reported["pdf"])
		values["e_invoice_xml"] = _attach(name, "e_invoice_xml", f"{reported['ettn']}.xml", reported["xml"])
		# Press serves invoice_pdf in its own invoice views and downloads.
		values["invoice_pdf"] = values["e_invoice_pdf"]
	else:
		values["e_invoice_pdf"] = values["e_invoice_xml"] = None
		if invoice.get("e_invoice_pdf") and invoice.get("invoice_pdf") == invoice.get("e_invoice_pdf"):
			values["invoice_pdf"] = None
	frappe.db.set_value(INVOICE_DOCTYPE, name, values)
	return answer | {"changed": True}


def approved_pdf(invoice, team: str) -> bytes:
	"""Return the approved e-invoice PDF of one invoice of ``team``."""
	if not isinstance(invoice, str) or not INVOICE_NAME.fullmatch(invoice):
		_not_found()
	filters = {"name": invoice, "team": team, "gib_status": APPROVED}
	file_url = frappe.db.get_value(INVOICE_DOCTYPE, filters, "e_invoice_pdf")
	if not file_url:
		_not_found()
	file_name = frappe.db.get_value(
		FILE_DOCTYPE,
		{"file_url": file_url, "attached_to_doctype": INVOICE_DOCTYPE, "attached_to_name": invoice},
		"name",
	)
	if not file_name:
		_not_found()
	return frappe.get_doc(FILE_DOCTYPE, file_name).get_content()
