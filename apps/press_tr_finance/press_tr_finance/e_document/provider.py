# SPDX-License-Identifier: MIT
"""Provider contract for e-Fatura and e-Arsiv delivery and the fake provider.

A provider is an accredited integrator that forwards documents to the Revenue Administration.
Real integrators implement ``EDocumentProvider``. This app ships only ``FakeProvider``. It never
opens a network connection, so tests and the trial site use it.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import asdict, dataclass
from html import escape

E_INVOICE = "E-Invoice"
E_ARCHIVE = "E-Archive"
STATUS_PENDING = "Pending"
STATUS_SENDING = "Sending"
STATUS_SENT = "Sent"
STATUS_UNKNOWN = "Unknown"
STATUS_CANCELLED = "Cancelled"
STATUS_REJECTED = "Rejected"
STATUS_DROPPED = "Dropped"
# Provider statuses after which the Sales Invoice may be cancelled.
RESOLVED_STATUSES = frozenset({STATUS_CANCELLED, STATUS_REJECTED})
# Provider statuses that a sent document may have. Any other answer leaves the invoice ``Sending``.
DELIVERED_STATUSES = frozenset({STATUS_SENT, *RESOLVED_STATUSES})


@dataclass(frozen=True)
class EDocument:
	"""One electronic document. ``ettn`` is its universal identifier (ETTN)."""

	ettn: str
	kind: str
	invoice: str
	company: str
	customer: str
	tax_id: str


class ProviderError(Exception):
	"""The provider did not accept the document. The invoice stays in the retry queue."""


class EDocumentProvider(ABC):
	"""Send a document, ask its status and fetch its PDF."""

	@abstractmethod
	def send(self, document: EDocument) -> bytes:
		"""Send the document and return its XML.

		A second call with the same ETTN must not create a second document.
		"""

	@abstractmethod
	def status(self, ettn: str) -> str:
		"""Return the provider status of the document."""

	@abstractmethod
	def pdf(self, ettn: str) -> bytes:
		"""Return the PDF view of the document."""


class FakeProvider(EDocumentProvider):
	"""In-memory provider. ``fail`` makes every send raise ``ProviderError``.

	``received`` lists every ETTN the provider got, also repeated ones. ``sent`` holds one
	document per ETTN, like a real integrator. ``cancel`` and ``reject`` stand for the
	integrator portal, where the e-document is resolved before the Sales Invoice is cancelled.
	"""

	def __init__(self, render_pdf: Callable[[str], bytes], *, fail: bool = False):
		self.render_pdf = render_pdf
		self.fail = fail
		self.sent: dict[str, EDocument] = {}
		self.received: list[str] = []
		self.statuses: dict[str, str] = {}

	def send(self, document: EDocument) -> bytes:
		if self.fail:
			raise ProviderError("The fake provider is set to fail.")
		self.received.append(document.ettn)
		stored = self.sent.setdefault(document.ettn, document)
		fields = "".join(f"<{key}>{escape(field_text)}</{key}>" for key, field_text in asdict(stored).items())
		return f'<?xml version="1.0" encoding="utf-8"?><TestDocument>{fields}</TestDocument>'.encode()

	def status(self, ettn: str) -> str:
		if ettn not in self.sent:
			return STATUS_UNKNOWN
		return self.statuses.get(ettn, STATUS_SENT)

	def cancel(self, ettn: str) -> None:
		self.statuses[ettn] = STATUS_CANCELLED

	def reject(self, ettn: str) -> None:
		self.statuses[ettn] = STATUS_REJECTED

	def pdf(self, ettn: str) -> bytes:
		document = self.sent[ettn]
		return self.render_pdf(
			f"<h1>TEST {escape(document.kind)}</h1><p>{escape(document.invoice)}</p><p>{escape(ettn)}</p>"
		)
