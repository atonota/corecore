# SPDX-License-Identifier: MIT
"""CC-179: separate duplicate write requests by company, operation and key.

Expected behaviour comes from task CC-179:

- Request keys are combined with the company site and the operation name.
- Only the first successful response is stored for replay.
- CC-179-A ("two identical additions"): running the same write twice with one key creates one
  object and returns the same response.
- CC-179-B ("same key with different body"): sending a different body under an existing key is
  refused with HTTP 422 `IdempotencyKeyReusedError` and leaves the existing object unchanged.

Each case runs in its own isolated cc-179 trial area with its own company site, user, records and
constructor-injected idempotency service. No real key, external server or customer record is used.
"""

from __future__ import annotations

import unittest
import uuid
from datetime import datetime, timedelta
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.cc_179_support import PACKAGE as PACKAGE
from platform_core.tests.cc_179_support import REAL_FRAPPE as REAL_FRAPPE
from platform_core.tests.cc_179_support import (
	FixedTrialClock,
	ModuleWriteTrialArea,
	RecordLinkTrialArea,
	_StandInDuplicateEntryError,
	_StandInPermissionError,
	_StandInQueryDeadlockError,
	_StandInQueryTimeoutError,
	_StandInValidationError,
	app_modules_api,
	idempotency_core,
	write_guard,
)
from platform_core.tests.cc_179_support import access_api as access_api
from platform_core.tests.cc_179_support import record_links as record_links
from platform_core.tests.cc_179_support import shell_app_modules as shell_app_modules


