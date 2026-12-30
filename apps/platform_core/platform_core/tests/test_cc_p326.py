# SPDX-License-Identifier: MIT
"""Offline cXML exchange for the cc-p326 test site."""

import unittest
from decimal import Decimal

from platform_core.sdk.procurement import (
	ClassificationCode,
	CxmlAdapter,
	OrderLine,
	ProcurementAdapter,
)


class FakeCxmlAdapter(CxmlAdapter):
	def __init__(self):
		self.catalogs = []
		super().__init__(self.catalogs.append)


def order(system="HS"):
	return f"""<cXML><Request><OrderRequest>
	<ItemOut quantity="2"><ItemID><SupplierPartID>A</SupplierPartID></ItemID>
	<ItemDetail><Classification domain="UNSPSC">44103103</Classification></ItemDetail></ItemOut>
	<ItemOut quantity="1.5"><ItemID><SupplierPartID>B</SupplierPartID></ItemID>
	<ItemDetail><Classification domain="{system}">010121</Classification></ItemDetail></ItemOut>
	</OrderRequest></Request></cXML>"""


class ProcurementTest(unittest.TestCase):
	def setUp(self):
		self.adapter: ProcurementAdapter = FakeCxmlAdapter()

	def test_order_lines_keep_classification(self):
		self.assertEqual(
			self.adapter.receive_order(order().encode()),
			(
				OrderLine("A", Decimal("2"), ClassificationCode("UNSPSC", "44103103")),
				OrderLine("B", Decimal("1.5"), ClassificationCode("HS", "010121")),
			),
		)

	def test_unknown_system_rejects_entire_order(self):
		with self.assertRaises(ValueError):
			ClassificationCode("unknown", "123")
		with self.assertRaises(ValueError):
			self.adapter.receive_order(order("unknown").encode())

	def test_external_entity_rejected_before_order_parsing(self):
		dtd = '<!DOCTYPE cXML [<!ENTITY ext SYSTEM "file:///missing">]>'
		for encoding in ("utf-8", "utf-16"):
			with self.subTest(encoding=encoding), self.assertRaisesRegex(ValueError, "DOCTYPE"):
				self.adapter.receive_order((dtd + order().replace("010121", "&ext;")).encode(encoding))

	def test_catalog_is_sent_only_to_injected_receiver(self):
		self.adapter.send_catalog(b"<cXML/>")
		self.assertEqual(self.adapter.catalogs, [b"<cXML/>"])
		self.assertEqual(FakeCxmlAdapter().catalogs, [])

	def test_local_codes_preserve_text(self):
		for system in ("GTİP", "NACE"):
			self.assertEqual(ClassificationCode(system, "01.21").code, "01.21")

	def test_invalid_order_rejected(self):
		for document in ("<cXML>", "<cXML/>", order().replace("010121", " "), order().replace("1.5", "NaN")):
			with self.subTest(document=document), self.assertRaises(ValueError):
				self.adapter.receive_order(document.encode())
