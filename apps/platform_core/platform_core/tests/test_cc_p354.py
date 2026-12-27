# SPDX-License-Identifier: MIT
"""CC-P354: a panel upload is saved only after the virus scanner says it is clean.

Expected behaviour comes from task CC-P354 and G-48:

- CC-P354-A: a clean file is uploaded. The file is saved.
- CC-P354-B: an infected file is uploaded. The file is deleted and a record is opened.
- CC-P354-C: the scanner is down. The file is refused.
- Until the scan ends, the file waits in quarantine and nobody can download it.

The test runs on a separate test site through `dev/bin/test`. A panel account (Website User) sends
a real HTTP request (rule D-6). The scanner is a fake ClamAV daemon in a local thread. It speaks
the real `zINSTREAM` protocol, so the product's own `ClamdScanner` connection is tested too.
"""

import io
import socket
import socketserver
import struct
import threading
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

from platform_core.access import upload_scan

METHOD = "/api/method/platform_core.api.panel_upload.upload_scanned_file"
# Plain made-up bytes that the fake scanner treats as a virus. No real malware sample is used.
MALWARE_MARKER = b"CC-P354-FAKE-MALWARE-MARKER"
THREAT_NAME = "CC-P354.Fake.Marker"


class FakeClamd(socketserver.ThreadingTCPServer):
	"""A local stand-in for a ClamAV daemon. It answers `zINSTREAM` like clamd does."""

	allow_reuse_address = True
	daemon_threads = True

	def __init__(self):
		super().__init__(("127.0.0.1", 0), FakeClamdHandler)
		self.scanned: list[bytes] = []

	@property
	def port(self) -> int:
		return self.server_address[1]


class FakeClamdHandler(socketserver.BaseRequestHandler):
	def _read_exact(self, size: int) -> bytes:
		received = b""
		while len(received) < size:
			part = self.request.recv(size - len(received))
			if not part:
				raise ConnectionError("closed")
			received += part
		return received

	def handle(self):
		if self._read_exact(len(b"zINSTREAM\0")) != b"zINSTREAM\0":
			self.request.sendall(b"UNKNOWN COMMAND\0")
			return
		content = b""
		while length := struct.unpack(">I", self._read_exact(4))[0]:
			content += self._read_exact(length)
		self.server.scanned.append(content)
		if MALWARE_MARKER in content:
			self.request.sendall(f"stream: {THREAT_NAME} FOUND\0".encode())
		else:
			self.request.sendall(b"stream: OK\0")


def closed_port() -> int:
	"""A local port where nothing listens, like a stopped scanner."""
	with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
		probe.bind(("127.0.0.1", 0))
		return probe.getsockname()[1]


