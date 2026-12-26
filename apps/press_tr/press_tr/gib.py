# SPDX-License-Identifier: AGPL-3.0
"""Direct delivery for an explicitly configured Press issuer site."""

from dataclasses import dataclass
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from lxml import etree

from press_tr import gib_ubl


class Seal(Protocol):
	def sign_xades(self, xml: bytes, key: str) -> bytes:
		"""Return the invoice with the HSM signature in ExtensionContent (Id Seal)."""
		...


@dataclass(frozen=True)
class Document:
	ettn: str
	invoice: str
	company: str
	customer: str
	tax_id: str
	kind: str


class DirectProvider:
	def __init__(self, invoice, issuer, client, signer: Seal, key, schema, log):
		self.invoice = invoice
		self.issuer = issuer
		self.client = client
		self.signer = signer
		self.key = key
		self.schema = schema
		self.log = log

	def document(self):
		invoice = self.invoice
		if not hasattr(self, "buyer"):
			self.buyer = self.client.receiver(invoice.team)
		if type(self.buyer["registered"]) is not bool:
			raise ValueError("Unknown registration")
		kind = "E-Invoice" if self.buyer["registered"] else "E-Archive"
		ettn = str(uuid5(NAMESPACE_URL, f"{self.issuer['tax_id']}/{invoice.name}"))
		return Document(ettn, invoice.name, invoice.company, invoice.team, self.buyer["tax_id"], kind)

	def send(self, document: Document) -> bytes:
		invoice = self.invoice
		invoice.check_permission("write")
		if invoice.company != self.issuer["name"] or vars(document) != vars(self.document()):
			raise PermissionError
		if invoice.gib_state == "Sent":
			return invoice.gib_xml.encode()
		if invoice.gib_state == "Sending":
			raise RuntimeError("Check GIB status before retry")
		number = self.client.next_number(document.ettn, document.kind)
		xml = gib_ubl.build(invoice, document, self.issuer, self.buyer, number)
		try:
			signed = self.signer.sign_xades(xml, self.key)
		except TimeoutError:
			invoice.db_set({"gib_state": "Seal failed"})
			self.log(title="Fiscal seal timed out", message=invoice.name)
			raise
		gib_ubl.validate(signed, self.schema, xml)
		invoice.db_set({"gib_state": "Sending", "gib_ettn": document.ettn, "gib_xml": signed.decode()})
		self.client.reserve()
		response = self.client.submit(document.kind, signed, document.ettn)
		invoice.db_set({"gib_response": response.decode()})
		receipt = etree.fromstring(response, etree.XMLParser(resolve_entities=False, no_network=True))
		if receipt.findtext("Status") != "Approved" or receipt.findtext("Number") != number:
			self.log(title="Check the GIB response", message=invoice.name)
			return signed
		invoice.db_set({"gib_state": "Sent", "gib_number": number})
		return signed

	def status(self, ettn: str) -> str:
		self.invoice.check_permission("read")
		if ettn != self.invoice.gib_ettn:
			raise PermissionError
		return self.client.status(ettn)

	def pdf(self, ettn: str) -> bytes:
		self.invoice.check_permission("read")
		if ettn != self.invoice.gib_ettn:
			raise PermissionError
		return self.client.pdf(ettn)


def issue(provider):
	invoice = provider.invoice
	invoice.check_permission("write")
	if invoice.company != provider.issuer["name"]:
		raise PermissionError
	if invoice.gib_number or invoice.gib_state == "Sending":
		return invoice.gib_number
	if invoice.status not in ("Unpaid", "Paid") or invoice.currency != "TRY":
		raise ValueError("Invalid invoice")
	try:
		provider.send(provider.document())
	except TimeoutError:
		if invoice.gib_state != "Seal failed":
			provider.log(title="GIB timed out", message=invoice.name)
	return invoice.gib_number
