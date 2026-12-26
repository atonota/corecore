# SPDX-License-Identifier: MIT
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from typing import Protocol


@dataclass(frozen=True)
class Document:
    ettn: str
    invoice: str
    company: str
    customer: str
    tax_id: str
    kind: str


class DeliveryError(Exception):
    pass


class Provider(Protocol):
    def send(self, document: Document) -> bytes:
        """Return XML. Repeated submissions with the same ETTN must be idempotent."""
        ...

    def status(self, ettn: str) -> str: ...

    def pdf(self, ettn: str) -> bytes: ...


class FakeProvider:
    def __init__(self, render: Callable[[str], bytes], *, fail: bool = False):
        self.render = render
        self.fail = fail
        self.sent: dict[str, Document] = {}

    def send(self, document: Document) -> bytes:
        if self.fail:
            raise DeliveryError
        sent = self.sent.setdefault(document.ettn, document)
        fields = "".join(f"<{key}>{escape(field_text)}</{key}>" for key, field_text in vars(sent).items())
        return f'<?xml version="1.0" encoding="utf-8"?><TestDocument>{fields}</TestDocument>'.encode()

    def status(self, ettn: str) -> str:
        return "Sent" if ettn in self.sent else "Unknown"

    def pdf(self, ettn: str) -> bytes:
        document = self.sent[ettn]
        return self.render(
            f"<h1>TEST {escape(document.kind)}</h1><p>{escape(document.invoice)}</p><p>{escape(ettn)}</p>"
        )