class TestCCP354ScannedPanelUpload(IntegrationTestCase):
	def setUp(self):
		self.created_users: list[str] = []
		self.quarantine = Path(frappe.get_site_path("private", upload_scan.QUARANTINE_FOLDER)).resolve()
		self.scanner = FakeClamd()
		thread = threading.Thread(target=self.scanner.serve_forever, daemon=True)
		thread.start()
		self.addCleanup(self.scanner.server_close)
		self.addCleanup(self.scanner.shutdown)

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.local.request = None
		# The test client reads committed rows, so the users, files and incidents were committed.
		for user in self.created_users:
			for name in frappe.get_all("File", filters={"owner": user}, pluck="name"):
				frappe.delete_doc("File", name, ignore_permissions=True, force=True)
			# Incidents refuse deletion through the document. The test removes its own rows directly.
			frappe.db.delete(upload_scan.INCIDENT_DOCTYPE, {"uploaded_by": user})
			frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		frappe.db.commit()

	def panel_account(self) -> tuple[str, dict]:
		"""A committed panel account (Website User, no desk role) that signs requests with an API key."""
		email = f"cc-p354-{frappe.generate_hash(length=8)}@example.com"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "Panel", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		self.assertEqual(user.user_type, "Website User")
		api_key = frappe.generate_hash(length=15)
		api_secret = frappe.generate_hash(length=15)
		user.api_key = api_key
		user.api_secret = api_secret
		user.save(ignore_permissions=True)
		self.created_users.append(email)
		return email, {"Authorization": f"token {api_key}:{api_secret}"}

	def upload(self, headers: dict, file_name: str, content: bytes):
		frappe.db.commit()
		return make_request(
			target=get_test_client().post,
			args=(METHOD,),
			kwargs={
				"base_url": f"http://{frappe.local.site}",
				"data": {"file": (io.BytesIO(content), file_name), "is_private": "1"},
				"content_type": "multipart/form-data",
				"headers": headers,
			},
		)

	def scanner_on(self, port: int):
		return patch.object(
			upload_scan,
			"configured_scanner",
			lambda: upload_scan.ClamdScanner("127.0.0.1", port, timeout=2),
		)

	def held_files(self) -> list[Path]:
		return list(self.quarantine.iterdir()) if self.quarantine.is_dir() else []

	def test_cc_p354_a_clean_panel_upload_is_saved(self):
		user, headers = self.panel_account()
		file_name = f"cc-p354-{frappe.generate_hash(length=8)}.txt"
		with self.scanner_on(self.scanner.port):
			response = self.upload(headers, file_name, b"clean report")
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
		self.assertEqual(self.scanner.scanned, [b"clean report"])
		saved = response.json["message"]
		self.assertEqual(saved["file_name"], file_name)
		self.assertTrue(saved["is_private"])
		document = frappe.get_doc("File", saved["file_id"])
		self.assertEqual(document.owner, user)
		self.assertEqual(Path(document.get_full_path()).read_bytes(), b"clean report")
		self.assertEqual(self.held_files(), [])

	def test_cc_p354_a_file_waits_in_quarantine_until_the_scan_is_clean(self):
		user, _headers = self.panel_account()
		file_name = f"cc-p354-{frappe.generate_hash(length=8)}.txt"
		seen = {}
		test = self

		class ProbeScanner:
			def scan(self, path: Path):
				# While the scan runs there is no File record, so no download route can serve it.
				seen["file_record"] = frappe.db.exists("File", {"file_name": file_name})
				seen["held_bytes"] = path.read_bytes()
				resolved = path.resolve()
				for folder in (frappe.get_site_path("public"), frappe.get_site_path("private", "files")):
					test.assertFalse(resolved.is_relative_to(Path(folder).resolve()))
				return upload_scan.ScanResult(upload_scan.ScanOutcome.CLEAN)

		frappe.set_user(user)
		with patch.object(upload_scan, "configured_scanner", ProbeScanner):
			saved = upload_scan.default_scanned_upload_service().upload(file_name=file_name, content=b"held")
		self.assertFalse(seen["file_record"])
		self.assertEqual(seen["held_bytes"], b"held")
		self.assertTrue(frappe.db.exists("File", saved.file_id))
		self.assertEqual(self.held_files(), [])

	def test_cc_p354_b_infected_upload_is_deleted_and_recorded(self):
		user, headers = self.panel_account()
		file_name = f"cc-p354-{frappe.generate_hash(length=8)}.txt"
		content = b"invoice " + MALWARE_MARKER
		with self.scanner_on(self.scanner.port):
			response = self.upload(headers, file_name, content)
		self.assertEqual(response.status_code, 422, response.get_data(as_text=True)[:300])
		self.assertFalse(frappe.db.exists("File", {"file_name": file_name}))
		self.assertEqual(self.held_files(), [])
		incidents = frappe.get_all(
			upload_scan.INCIDENT_DOCTYPE,
			filters={"uploaded_by": user},
			fields=["file_name", "signature", "file_size", "content_hash"],
		)
		self.assertEqual(len(incidents), 1)
		self.assertEqual(incidents[0].file_name, file_name)
		self.assertEqual(incidents[0].signature, THREAT_NAME)
		self.assertEqual(incidents[0].file_size, len(content))
		self.assertEqual(len(incidents[0].content_hash), 64)

	def test_cc_p354_c_scanner_down_rejects_the_file(self):
		user, headers = self.panel_account()
		file_name = f"cc-p354-{frappe.generate_hash(length=8)}.txt"
		with self.scanner_on(closed_port()):
			response = self.upload(headers, file_name, b"clean report")
		self.assertEqual(response.status_code, 503, response.get_data(as_text=True)[:300])
		self.assertFalse(frappe.db.exists("File", {"file_name": file_name}))
		self.assertFalse(frappe.db.exists(upload_scan.INCIDENT_DOCTYPE, {"uploaded_by": user}))
		self.assertEqual(self.held_files(), [])

	def test_cc_p354_c_site_without_a_scanner_rejects_the_file(self):
		_user, headers = self.panel_account()
		file_name = f"cc-p354-{frappe.generate_hash(length=8)}.txt"
		self.assertFalse(frappe.conf.get("upload_scanner_host"))
		response = self.upload(headers, file_name, b"clean report")
		self.assertEqual(response.status_code, 503, response.get_data(as_text=True)[:300])
		self.assertFalse(frappe.db.exists("File", {"file_name": file_name}))
		self.assertEqual(self.scanner.scanned, [])

	def test_cc_p354_incident_cannot_be_changed_or_deleted(self):
		user, headers = self.panel_account()
		with self.scanner_on(self.scanner.port):
			self.upload(headers, f"cc-p354-{frappe.generate_hash(length=8)}.txt", MALWARE_MARKER)
		name = frappe.get_all(upload_scan.INCIDENT_DOCTYPE, filters={"uploaded_by": user}, pluck="name")[0]
		incident = frappe.get_doc(upload_scan.INCIDENT_DOCTYPE, name)
		incident.signature = "changed"
		with self.assertRaises(frappe.PermissionError):
			incident.save(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(upload_scan.INCIDENT_DOCTYPE, name, ignore_permissions=True)
