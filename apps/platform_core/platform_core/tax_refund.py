"""Line refund: record the refund of chosen invoice lines once per idempotency key (AJA-1758).

The result follows the TaxResult schema in contracts/tax_result.openapi.json (AJA-1756) with
`operation` "refund". The key rules follow contracts/idempotency.md (AJA-1749), sections 1, 4 and 5.

A refund reads the frozen invoice copy (`invoice`) of a purchase result. It never calculates tax
again, so a later rate change cannot move the refunded amount. Refund amounts are positive.

The ledger keeps the refund records and the accounting entries. One ledger stands for one
institution: a key of another institution lives in another ledger and is unknown here. This
module holds the rule only. `RefundLedger` keeps its records in memory and its lock orders the
requests of one process. The database-backed store, which also orders requests across processes
(section 6), belongs to the shared idempotency layer.

Amounts are Decimal and leave as decimal text. A float never takes part.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

KEY_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class IdempotencyKeyMissingError(ValueError):
	"""The key is missing or is not a lowercase UUID 4 (idempotency.md, section 1)."""


class IdempotencyKeyReusedError(ValueError):
	"""The same key came with other content (idempotency.md, section 5)."""


def _money(amount: Decimal, currency: str) -> dict[str, str]:
	return {"value": f"{amount:.2f}", "currency": currency}


def _total(lines: Sequence[Mapping[str, Any]], field: str) -> Decimal:
	return sum((Decimal(line[field]["value"]) for line in lines), Decimal(0))


class RefundLedger:
	"""Refund records by idempotency key, plus one accounting entry per recorded refund."""

	def __init__(self) -> None:
		self.refunds: dict[str, dict[str, Any]] = {}
		self.entries: list[dict[str, Any]] = []
		# Guards the check and the write of one refund inside this process.
		self.lock = threading.RLock()

	def refunded_line_ids(self, invoice_number: str) -> set[str]:
		return {
			line_id
			for record in self.refunds.values()
			if record["invoice_number"] == invoice_number
			for line_id in record["line_ids"]
		}

	def refunded_gross(self, invoice_number: str) -> str:
		"""Sum of the accounting entries for this invoice, as decimal text."""
		total = sum(
			(
				Decimal(entry["gross"]["value"])
				for entry in self.entries
				if entry["invoice_number"] == invoice_number
			),
			Decimal(0),
		)
		return f"{total:.2f}"

	def remaining_gross(self, purchase: Mapping[str, Any]) -> str:
		"""Invoice gross minus every recorded refund, as decimal text."""
		invoice = purchase["invoice"]
		left = Decimal(invoice["totals"]["gross"]["value"]) - Decimal(
			self.refunded_gross(invoice["invoice_number"])
		)
		return f"{left:.2f}"


def refund(
	purchase: Mapping[str, Any],
	line_ids: Sequence[str],
	*,
	idempotency_key: str | None,
	ledger: RefundLedger,
	refund_number: str,
	issued_on: str,
) -> dict[str, Any]:
	"""Refund the given lines of an invoiced purchase. The same key records the refund once.

	The same key with the same invoice and lines returns the first result and writes nothing.
	`refund_number` and `issued_on` name the refund document; a repeat keeps the first ones.
	"""
	if not isinstance(idempotency_key, str) or not KEY_PATTERN.fullmatch(idempotency_key):
		raise IdempotencyKeyMissingError("idempotency key must be a lowercase UUID 4")
	invoice = purchase.get("invoice")
	if purchase.get("operation") != "purchase" or invoice is None:
		raise ValueError("only an invoiced purchase can be refunded")
	# A string is a sequence of letters. "AB" must not read as lines A and B.
	if isinstance(line_ids, (str, bytes, bytearray)) or not isinstance(line_ids, Sequence):
		raise ValueError("line_ids must be a list of line ids")
	if not all(isinstance(line_id, str) for line_id in line_ids):
		raise ValueError("each line id must be a string")
	wanted = list(line_ids)
	if not wanted:
		raise ValueError("a refund needs at least one line")
	if len(set(wanted)) != len(wanted):
		raise ValueError("a line is listed twice")

	invoice_number = invoice["invoice_number"]
	content = json.dumps({"invoice_number": invoice_number, "line_ids": sorted(wanted)}, sort_keys=True)
	digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
	# One request at a time: the key check, the line check and both writes are one step.
	# Two requests that arrive together would otherwise both pass the checks and both write.
	with ledger.lock:
		known = ledger.refunds.get(idempotency_key)
		if known is not None:
			if known["digest"] != digest:
				raise IdempotencyKeyReusedError("this idempotency key was used for another refund")
			return copy.deepcopy(known["result"])

		if not (refund_number or "").strip():
			raise ValueError("a refund needs a document number")
		if not DATE_PATTERN.fullmatch(issued_on or ""):
			raise ValueError("issued_on must be a YYYY-MM-DD date")
		date.fromisoformat(issued_on)
		invoice_ids = [line["line_id"] for line in invoice["lines"]]
		if len(set(invoice_ids)) != len(invoice_ids):
			raise ValueError("the invoice repeats a line id, so a line id is not a single line")
		by_id = {line["line_id"]: line for line in invoice["lines"]}
		unknown = [line_id for line_id in wanted if line_id not in by_id]
		if unknown:
			raise ValueError(f"lines are not on the invoice: {unknown}")
		taken = ledger.refunded_line_ids(invoice_number).intersection(wanted)
		if taken:
			raise ValueError(f"lines are already refunded: {sorted(taken)}")

		currency = invoice["currency"]
		# Keep the invoice order. The contract lets no line with unknown tax onto an invoice.
		lines = [copy.deepcopy(line) for line in invoice["lines"] if line["line_id"] in wanted]
		net, tax = _total(lines, "net"), _total(lines, "tax")
		totals = {
			"net": _money(net, currency),
			"tax": _money(tax, currency),
			"gross": _money(net + tax, currency),
		}
		refund_result = {
			"operation": "refund",
			"idempotency_key": idempotency_key,
			"billing_country": purchase["billing_country"],
			"currency": currency,
			"lines": lines,
			"totals": totals,
			"invoice": {
				"invoice_number": refund_number.strip(),
				"issued_on": issued_on,
				"currency": currency,
				"lines": copy.deepcopy(lines),
				"totals": copy.deepcopy(totals),
			},
		}
		ledger.refunds[idempotency_key] = {
			"digest": digest,
			"invoice_number": invoice_number,
			"line_ids": tuple(wanted),
			"result": copy.deepcopy(refund_result),
		}
		ledger.entries.append(
			{
				"entry_type": "refund",
				"idempotency_key": idempotency_key,
				"invoice_number": invoice_number,
				"refund_number": refund_number.strip(),
				"issued_on": issued_on,
				**copy.deepcopy(totals),
			}
		)
		return refund_result
