# SPDX-License-Identifier: MIT
"""Procurement exchange contracts. The site supplies its own catalog transport."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Protocol

from defusedxml import ElementTree
from defusedxml.common import DTDForbidden


@dataclass(frozen=True, slots=True)
class ClassificationCode:
	system: str
	code: str

	def __post_init__(self) -> None:
		if self.system not in ("UNSPSC", "HS", "GTİP", "NACE"):
			raise ValueError("Unknown classification system")
		if not isinstance(self.code, str) or not self.code.strip():
			raise ValueError("Missing classification code")


@dataclass(frozen=True, slots=True)
class OrderLine:
	supplier_part_id: str
	quantity: Decimal
	classification: ClassificationCode


class ProcurementAdapter(Protocol):
	def send_catalog(self, catalog: bytes) -> None:
		"""Send a catalog already encoded in the network's format."""
		...

	def receive_order(self, document: bytes) -> tuple[OrderLine, ...]:
		"""Decode a single purchase order."""
		...


class CxmlAdapter:
	def __init__(self, send_catalog: Callable[[bytes], None]):
		self._send_catalog = send_catalog

	def send_catalog(self, catalog: bytes) -> None:
		self._send_catalog(catalog)

	def receive_order(self, document: bytes) -> tuple[OrderLine, ...]:
		try:
			root = ElementTree.fromstring(document, forbid_dtd=True)
		except DTDForbidden as exc:
			raise ValueError("DOCTYPE is forbidden in purchase orders") from exc
		except (ElementTree.ParseError, LookupError) as exc:
			raise ValueError("Invalid cXML document") from exc

		orders = root.findall("Request/OrderRequest")
		if root.tag != "cXML" or len(orders) != 1:
			raise ValueError("Expected one cXML purchase order")
		line_nodes = orders[0].findall("ItemOut")
		if not line_nodes:
			raise ValueError("Missing order lines")
		return tuple(self._line(line_node) for line_node in line_nodes)

	@staticmethod
	def _line(line_node) -> OrderLine:
		part = line_node.findtext("ItemID/SupplierPartID", "").strip()
		codes = line_node.findall("ItemDetail/Classification")
		if not part or len(codes) != 1:
			raise ValueError("Expected a supplier part and one classification per line")
		try:
			quantity = Decimal(line_node.get("quantity", ""))
		except InvalidOperation as exc:
			raise ValueError("Invalid order quantity") from exc
		if not quantity.is_finite() or quantity <= 0:
			raise ValueError("Invalid order quantity")
		code = codes[0]
		return OrderLine(
			part, quantity, ClassificationCode(code.get("domain", ""), (code.text or "").strip())
		)