class TestCC179AccessRecordLinkWrites(unittest.TestCase):
	"""CC-179-A and CC-179-B through `platform_core.api.access.create_record_link`."""

	def test_cc_179_a_two_identical_additions_create_one_object_and_same_response(self) -> None:
		trial_a = RecordLinkTrialArea(
			company_site="cc-179-a.example.test",
			member="sharer-a@cc-179.example.test",
			records={"REC-A-0001": {"creation": datetime(2026, 12, 25, 8, 0, 0)}},
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_a.create_link(
			doctype="CC179 Note", name="REC-A-0001", idempotency_key=request_key
		)
		self.assertEqual(trial_a.last_status_code, 200)
		self.assertNotIn("Idempotent-Replayed", trial_a.last_headers)

		second_reply = trial_a.create_link(
			doctype="CC179 Note", name="REC-A-0001", idempotency_key=request_key
		)

		self.assertEqual(len(trial_a.link_rows()), 1)
		self.assertEqual(len(trial_a.audit_rows()), 1)
		self.assertEqual(first_reply, second_reply)
		self.assertEqual(trial_a.last_status_code, 200)
		self.assertEqual(trial_a.last_headers.get("Idempotent-Replayed"), "true")

	def test_cc_179_b_same_key_with_different_body_keeps_existing_object_unchanged(self) -> None:
		trial_b = RecordLinkTrialArea(
			company_site="cc-179-b.example.test",
			member="sharer-b@cc-179.example.test",
			records={
				"REC-B-0001": {"creation": datetime(2026, 12, 25, 8, 10, 0)},
				"REC-B-0002": {"creation": datetime(2026, 12, 25, 8, 20, 0)},
			},
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_b.create_link(
			doctype="CC179 Note", name="REC-B-0001", idempotency_key=request_key
		)
		original_snapshot = dict(trial_b.link_rows()[0])

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			trial_b.create_link(
				doctype="CC179 Note", name="REC-B-0002", idempotency_key=request_key
			)

		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(len(trial_b.link_rows()), 1)
		self.assertEqual(trial_b.link_rows()[0], original_snapshot)
		self.assertEqual(trial_b.link_rows()[0]["name"], first_reply["id"])
		self.assertEqual(trial_b.link_rows()[0]["target_name"], "REC-B-0001")
		self.assertEqual(len(trial_b.audit_rows()), 1)


class TestCC179ModuleWriteActions(unittest.TestCase):
	"""CC-179-A and CC-179-B through `platform_core.api.app_modules.call`."""

	def test_cc_179_a_two_identical_module_additions_create_one_object_and_same_response(self) -> None:
		trial_a = ModuleWriteTrialArea(
			company_site="cc-179-mod-a.example.test",
			member="writer-a@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_a.call_module_write(
			params={"title": "First shipment note"}, idempotency_key=request_key
		)
		second_reply = trial_a.call_module_write(
			params='{"title": "First shipment note"}', idempotency_key=request_key
		)

		self.assertEqual(trial_a.executions, 1)
		self.assertEqual(len(trial_a.objects), 1)
		self.assertEqual(first_reply, second_reply)
		self.assertEqual(first_reply, {"code": "ENTRY-0001", "title": "First shipment note", "sequence": 1})
		self.assertEqual(trial_a.last_headers.get("Idempotent-Replayed"), "true")

	def test_cc_179_b_same_key_with_different_module_body_keeps_old_object_unchanged(self) -> None:
		trial_b = ModuleWriteTrialArea(
			company_site="cc-179-mod-b.example.test",
			member="writer-b@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())

		created = trial_b.call_module_write(
			params={"entry_code": "NOTE-B-1", "title": "Approved text"},
			idempotency_key=request_key,
		)

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			trial_b.call_module_write(
				params={"entry_code": "NOTE-B-1", "title": "Tampered replacement"},
				idempotency_key=request_key,
			)

		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(trial_b.executions, 1)
		self.assertEqual(list(trial_b.objects.values()), [created])
		self.assertEqual(trial_b.objects["NOTE-B-1"]["title"], "Approved text")


class TestCC179ScopeAndServiceRules(unittest.TestCase):
	"""Verify constructor injection, company+operation scoping, failure recovery and replay checks."""

	def test_service_requires_collaborators_in_constructor(self) -> None:
		clock = FixedTrialClock()
		store = write_guard.InMemoryWriteIdempotencyStore()
		with self.assertRaises(TypeError):
			write_guard.WriteIdempotencyService(None, clock)  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			write_guard.WriteIdempotencyService(store, None)  # type: ignore[arg-type]

	def test_same_key_across_different_companies_or_operations_stays_isolated(self) -> None:
		shared_store = write_guard.InMemoryWriteIdempotencyStore()
		shared_clock = FixedTrialClock()
		shared_service = write_guard.WriteIdempotencyService(store=shared_store, clock=shared_clock)
		shared_key = str(uuid.uuid4())

		company_one = ModuleWriteTrialArea(
			company_site="cc-179-company-one.example.test",
			member="member@cc-179.example.test",
			service=shared_service,
		)
		company_two = ModuleWriteTrialArea(
			company_site="cc-179-company-two.example.test",
			member="member@cc-179.example.test",
			service=shared_service,
		)

		first_company_reply = company_one.call_module_write(
			action="save_entry",
			params={"entry_code": "C1-01", "title": "Company one record"},
			idempotency_key=shared_key,
		)
		second_company_reply = company_two.call_module_write(
			action="save_entry",
			params={"entry_code": "C2-01", "title": "Company two record"},
			idempotency_key=shared_key,
		)
		other_operation_reply = company_one.call_module_write(
			action="archive_entry",
			params={"entry_code": "C1-02", "title": "Different operation"},
			idempotency_key=shared_key,
		)

		self.assertEqual(first_company_reply["code"], "C1-01")
		self.assertEqual(second_company_reply["code"], "C2-01")
		self.assertEqual(other_operation_reply["code"], "C1-02")
		self.assertEqual(company_one.executions, 2)
		self.assertEqual(company_two.executions, 1)

	def test_failed_attempt_is_not_stored_and_retry_stores_first_successful_response(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-retry.example.test",
			member="writer@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())
		trial.fail_next = True

		with self.assertRaises(RuntimeError):
			trial.call_module_write(params={"title": "Retryable note"}, idempotency_key=request_key)
		self.assertEqual(trial.objects, {})

		first_success = trial.call_module_write(
			params={"title": "Retryable note"}, idempotency_key=request_key
		)
		replayed_success = trial.call_module_write(
			params={"title": "Retryable note"}, idempotency_key=request_key
		)

		self.assertEqual(len(trial.objects), 1)
		self.assertEqual(first_success, replayed_success)
		self.assertEqual(trial.last_headers.get("Idempotent-Replayed"), "true")

	def test_unsuccessful_status_code_is_not_stored_as_first_successful_response(self) -> None:
		trial = RecordLinkTrialArea(
			company_site="cc-179-status.example.test",
			member="sharer@cc-179.example.test",
			records={"REC-S-1": {"creation": datetime(2026, 12, 25, 8, 30, 0)}},
		)
		request_key = str(uuid.uuid4())
		trial.shareable_records.clear()

		denied_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)
		self.assertEqual(trial.last_status_code, 404)
		self.assertEqual(denied_reply, {"status": "unavailable"})

		trial.shareable_records.add("REC-S-1")
		created_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)
		replayed_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)

		self.assertEqual(trial.last_status_code, 200)
		self.assertIn("id", created_reply)
		self.assertEqual(created_reply, replayed_reply)
		self.assertEqual(len(trial.link_rows()), 1)

	def test_malformed_key_header_is_rejected_without_running_operation(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-key.example.test",
			member="writer@cc-179.example.test",
		)
		for bad_key in (None, "not-a-uuid", str(uuid.uuid4()).upper()):
			with self.subTest(bad_key=bad_key):
				with self.assertRaises(idempotency_core.IdempotencyKeyMissingError) as caught:
					trial.call_module_write(
						params={"title": "Rejected write"}, idempotency_key=bad_key
					)
				self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(trial.executions, 0)
		self.assertEqual(trial.objects, {})

	def test_replay_rechecks_caller_permission(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-perm.example.test",
			member="writer@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())
		trial.call_module_write(params={"title": "Permitted first"}, idempotency_key=request_key)

		trial.permitted = False
		with self.assertRaises(app_modules_api.frappe.PermissionError):
			trial.call_module_write(params={"title": "Permitted first"}, idempotency_key=request_key)

	def test_requests_without_idempotency_header_execute_each_time(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-unkeyed.example.test",
			member="writer@cc-179.example.test",
		)
		first_reply = trial.call_module_write(params={"title": "Note one"}, send_header=False)
		second_reply = trial.call_module_write(params={"title": "Note one"}, send_header=False)

		self.assertEqual(trial.executions, 2)
		self.assertNotEqual(first_reply["code"], second_reply["code"])

	def test_call_action_sdk_entry_separates_duplicate_writes_and_rejects_different_body(self) -> None:
		from platform_core.sdk import Extension, Module, Registry

		created_entries: dict[str, dict[str, object]] = {}
		clock = FixedTrialClock()
		service = write_guard.WriteIdempotencyService(
			store=write_guard.InMemoryWriteIdempotencyStore(),
			clock=clock,
		)

		class SampleNotesModule(Module):
			actions = ("add_note",)

			def permitted(self, action: str) -> bool:
				return action == "add_note"

			def add_note(self) -> dict[str, object]:
				note_code = str(app_modules_api.frappe.local.form_dict.get("note_code") or "SDK-1")
				note_title = str(app_modules_api.frappe.local.form_dict.get("title") or "")
				created = {"code": note_code, "title": note_title, "count": len(created_entries) + 1}
				created_entries[note_code] = dict(created)
				return dict(created)

		registry = Registry(
			installed={"notlar"},
			enabled={"notlar"},
			loader=lambda _dotted: SampleNotesModule,
		)
		registry.register(
			Extension(
				app="notlar",
				name="notes",
				actions=("add_note",),
				version="1.0.0",
				module_class="notlar.notes.SampleNotesModule",
			)
		)

		def invoke_sdk_action(key: str, note_code: str, title: str):
			response_headers: dict[str, str] = {}
			form_payload = {
				"cmd": "platform_core.api.app_modules.call_action",
				"module": "notlar.notes",
				"action": "add_note",
				"note_code": note_code,
				"title": title,
			}

			def raise_throw(message: str, exc=None):
				error_type = exc or app_modules_api.frappe.ValidationError
				raise error_type(message)

			fake_frappe = SimpleNamespace(
				local=SimpleNamespace(
					site="cc-179-sdk.example.test",
					request=SimpleNamespace(method="POST", headers={"Idempotency-Key": key}),
					form_dict=form_payload,
					response={},
					response_headers=response_headers,
				),
				response={},
				conf={},
				session=SimpleNamespace(user="sdk-writer@cc-179.example.test"),
				form_dict=form_payload,
				throw=raise_throw,
				_=lambda text, context=None: text,
				PermissionError=app_modules_api.frappe.PermissionError,
				ValidationError=app_modules_api.frappe.ValidationError,
			)
			with (
				patch.object(app_modules_api, "require_session", return_value="sdk-writer@cc-179.example.test"),
				patch.object(app_modules_api, "closed_modules", return_value=set()),
				patch.object(app_modules_api.Registry, "current", return_value=registry),
				patch.object(app_modules_api, "write_idempotency_service", return_value=service),
				patch.object(app_modules_api, "frappe", fake_frappe),
				patch.object(write_guard, "frappe", fake_frappe),
			):
				reply = unwrap(app_modules_api.call_action)(module="notlar.notes", action="add_note")
			return reply, response_headers

		request_key = str(uuid.uuid4())
		first_reply, first_headers = invoke_sdk_action(request_key, "SDK-01", "Original SDK note")
		second_reply, second_headers = invoke_sdk_action(request_key, "SDK-01", "Original SDK note")

		self.assertEqual(first_reply, second_reply)
		self.assertNotIn("Idempotent-Replayed", first_headers)
		self.assertEqual(second_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(len(created_entries), 1)

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			invoke_sdk_action(request_key, "SDK-01", "Modified SDK note")
		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(created_entries["SDK-01"]["title"], "Original SDK note")

	def test_in_progress_and_expired_locks_follow_contract_rules(self) -> None:
		clock = FixedTrialClock()
		store = write_guard.InMemoryWriteIdempotencyStore()
		service = write_guard.WriteIdempotencyService(store=store, clock=clock, lock_seconds=120)
		request_key = str(uuid.uuid4())
		scope = write_guard.WriteScope(
			organization="cc-179-lock.example.test",
			operation="notlar.save_entry",
			key=request_key,
			account="writer@cc-179.example.test",
		)
		payload = {"title": "Locked write"}
		store.reserve(scope, idempotency_core.digest(payload), clock.now() + timedelta(seconds=120))

		response_headers: dict[str, str] = {}

		def raise_throw(message: str, exc=None):
			error_type = exc or idempotency_core.IdempotencyInProgressError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(response={}, response_headers=response_headers),
			response={},
			throw=raise_throw,
			_=lambda text, context=None: text,
			PermissionError=PermissionError,
		)
		with patch.object(write_guard, "frappe", fake_frappe):
			with self.assertRaises(idempotency_core.IdempotencyInProgressError) as busy:
				service.execute(
					organization=scope.organization,
					account=scope.account,
					operation=scope.operation,
					key=request_key,
					payload=payload,
					action=lambda: {"saved": True},
				)
			self.assertEqual(busy.exception.http_status_code, 409)
			self.assertEqual(response_headers.get("Retry-After"), "2")

			# After the lock expires, a retry takes over and stores the first successful response.
			clock.advance(seconds=121)
			taken_over = service.execute(
				organization=scope.organization,
				account=scope.account,
				operation=scope.operation,
				key=request_key,
				payload=payload,
				action=lambda: {"saved": True, "attempt": "recovered"},
			)
			replayed = service.execute(
				organization=scope.organization,
				account=scope.account,
				operation=scope.operation,
				key=request_key,
				payload=payload,
				action=lambda: {"saved": True, "attempt": "unexpected"},
			)

		self.assertEqual(taken_over, {"saved": True, "attempt": "recovered"})
		self.assertEqual(replayed, taken_over)
		self.assertEqual(response_headers.get("Idempotent-Replayed"), "true")

	def test_site_store_persists_row_and_first_response_with_injected_collaborators(self) -> None:
		rows: dict[str, dict[str, object]] = {}
		cache_entries: dict[str, tuple[str, int]] = {}
		clock = FixedTrialClock()

		class FakeCache:
			def set_value(self, cache_key: str, payload_text: str, expires_in_sec: int = 0) -> None:
				cache_entries[cache_key] = (payload_text, expires_in_sec)

			def get_value(self, cache_key: str) -> str | None:
				stored_pair = cache_entries.get(cache_key)
				return stored_pair[0] if stored_pair is not None else None

			def delete_value(self, cache_key: str) -> None:
				cache_entries.pop(cache_key, None)

		class FakeInsertBuilder:
			def __init__(self) -> None:
				self._columns: tuple[str, ...] = ()
				self._values: tuple[object, ...] = ()

			def columns(self, *names: str):
				self._columns = names
				return self

			def insert(self, *column_values: object):
				self._values = column_values
				return self

			def run(self) -> None:
				mapped = dict(zip(self._columns, self._values, strict=True))
				row_id = str(mapped["name"])
				if row_id in rows:
					raise _StandInDuplicateEntryError(row_id)
				rows[row_id] = mapped

		class FakeDatabase:
			def __init__(self) -> None:
				self.commits = 0
				self.rollbacks = 0

			def is_duplicate_entry(self, error: Exception) -> bool:
				return isinstance(error, _StandInDuplicateEntryError)

			def commit(self) -> None:
				self.commits += 1

			def rollback(self) -> None:
				self.rollbacks += 1

			def get_value(self, _doctype: str, filters, fields, as_dict: bool = False, for_update: bool = False):
				if isinstance(filters, str):
					found = rows.get(filters)
					return found.get(fields) if found is not None else None
				for stored in rows.values():
					if all(stored.get(col) == expected for col, expected in filters.items()):
						if as_dict:
							return SimpleNamespace(**{col: stored.get(col) for col in fields})
						return stored.get(fields)
				return None

			def set_value(self, _doctype: str, row_id: str, updates: dict, update_modified: bool = False) -> None:
				rows[row_id].update(updates)

			def delete(self, _doctype: str, filters: dict) -> None:
				row_id = str(filters["name"])
				if row_id in rows and rows[row_id].get("attempt_id") == filters.get("attempt_id"):
					del rows[row_id]

		fake_db = FakeDatabase()
		fake_cache = FakeCache()
		site_store = write_guard.SiteWriteIdempotencyStore(
			database=fake_db,
			cache_provider=lambda: fake_cache,
		)
		service = write_guard.WriteIdempotencyService(store=site_store, clock=clock)
		request_key = str(uuid.uuid4())
		response_headers: dict[str, str] = {}

		def raise_throw(message: str, exc=None):
			error_type = exc or _StandInValidationError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(response={}, response_headers=response_headers),
			response={},
			qb=SimpleNamespace(DocType=lambda name: name, into=lambda _table: FakeInsertBuilder()),
			QueryTimeoutError=_StandInQueryTimeoutError,
			QueryDeadlockError=_StandInQueryDeadlockError,
			PermissionError=_StandInPermissionError,
			throw=raise_throw,
			_=lambda text, context=None: text,
		)

		calls = 0

		def perform_write() -> dict[str, object]:
			nonlocal calls
			calls += 1
			return {"created": "OBJ-01", "calls": calls}

		with (
			patch.object(write_guard, "frappe", fake_frappe),
			patch.object(write_guard, "now_datetime", clock.now),
		):
			first_reply = service.execute(
				organization="cc-179-site-store.example.test",
				account="writer@cc-179.example.test",
				operation="notlar.create",
				key=request_key,
				payload={"title": "Stored in site cache"},
				action=perform_write,
			)
			second_reply = service.execute(
				organization="cc-179-site-store.example.test",
				account="writer@cc-179.example.test",
				operation="notlar.create",
				key=request_key,
				payload={"title": "Stored in site cache"},
				action=perform_write,
			)

		self.assertEqual(calls, 1)
		self.assertEqual(first_reply, {"created": "OBJ-01", "calls": 1})
		self.assertEqual(second_reply, first_reply)
		self.assertEqual(len(rows), 1)
		self.assertEqual(len(cache_entries), 1)
		self.assertEqual(response_headers.get("Idempotent-Replayed"), "true")


if __name__ == "__main__":
	unittest.main()
