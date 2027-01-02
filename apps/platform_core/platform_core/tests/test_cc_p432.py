# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish date assertions intentionally contain the dotless letter.
"""CC-P432: deliver browser notifications through the standard Web Push protocol.

Expected behaviour comes from task CC-P432 and `contracts/platform_core-notifications.openapi.yaml`:

- CC-P432-A: a subscribed member gets a notification. The push service receives a VAPID-signed
  (RFC 8292) and aes128gcm-encrypted (RFC 8291) message.
- CC-P432-B: the push service answers that the subscription has ended. The subscription is deleted.
- CC-P432-C: the site has no VAPID signing key. Web push stays off; in-app and e-mail still work.

Each test opens its own `cc-p432` trial site and a local fake push server on 127.0.0.1.
"""

from __future__ import annotations

import base64
import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from platform_core.tests.test_cc_p362 import SAMPLE_DUE_DATE, CcP362TrialSite

PUSH_ORIGIN = "https://push.cc-p432.example.test"
ENDPOINT = PUSH_ORIGIN + "/v1/subscriptions/browser-432"
VAPID_SUBJECT = "mailto:push@cc-p432.example.test"
MEMBER = "uye@cc-p432.example.test"
RECORD = ("ToDo", "CC-P432-TASK-1")


def b64url(raw: bytes) -> str:
	return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unb64url(text: str) -> bytes:
	return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def public_bytes(private_key) -> bytes:
	return private_key.public_key().public_bytes(
		serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
	)


class FakePushServer:
	"""Local push service that verifies the VAPID signature and decrypts each message."""

	def __init__(self, ua_key, auth_secret: bytes) -> None:
		self.ua_key = ua_key
		self.auth_secret = auth_secret
		self.answer_status = 201
		self.messages: list[dict] = []
		server = self

		class Handler(BaseHTTPRequestHandler):
			def do_POST(self) -> None:
				body = self.rfile.read(int(self.headers["Content-Length"]))
				server.messages.append(server.open_message(self.headers, body, self.path))
				self.send_response(server.answer_status)
				self.end_headers()

			def log_message(self, *_args) -> None:
				return None

		self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

	def close(self) -> None:
		self.httpd.shutdown()
		self.httpd.server_close()

	def post(self, url: str, headers: dict, body: bytes, timeout: float) -> int:
		connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=timeout)
		try:
			connection.request("POST", urlsplit(url).path, body=body, headers=headers)
			return connection.getresponse().status
		finally:
			connection.close()

	def open_message(self, headers, body: bytes, path: str) -> dict:
		scheme, _space, params = headers["Authorization"].partition(" ")
		fields = dict(part.strip().split("=", 1) for part in params.split(","))
		header_b64, claims_b64, signature_b64 = fields["t"].split(".")
		signature = unb64url(signature_b64)
		vapid_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64url(fields["k"]))
		vapid_key.verify(
			encode_dss_signature(int.from_bytes(signature[:32]), int.from_bytes(signature[32:])),
			f"{header_b64}.{claims_b64}".encode("ascii"),
			ec.ECDSA(hashes.SHA256()),
		)
		salt, record_size, key_id_length = body[:16], int.from_bytes(body[16:20]), body[20]
		sender_public = body[21 : 21 + key_id_length]
		sender_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_public)
		shared = self.ua_key.exchange(ec.ECDH(), sender_key)
		key_info = b"WebPush: info\x00" + public_bytes(self.ua_key) + sender_public
		ikm = HKDF(hashes.SHA256(), 32, self.auth_secret, key_info).derive(shared)
		cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
		nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
		plaintext = AESGCM(cek).decrypt(nonce, body[21 + key_id_length :], None)
		return {
			"scheme": scheme,
			"jwt_header": json.loads(unb64url(header_b64)),
			"claims": json.loads(unb64url(claims_b64)),
			"content_encoding": headers["Content-Encoding"],
			"ttl": headers.get("TTL"),
			"record_size": record_size,
			"path": path,
			"padding_delimiter": plaintext[-1],
			"payload": json.loads(plaintext[:-1].rstrip(b"\x00")),
			"raw_body": body,
		}


