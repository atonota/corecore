# SPDX-License-Identifier: MIT
"""CC-P222: half-finished resumable uploads end and a manual cleanup removes them.

Expected behaviour from task CC-P222 and `contracts/platform_core-access.openapi.yaml`:

- Every upload session gets an end time when it opens. The session and its chunks live in the
  site's private `resumable_uploads` directory until the upload completes or the cleanup runs.
- After the end time the server refuses a new chunk for the session.
- `purge_expired_file_uploads` is started by hand. Only the "System Manager" role may call it.
  It removes every expired session of the active company site with all of its chunks and leaves
  sessions that have not expired untouched. No scheduled job runs it.
- CC-P222-A: an upload stops halfway and its time runs out. The cleanup removes the session and
  its chunks.
- CC-P222-B: a chunk is sent to an expired session. The server refuses the chunk.
- CC-P222-C: a session has not expired. The cleanup does not touch it.

Each test opens its own "cc-p222" trial directory and site with made-up sample data only.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from platform_core.tests.test_cc_195 import (
	_CC195TrialSandbox,
	_EndpointTransport,
	access_files,
	file_upload_api,
)

PURGE_PATH = "/api/method/platform_core.api.file_upload.purge_expired_file_uploads"
START_TIME = 1_798_000_000


class _CCP222TrialSandbox(_CC195TrialSandbox):
	"""Separate cc-p222 trial area with a clock the test moves forward."""

	def __init__(self, test_case: unittest.TestCase) -> None:
		super().__init__(test_case)
		self._temp_dir = tempfile.TemporaryDirectory(prefix="cc-p222-")
		test_case.addCleanup(self._temp_dir.cleanup)
		self.root_path = Path(self._temp_dir.name)
		self.current_time = START_TIME
		clock_patch = patch.object(access_files, "_now", side_effect=lambda: self.current_time)
		clock_patch.start()
		test_case.addCleanup(clock_patch.stop)

	def advance_past_lifetime(self) -> None:
		self.current_time += access_files.UPLOAD_SESSION_LIFETIME_SECONDS + 1

	def upload_dir(self, site_name: str, upload_id: str) -> Path:
		return self.sites[site_name].site_dir / "private" / access_files.UPLOAD_FOLDER / upload_id

	def purge(self, site_name: str, user: str) -> dict[str, object]:
		with self.request_as(site_name, user, method="POST", path=PURGE_PATH):
			return file_upload_api.purge_expired_file_uploads()


def _open_company(sandbox: _CCP222TrialSandbox, label: str):
	site_name = f"sirket-{label}.ccp222.example.test"
	member = f"uye.{label}@sirket-{label}.ccp222.example.test"
	system_manager = f"yonetici.{label}@sirket-{label}.ccp222.example.test"
	record_name = f"CCP222-{label.upper()}-TODO-0001"
	company = sandbox.create_company_site(site_name)
	company.add_member(member)
	company.add_member(system_manager, "System Manager")
	company.add_record("ToDo", record_name, member)
	return site_name, member, system_manager, record_name, company


def _start(transport: _EndpointTransport, record_name: str, parts: tuple[bytes, ...], name: str) -> str:
	started = transport.start_upload(
		file_name=name,
		chunk_count=len(parts),
		total_size=sum(len(part) for part in parts),
		is_private=True,
		attached_to_doctype="ToDo",
		attached_to_name=record_name,
	)
	return str(started["upload_id"])


class TestCCP222ExpiredUploadCleanup(unittest.TestCase):
	def test_cc_p222_a_cleanup_removes_expired_half_finished_upload_and_chunks(self):
		"""CC-P222-A: an upload stops halfway, its time runs out and the cleanup removes it."""
		sandbox = _CCP222TrialSandbox(self)
		site_name, member, system_manager, record_name, company = _open_company(sandbox, "a")
		parts = (b"CC-P222-A part zero.\n", b"CC-P222-A part one.\n", b"CC-P222-A part two.\n")
		transport = _EndpointTransport(sandbox, site_name, member)
		upload_id = _start(transport, record_name, parts, "yarim-rapor.txt")
		transport.upload_chunk(upload_id=upload_id, chunk_index=0, content=parts[0])
		transport.upload_chunk(upload_id=upload_id, chunk_index=1, content=parts[1])
		session_dir = sandbox.upload_dir(site_name, upload_id)
		self.assertTrue((session_dir / "chunk_0000.part").is_file())
		self.assertTrue((session_dir / "chunk_0001.part").is_file())

		sandbox.advance_past_lifetime()

		# A member without the System Manager role may not start the cleanup.
		with self.assertRaises(sandbox.permission_error):
			sandbox.purge(site_name, member)
		with self.assertRaises(sandbox.permission_error):
			sandbox.purge(site_name, "Guest")
		self.assertTrue(session_dir.is_dir())

		purged = sandbox.purge(site_name, system_manager)

		self.assertEqual(purged, {"removed_uploads": [upload_id], "removed_chunks": 2})
		self.assertFalse(session_dir.exists())
		self.assertEqual(list((session_dir.parent).iterdir()), [])
		self.assertEqual(company.saved_files, [])
		with self.assertRaises(sandbox.permission_error):
			transport.upload_status(upload_id=upload_id)
		# A second run finds nothing left to remove.
		self.assertEqual(sandbox.purge(site_name, system_manager), {"removed_uploads": [], "removed_chunks": 0})

	def test_cc_p222_b_server_refuses_chunk_for_expired_upload(self):
		"""CC-P222-B: a chunk sent to an expired session is refused and never stored."""
		sandbox = _CCP222TrialSandbox(self)
		site_name, member, _system_manager, record_name, company = _open_company(sandbox, "b")
		parts = (b"CC-P222-B part zero.\n", b"CC-P222-B late part one.\n")
		transport = _EndpointTransport(sandbox, site_name, member)
		upload_id = _start(transport, record_name, parts, "gec-parca.txt")
		transport.upload_chunk(upload_id=upload_id, chunk_index=0, content=parts[0])

		sandbox.advance_past_lifetime()

		with self.assertRaises(sandbox.validation_error) as refused:
			transport.upload_chunk(upload_id=upload_id, chunk_index=1, content=parts[1])
		self.assertIn("expired", str(refused.exception))
		session_dir = sandbox.upload_dir(site_name, upload_id)
		self.assertFalse((session_dir / "chunk_0001.part").exists())
		# The expired session cannot be finished either.
		with self.assertRaises(sandbox.validation_error):
			transport.complete_upload(upload_id=upload_id)
		self.assertEqual(company.saved_files, [])

	def test_cc_p222_c_cleanup_leaves_upload_that_has_not_expired(self):
		"""CC-P222-C: the cleanup removes only the expired session and keeps the live one."""
		sandbox = _CCP222TrialSandbox(self)
		site_name, member, system_manager, record_name, company = _open_company(sandbox, "c")
		old_parts = (b"CC-P222-C old part zero.\n", b"CC-P222-C old part one.\n")
		live_parts = (b"CC-P222-C live part zero.\n", b"CC-P222-C live part one.\n")
		transport = _EndpointTransport(sandbox, site_name, member)
		old_id = _start(transport, record_name, old_parts, "eski.txt")
		transport.upload_chunk(upload_id=old_id, chunk_index=0, content=old_parts[0])

		sandbox.advance_past_lifetime()
		live_id = _start(transport, record_name, live_parts, "guncel.txt")
		transport.upload_chunk(upload_id=live_id, chunk_index=0, content=live_parts[0])
		live_chunk = sandbox.upload_dir(site_name, live_id) / "chunk_0000.part"

		purged = sandbox.purge(site_name, system_manager)

		self.assertEqual(purged, {"removed_uploads": [old_id], "removed_chunks": 1})
		self.assertFalse(sandbox.upload_dir(site_name, old_id).exists())
		self.assertEqual(live_chunk.read_bytes(), live_parts[0])
		self.assertEqual(transport.upload_status(upload_id=live_id)["missing_chunks"], [1])
		transport.upload_chunk(upload_id=live_id, chunk_index=1, content=live_parts[1])
		completed = transport.complete_upload(upload_id=live_id)
		self.assertEqual(completed["file_size"], len(live_parts[0] + live_parts[1]))
		self.assertEqual(company.saved_files[0].content, live_parts[0] + live_parts[1])

	def test_cleanup_skips_other_company_site(self):
		"""The cleanup of one company site never removes the uploads of another company site."""
		sandbox = _CCP222TrialSandbox(self)
		site_one, _member_one, system_manager_one, _record_one, _company_one = _open_company(sandbox, "bir")
		site_two, member_two, _system_manager_two, record_two, _company_two = _open_company(sandbox, "iki")
		parts = (b"CC-P222 foreign part zero.\n", b"CC-P222 foreign part one.\n")
		other_transport = _EndpointTransport(sandbox, site_two, member_two)
		other_id = _start(other_transport, record_two, parts, "diger.txt")
		other_transport.upload_chunk(upload_id=other_id, chunk_index=0, content=parts[0])
		sandbox.advance_past_lifetime()

		self.assertEqual(
			sandbox.purge(site_one, system_manager_one), {"removed_uploads": [], "removed_chunks": 0}
		)
		self.assertTrue((sandbox.upload_dir(site_two, other_id) / "chunk_0000.part").is_file())

	def test_session_manifest_without_end_time_expires_from_its_write_time(self):
		"""A session opened before CC-P222 has no stored end time. Its file age decides instead."""
		sandbox = _CCP222TrialSandbox(self)
		site_name, member, system_manager, record_name, _company = _open_company(sandbox, "eski")
		parts = (b"legacy part zero.\n", b"legacy part one.\n")
		transport = _EndpointTransport(sandbox, site_name, member)
		upload_id = _start(transport, record_name, parts, "eski-oturum.txt")
		manifest_path = sandbox.upload_dir(site_name, upload_id) / "manifest.json"
		manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
		manifest.pop("expires_at")
		manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
		os.utime(manifest_path, (START_TIME, START_TIME))

		self.assertEqual(sandbox.purge(site_name, system_manager)["removed_uploads"], [])
		sandbox.advance_past_lifetime()
		self.assertEqual(sandbox.purge(site_name, system_manager)["removed_uploads"], [upload_id])


if __name__ == "__main__":
	unittest.main()
