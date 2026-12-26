# SPDX-License-Identifier: MIT
"""Single-issuer UBL delivery. Each host owns its database and TLS identities."""

import json
import os
import re
import socket
import sqlite3
import ssl
import threading
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
from xml.parsers import expat

LIMIT = 5 * 1024 * 1024
UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
ROOT = (UBL + "Invoice-2}Invoice",)
BASIC = UBL + "CommonBasicComponents-2}"
AGGREGATE = UBL + "CommonAggregateComponents-2}"
SUPPLIER = ROOT + (AGGREGATE + "AccountingSupplierParty",)
PARTY = SUPPLIER + (AGGREGATE + "Party",)
TAX_ID = PARTY + (AGGREGATE + "PartyIdentification", BASIC + "ID")
INVOICE_ID = ROOT + (BASIC + "UUID",)


def refuse(*args):
    raise ValueError("Invalid invoice")


def invoice_id(invoice, owner):
    parser = expat.ParserCreate(encoding="UTF-8", namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    path = []
    fields = {}
    captured = None

    def start(name, attributes):
        nonlocal captured
        captured = None
        if len(path) >= 64 or tuple(path) in (INVOICE_ID, TAX_ID):
            refuse()
        path.append(name)
        current = tuple(path)
        if current == TAX_ID and attributes.get("schemeID") not in ("VKN", "TCKN"):
            return
        if current in (SUPPLIER, PARTY, TAX_ID, INVOICE_ID):
            if current in fields:
                refuse()
            fields[current] = []
            if current in (TAX_ID, INVOICE_ID):
                captured = fields[current]

    def characters(fragment):
        if captured is not None:
            captured.append(fragment)

    def end(name):
        nonlocal captured
        captured = None
        path.pop()

    parser.StartElementHandler = start
    parser.CharacterDataHandler = characters
    parser.EndElementHandler = end
    parser.Parse(invoice.decode("utf-8"), True)
    if "".join(fields.get(TAX_ID, ())) != owner:
        refuse()
    return str(UUID("".join(fields.get(INVOICE_ID, ()))))


class Client:
    def __init__(self, origin, folder):
        url = urlsplit(origin)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError("Expected an HTTPS origin")
        self.host, self.port = url.hostname, url.port
        self.context = ssl.create_default_context(cafile=folder / "trust.pem")
        self.context.load_cert_chain(folder / "cert.pem", folder / "key.pem")

    def __call__(self, invoice, path="/invoices"):
        with closing(
            HTTPSConnection(self.host, self.port, context=self.context, timeout=20)
        ) as conn:
            conn.request("POST", path, invoice, {"Content-Type": "application/xml"})
            response = conn.getresponse()
            return response.status, json.loads(response.read(4097))


class LocalSigner(HTTPConnection):
    """The seal driver and GIB configuration never leave the Turkish host."""

    def __init__(self, path):
        super().__init__("localhost", timeout=15)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)

    def __call__(self, invoice):
        with closing(self):
            self.request(
                "POST", "/invoices", invoice, {"Content-Type": "application/xml"}
            )
            response = self.getresponse()
            return response.status, json.loads(response.read(4097))


class Delivery:
    def __init__(self, database, owner, forward):
        if not re.fullmatch(r"[0-9]{10,11}", owner):
            raise ValueError("Invalid issuer")
        self.database, self.owner, self.forward = database, owner, forward
        self.lock = threading.Lock()
        with closing(sqlite3.connect(database)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS invoices "
                "(id TEXT PRIMARY KEY, body BLOB NOT NULL, receipt TEXT)"
            )

    def submit(self, invoice):
        try:
            key = invoice_id(invoice, self.owner)
        except (ValueError, expat.ExpatError):
            return 400, {}
        return self.deliver(key, invoice)

    def deliver(self, key, invoice=None):
        with self.lock, closing(sqlite3.connect(self.database)) as db:
            if invoice is not None:
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO invoices VALUES (?, ?, NULL)",
                        (key, invoice),
                    )
            row = db.execute(
                "SELECT body, receipt FROM invoices WHERE id = ?", (key,)
            ).fetchone()
            if not row:
                return 404, {}
            body, receipt = row
            if invoice is None and invoice_id(body, self.owner) != key:
                return 409, {}
            if invoice is not None and body != invoice:
                return 409, {}
            if receipt is None:
                try:
                    status, reply = self.forward(body)
                    receipt_id = (
                        reply.get("receipt") if isinstance(reply, dict) else None
                    )
                    if (
                        status == 200
                        and isinstance(receipt_id, str)
                        and 0 < len(receipt_id.strip()) <= 512
                    ):
                        receipt = receipt_id
                    elif status in (400, 409):
                        return status, {}
                except (OSError, HTTPException, ValueError):
                    pass
                if receipt is None:
                    return 202, {"pending": key}
                with db:
                    db.execute(
                        "UPDATE invoices SET receipt = ? WHERE id = ?", (receipt, key)
                    )
            return 200, {"receipt": receipt}


def listener(address, folder, service, allow_retry):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    context.load_verify_locations(folder / "peer.pem")
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.verify_mode = ssl.CERT_REQUIRED

    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            try:
                super().handle()
            except (ssl.SSLError, ConnectionError):
                return

        def log_message(self, *args):
            # Do not copy customer identifiers or request lines into logs.
            pass

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "-1"))
                if not 0 <= length <= LIMIT or "Transfer-Encoding" in self.headers:
                    raise ValueError
                if self.path == "/invoices" and length:
                    invoice = self.rfile.read(length)
                    if len(invoice) != length:
                        raise ValueError
                    status, reply = service.submit(invoice)
                elif allow_retry and self.path.startswith("/retry/") and not length:
                    status, reply = service.deliver(str(UUID(self.path[7:])))
                else:
                    status, reply = 404, {}
            except ValueError:
                status, reply = 400, {}
            except sqlite3.Error:
                status, reply = 503, {}
            body = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Server(ThreadingHTTPServer):
        def get_request(self):
            sock, peer = super().get_request()
            sock.settimeout(25)
            return context.wrap_socket(
                sock, server_side=True, do_handshake_on_connect=False
            ), peer

    return Server(address, Handler)


if __name__ == "__main__":
    os.umask(0o077)
    role = os.environ["ROLE"]
    if role not in ("main", "turkey"):
        raise ValueError("Unknown role")
    target = (
        Client(os.environ["TARGET"], Path("/keys/out"))
        if role == "main"
        else LocalSigner("/keys/sign/gib.sock")
    )
    delivery = Delivery("/data/queue.db", os.environ["ISSUER"], target)
    with listener(("", 8443), Path("/keys/in"), delivery, role == "main") as server:
        server.serve_forever()