class TestCCP432StandardWebPush(unittest.TestCase):
	"""Acceptance tests for CC-P432 on isolated `cc-p432` trial sites."""

	def setUp(self) -> None:
		self.vapid_key = ec.generate_private_key(ec.SECP256R1())
		ua_key = ec.generate_private_key(ec.SECP256R1())
		auth_secret = b"cc-p432-auth-16b"
		self.push_server = FakePushServer(ua_key, auth_secret)
		self.addCleanup(self.push_server.close)
		self.site = CcP362TrialSite(site_name="cc-p432.example.test", provider_setting="standard")
		self.site.conf["web_push_vapid_private_key"] = b64url(
			self.vapid_key.private_numbers().private_value.to_bytes(32)
		)
		self.site.conf["web_push_vapid_subject"] = VAPID_SUBJECT
		self.site.add_member(MEMBER, language="tr", email_enabled=1)
		self.site.grant_record_read(*RECORD, MEMBER)
		self.modules = self.site.activate(self)
		self.modules.web_push.PUSH_HTTP_POST = self.push_server.post
		self.site.sign_in(MEMBER)
		self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=ENDPOINT,
			keys={"p256dh": b64url(public_bytes(ua_key)), "auth": b64url(auth_secret)},
		)

	def notify(self, event_key: str):
		return self.modules.notification_email.deliver_notification(
			recipient=MEMBER,
			event_key=event_key,
			event_type="assignment",
			notification=self.modules.notification_email.TASK_ASSIGNED,
			args={"title": "Sozlesme Onayi", "due_date": SAMPLE_DUE_DATE},
			record=RECORD,
		)

	def test_cc_p432_a_subscribed_member_gets_signed_and_encrypted_push(self) -> None:
		"""CC-P432-A: the fake push server receives a valid signed and encrypted message."""
		status = self.site.call_endpoint(self.modules.api.get_web_push_status)
		self.assertEqual(status["vapid_public_key"], b64url(public_bytes(self.vapid_key)))
		delivery = self.notify("p432-a")

		self.assertIn("web_push", delivery.delivered_channels)
		self.assertEqual(len(self.push_server.messages), 1)
		received = self.push_server.messages[0]
		self.assertEqual(received["scheme"], "vapid")
		self.assertEqual(received["jwt_header"], {"typ": "JWT", "alg": "ES256"})
		self.assertEqual(received["claims"]["aud"], PUSH_ORIGIN)
		self.assertEqual(received["claims"]["sub"], VAPID_SUBJECT)
		self.assertEqual(received["content_encoding"], "aes128gcm")
		self.assertEqual(received["path"], urlsplit(ENDPOINT).path)
		self.assertEqual(received["padding_delimiter"], 2)
		self.assertGreater(int(received["ttl"]), 0)
		payload = received["payload"]
		self.assertEqual(payload["title"], "Yeni iş: Sozlesme Onayi")
		self.assertIn("27 Aralık 2026", payload["body"])
		self.assertEqual(payload["lang"], "tr")
		self.assertEqual(payload["data"]["record_type"], "ToDo")
		self.assertEqual(payload["data"]["record_name"], "CC-P432-TASK-1")
		self.assertNotIn(b"Sozlesme Onayi", received["raw_body"])

	def test_cc_p432_b_push_service_reports_gone_subscription_is_deleted(self) -> None:
		"""CC-P432-B: the push service answers 410 Gone. The subscription is deleted."""
		self.push_server.answer_status = 410

		delivery = self.notify("p432-b")

		self.assertNotIn("web_push", delivery.delivered_channels)
		self.assertEqual(len(self.push_server.messages), 1)
		self.assertEqual(self.site.tables["PLT Web Push Subscription"], {})

	def test_cc_p432_c_without_signing_key_push_stays_off_and_other_channels_work(self) -> None:
		"""CC-P432-C: no VAPID private key. Push stays off; in-app and e-mail are delivered."""
		del self.site.conf["web_push_vapid_private_key"]

		delivery = self.notify("p432-c")

		self.assertNotIn("web_push", delivery.allowed_channels)
		self.assertEqual(self.push_server.messages, [])
		self.assertEqual(set(delivery.delivered_channels), {"in_app", "email"})
		self.assertEqual(len(self.site.email_outbox), 1)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)


if __name__ == "__main__":
	unittest.main()
