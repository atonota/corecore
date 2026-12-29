# SPDX-License-Identifier: MIT
import importlib.util
import socketserver
import ssl
import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "invoice_relay.py"
spec = importlib.util.spec_from_file_location("invoice_relay", SOURCE)
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)

OWNER = "1234567890"
INVOICE_UUID = "abcba012-1234-4321-9876-123456789abc"
INVOICE = f"""<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
 xmlns:c="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
 xmlns:a="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2">
 <c:UUID>{INVOICE_UUID}</c:UUID>
 <a:AccountingSupplierParty><a:Party><a:PartyIdentification>
 <c:ID schemeID="VKN">{OWNER}</c:ID>
 </a:PartyIdentification></a:Party></a:AccountingSupplierParty>
</Invoice>""".encode()


def certificate(folder, name):
    folder.mkdir()
    program = "/usr/bin/openssl"
    pid = os.posix_spawn(
        program,
        [
            program,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            f"/CN={name}",
            "-addext",
            f"subjectAltName=DNS:{name}",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-keyout",
            str(folder / "key.pem"),
            "-out",
            str(folder / "cert.pem"),
        ],
        os.environ,
        file_actions=[(os.POSIX_SPAWN_OPEN, 2, os.devnull, os.O_WRONLY, 0)],
    )
    if os.waitpid(pid, 0)[1]:
        raise RuntimeError("Test certificate generation failed")


@contextmanager
def running(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


class InvoiceRelayTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.calls = []
        for name in ("main", "turkey", "operator"):
            directory = self.root / name
            certificate(directory, "localhost")
        for name, peer in (("main", "operator"), ("turkey", "main")):
            folder = self.root / name
            (folder / "peer.pem").write_bytes(
                (self.root / peer / "cert.pem").read_bytes()
            )
        self.remote = self.server("turkey", self.sign)
        self.addCleanup(self.remote.server_close)
        self.forward = self.client("main", "turkey", self.remote)
        local = self.server("main", self.forward)
        self.enterContext(running(local))
        self.post = self.client("operator", "main", local)

    def sign(self, invoice):
        self.calls.append(invoice)
        return 200, {"receipt": "receipt-1"}

    def server(self, name, forward, port=0):
        folder = self.root / name
        service = relay.Delivery(folder / "queue.db", OWNER, forward)
        return relay.listener(("127.0.0.1", port), folder, service, name == "main")

    def client(self, name, peer, server):
        folder = self.root / name
        (folder / "trust.pem").write_bytes((self.root / peer / "cert.pem").read_bytes())
        return relay.Client(f"https://localhost:{server.server_port}", folder)

    def test_main_receives_receipt_once(self):
        self.enterContext(running(self.remote))
        for _ in range(2):
            self.assertEqual(self.post(INVOICE), (200, {"receipt": "receipt-1"}))
        self.assertEqual(self.calls, [INVOICE])
        self.assertEqual(self.post(INVOICE + b" ")[0], 409)
        self.assertEqual(
            self.post(INVOICE.replace(OWNER.encode(), b"9876543210"))[0], 400
        )

    def test_lost_reply_does_not_sign_again(self):
        self.enterContext(running(self.remote))

        def lose_reply(body):
            self.forward(body)
            raise TimeoutError

        local = self.server("main", lose_reply)
        self.enterContext(running(local))
        send = self.client("operator", "main", local)
        self.assertEqual(send(INVOICE), (202, {"pending": INVOICE_UUID}))
        self.assertEqual(
            self.post(b"", "/retry/" + INVOICE_UUID), (200, {"receipt": "receipt-1"})
        )
        self.assertEqual(self.calls, [INVOICE])

    def test_refuses_entities_and_ambiguous_issuers(self):
        for invoice in (
            b'<!DOCTYPE Invoice [<!ENTITY x "fake">]>' + INVOICE,
            INVOICE.replace(b"</a:Party>", b"</a:Party><a:Party/>"),
            INVOICE.replace(b"</c:UUID>", b"</c:UUID><c:UUID/>"),
        ):
            self.assertEqual(self.post(invoice)[0], 400)
        self.assertFalse(self.calls)

    def test_local_seal_connection(self):
        calls = self.calls

        class Seal(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(
                    (self.path, self.rfile.read(int(self.headers["Content-Length"])))
                )
                self.send_response_only(200)
                self.end_headers()
                self.wfile.write(b'{"receipt":"signed"}')

        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = str(Path(directory).name + "/gib.sock")
            with running(socketserver.UnixStreamServer(path, Seal)):
                self.assertEqual(
                    relay.LocalSigner(path)(INVOICE), (200, {"receipt": "signed"})
                )
        self.assertEqual(self.calls, [("/invoices", INVOICE)])

    def test_missing_client_identity_is_rejected(self):
        self.enterContext(running(self.remote))
        self.forward.context = ssl.create_default_context(
            cafile=self.root / "turkey/cert.pem"
        )
        with self.assertRaises(OSError):
            self.forward(INVOICE)
        self.assertFalse(self.calls)

    def test_manual_retry_after_outage_and_restart(self):
        port = self.remote.server_port
        self.remote.server_close()
        self.assertEqual(self.post(INVOICE), (202, {"pending": INVOICE_UUID}))
        self.assertFalse(self.calls)
        self.enterContext(running(self.server("turkey", self.sign, port)))
        restarted = self.server("main", self.forward)
        self.enterContext(running(restarted))
        retry = self.client("operator", "main", restarted)
        self.assertEqual(
            retry(b"", "/retry/" + INVOICE_UUID), (200, {"receipt": "receipt-1"})
        )
        self.assertEqual(self.calls, [INVOICE])
