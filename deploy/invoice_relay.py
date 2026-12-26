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
from xml.etree import ElementTree

LIMIT = 5 * 1024 * 1024
NS = {
    "a": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "c": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}


def invoice_id(data, owner):
    text = data.decode("utf-8")
    if "<!DOCTYPE" in text or "\x00" in text:
        raise ValueError
    root = ElementTree.fromstring(data, parser=ElementTree.XMLParser(encoding="utf-8"))
    if root.tag != "{urn:oasis:names:specification:ubl:schema:xsd:Invoice-2}Invoice":
        raise ValueError
    (supplier,) = root.findall("a:AccountingSupplierParty", NS)
    (party,) = supplier.findall("a:Party", NS)
    tax_ids = [
        node.text
        for node in party.findall("a:PartyIdentification/c:ID", NS)
        if node.get("schemeID") in ("VKN", "TCKN")
    ]
    if tax_ids != [owner]:
        raise ValueError
    (key,) = root.findall("c:UUID", NS)
    return str(UUID(key.text or ""))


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

    def __call__(self, data, path="/invoices"):
        with closing(
            HTTPSConnection(self.host, self.port, context=self.context, timeout=20)
        ) as conn:
            conn.request("POST", path, data, {"Content-Type": "application/xml"})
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

    def __call__(self, data):
        with closing(self):
            self.request("POST", "/invoices", data, {"Content-Type": "application/xml"})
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

    def submit(self, data):
        try:
            key = invoice_id(data, self.owner)
        except (ValueError, ElementTree.ParseError):
            return 400, {}
        return self.deliver(key, data)

    def deliver(self, key, data=None):
        with self.lock, closing(sqlite3.connect(self.database)) as db:
            if data is not None:
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO invoices VALUES (?, ?, NULL)",
                        (key, data),
                    )
            row = db.execute(
                "SELECT body, receipt FROM invoices WHERE id = ?", (key,)
            ).fetchone()
            if not row:
                return 404, {}
            body, receipt = row
            if data is None and invoice_id(body, self.owner) != key:
                return 409, {}
            if data is not None and body != data:
                return 409, {}
            if receipt is None:
                try:
                    status, result = self.forward(body)
                    value = result.get("receipt") if isinstance(result, dict) else None
                    if (
                        status == 200
                        and isinstance(value, str)
                        and 0 < len(value.strip()) <= 512
                    ):
                        receipt = value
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
                    data = self.rfile.read(length)
                    if len(data) != length:
                        raise ValueError
                    status, result = service.submit(data)
                elif allow_retry and self.path.startswith("/retry/") and not length:
                    status, result = service.deliver(str(UUID(self.path[7:])))
                else:
                    status, result = 404, {}
            except ValueError:
                status, result = 400, {}
            except sqlite3.Error:
                status, result = 503, {}
            body = json.dumps(result).encode()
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
