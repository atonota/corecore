# SPDX-License-Identifier: AGPL-3.0
"""Single-service Press subscription invoices, validated against the local GIB package."""

from decimal import Decimal

from lxml import etree as ET

BASE = "urn:oasis:names:specification:ubl:schema:xsd:"
NS = {
	None: BASE + "Invoice-2",
	"cbc": BASE + "CommonBasicComponents-2",
	"cac": BASE + "CommonAggregateComponents-2",
	"ext": BASE + "CommonExtensionComponents-2",
	"ds": "http://www.w3.org/2000/09/xmldsig#",
	"xades": "http://uri.etsi.org/01903/v1.3.2#",
}


def add(parent, name, content=None, **attrs):
	prefix, separator, local = name.partition(":")
	if not separator:
		local = prefix
		prefix = "cac" if content is None else "cbc"
	node = ET.SubElement(parent, ET.QName(NS[prefix], local), **attrs)
	if content is not None:
		node.text = str(content)
	return node


def party(parent, details):
	tax_id = details["tax_id"]
	if not tax_id.isascii() or not tax_id.isdigit() or len(tax_id) not in (10, 11):
		raise ValueError("Invalid taxpayer")
	add(add(parent, "PartyIdentification"), "ID", tax_id, schemeID="VKN" if len(tax_id) == 10 else "TCKN")
	add(add(parent, "PartyName"), "Name", details["name"])
	address = add(parent, "PostalAddress")
	add(address, "CitySubdivisionName", details["district"])
	add(address, "CityName", details["city"])
	add(add(address, "Country"), "Name", "Türkiye")
	if len(tax_id) == 11:
		person = add(parent, "Person")
		add(person, "FirstName", details["first_name"])
		add(person, "FamilyName", details["last_name"])


def build(invoice, doc, issuer, buyer, number):
	root = ET.Element(ET.QName(NS[None], "Invoice"), nsmap=NS)
	add(add(add(root, "ext:UBLExtensions"), "ext:UBLExtension"), "ext:ExtensionContent")
	add(root, "UBLVersionID", "2.1")
	add(root, "CustomizationID", "TR1.2")
	add(root, "ProfileID", "TEMELFATURA" if doc.kind == "E-Invoice" else "EARSIVFATURA")
	add(root, "ID", number)
	add(root, "CopyIndicator", "false")
	add(root, "UUID", doc.ettn)
	add(root, "IssueDate", invoice.period_end)
	add(root, "InvoiceTypeCode", "SATIS")
	add(root, "DocumentCurrencyCode", "TRY")
	add(root, "LineCountNumeric", 1)
	signature = add(root, "Signature")
	add(signature, "ID", issuer["tax_id"], schemeID="VKN_TCKN")
	party(add(signature, "SignatoryParty"), issuer)
	add(add(add(signature, "DigitalSignatureAttachment"), "ExternalReference"), "URI", "#Seal")
	party(add(add(root, "AccountingSupplierParty"), "Party"), issuer)
	party(add(add(root, "AccountingCustomerParty"), "Party"), buyer)
	base = getattr(invoice, "vat_base", None)
	if base:
		# Credit pays the invoice. It does not lower the taxed amount, so ``amount_due`` is not used.
		net, vat, listed = (Decimal(str(v)) for v in (base, invoice.vat_amount, invoice.total))
		total = net + vat
	else:
		net, vat, total = (
			Decimal(str(v)) for v in (invoice.amount_due, invoice.vat_amount, invoice.amount_due_with_tax)
		)
		listed = net
	# Gift credit used when the invoice was issued.
	discount = listed - net
	if net <= 0 or vat <= 0 or net + vat != total or discount < 0:
		raise ValueError("Invalid subscription totals")

	def money(parent, key, amount):
		add(parent, key, f"{amount:.2f}", currencyID="TRY")

	def taxes(parent):
		tax = add(parent, "TaxTotal")
		money(tax, "TaxAmount", vat)
		sub = add(tax, "TaxSubtotal")
		money(sub, "TaxableAmount", net)
		money(sub, "TaxAmount", vat)
		add(sub, "Percent", invoice.vat_rate)
		scheme = add(add(sub, "TaxCategory"), "TaxScheme")
		add(scheme, "Name", "KDV")
		add(scheme, "TaxTypeCode", "0015")

	taxes(root)
	amounts = add(root, "LegalMonetaryTotal")
	# The price before the discount. The discount follows below, and TaxExclusiveAmount is the rest.
	money(amounts, "LineExtensionAmount", listed)
	money(amounts, "TaxExclusiveAmount", net)
	money(amounts, "TaxInclusiveAmount", total)
	if discount:
		money(amounts, "AllowanceTotalAmount", discount)
	money(amounts, "PayableAmount", total)
	line = add(root, "InvoiceLine")
	add(line, "ID", 1)
	add(line, "InvoicedQuantity", 1, unitCode="C62")
	money(line, "LineExtensionAmount", net)
	if discount:
		allowance = add(line, "AllowanceCharge")
		add(allowance, "ChargeIndicator", "false")
		add(allowance, "AllowanceChargeReason", "Hediye kredi indirimi")
		money(allowance, "Amount", discount)
		money(allowance, "BaseAmount", listed)
	taxes(line)
	add(add(line, "Item"), "Name", "Abonelik")
	money(add(line, "Price"), "PriceAmount", listed)
	return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def validate(xml, path, original):
	parser = ET.XMLParser(resolve_entities=False, no_network=True)
	root = ET.fromstring(xml, parser)
	ET.XMLSchema(ET.parse(path, parser)).assertValid(root)
	extension = root.find("ext:UBLExtensions/ext:UBLExtension/ext:ExtensionContent", namespaces=NS)
	if extension.find("ds:Signature[@Id='Seal']//xades:QualifyingProperties", namespaces=NS) is None:
		raise ValueError("Missing XAdES seal")
	extension.clear()
	if ET.tostring(root, method="c14n") != ET.tostring(ET.fromstring(original, parser), method="c14n"):
		raise ValueError("Invoice changed while signing")
