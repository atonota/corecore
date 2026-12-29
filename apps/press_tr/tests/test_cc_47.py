# SPDX-License-Identifier: AGPL-3.0
"""CC-47: write the deleted record count of each operation to the company history once.

The test exercises the product entry points in ``press_tr.api.deletion_history`` and the
``DeletionHistoryRecorder`` service without a Frappe bench. A fake site stub enforces user roles,
company (Press ``Team``) permissions, ``PTR Deletion History`` record permissions and primary-key
uniqueness. A fake HTTP client stands in for ``identity-sync`` on ``GET /v1/deletion-outcomes`` so
the real ``IdentitySyncDeletionEventSource`` runs without live network calls.
"""

import importlib.util
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

DOCTYPE = "PTR Deletion History"
OPERATOR = "operator@example.test"
DELETED_TIME_TEXT = "2026-12-25T10:30:00"
DELETED_TIME = datetime(2026, 12, 25, 10, 30, 0)


class PermissionDenied(Exception):
	http_status_code = 403


class ValidationFailed(Exception):
	http_status_code = 417


class DuplicateEntryFailed(Exception):
	pass


def expect_history_doctype(doctype: str) -> None:
	if doctype != DOCTYPE:
		raise AssertionError(f"unexpected document type {doctype}")


def sample_outcome_event(
	operation_id: str = "T1",
	team: str = "company-a",
	deleted_at: str = DELETED_TIME_TEXT,
	deleted_count: int = 3,
) -> dict[str, object]:
	return {
		"operation_id": operation_id,
		"team": team,
		"deleted_at": deleted_at,
		"deleted_count": deleted_count,
		"actor": "member@example.test",
		"records": [
			{"name": "REC-101", "doctype": "Note", "content": "Confidential sample note alpha"},
			{"name": "REC-102", "doctype": "Note", "content": "Confidential sample note beta"},
			{"name": "REC-103", "doctype": "Note", "content": "Confidential sample note gamma"},
		],
	}


class FakeUpstreamResponse:
	"""Streamable HTTP response stand-in for requests.get."""

	def __init__(self, status_code: int, payload: object):
		self.status_code = status_code
		encoded = json.dumps(payload).encode("utf-8")
		self._encoded = encoded
		self.closed = False
		self.raw = SimpleNamespace(read=self._read)

	def _read(self, limit: int = -1, decode_content: bool = True) -> bytes:
		if limit is None or limit < 0:
			return self._encoded
		return self._encoded[:limit]

	def close(self) -> None:
		self.closed = True


class FakeIdentitySyncServer:
	"""Fake identity-sync HTTP endpoint returning queued deletion outcomes for GET requests."""

	def __init__(self, outcomes_by_team: dict[str, list[dict[str, object]]]):
		self.outcomes_by_team = outcomes_by_team
		self.get_calls = []
		self.post_calls = []

	def get(self, url: str, *, headers=None, params=None, timeout=None, allow_redirects=None, stream=None):
		parsed = urlsplit(url)
		self.get_calls.append(
			{
				"path": parsed.path,
				"params": dict(params or {}),
				"authorization": (headers or {}).get("Authorization"),
				"timeout": timeout,
				"allow_redirects": allow_redirects,
			}
		)
		if parsed.path != "/v1/deletion-outcomes":
			return FakeUpstreamResponse(404, {"error": "not_found"})
		team = (params or {}).get("team", "")
		return FakeUpstreamResponse(200, {"outcomes": list(self.outcomes_by_team.get(team, ()))})

	def post(self, url: str, **_kwargs):
		self.post_calls.append(url)
		raise AssertionError(f"CC-47 must never initiate a deletion or POST upstream: {url}")


class FakeSite:
	"""In-memory Frappe stand-in with role, Team and DocType permission checks."""

	def __init__(
		self,
		*,
		writable_teams=("company-a",),
		readable_teams=("company-a",),
		roles=("System Manager",),
		can_create_history: bool = True,
		can_read_history: bool = True,
		upstream: FakeIdentitySyncServer | None = None,
	):
		self.records: dict[str, dict[str, object]] = {}
		self.writable_teams = set(writable_teams)
		self.readable_teams = set(readable_teams)
		self.roles = set(roles)
		self.can_create_history = can_create_history
		self.can_read_history = can_read_history
		self.upstream = upstream
		self.team_reads: list[str] = []
		self.insert_attempts = 0
		self.client_credential = uuid4().hex
		self.bearer_value = uuid4().hex

	def modules(self) -> dict[str, ModuleType]:
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework.PermissionError = PermissionDenied
		framework.ValidationError = ValidationFailed
		framework.DuplicateEntryError = DuplicateEntryFailed
		framework._ = lambda text, context=None: text
		framework.whitelist = lambda **_options: lambda function: function
		framework.session = SimpleNamespace(user=OPERATOR if self.roles else "Guest")
		framework.conf = SimpleNamespace(
			identity_sync_url="http://identity-sync.example.test:6115",
			press_service_client_secret=self.client_credential,
		)

		def only_for(role: str) -> None:
			if role not in self.roles:
				raise PermissionDenied(role)

		def throw(message: str, exc=None, title=None):
			raise (exc or ValidationFailed)(message)

		def has_permission(doctype: str, ptype: str = "read", doc=None) -> bool:
			expect_history_doctype(doctype)
			if ptype == "create":
				return self.can_create_history and "System Manager" in self.roles
			if ptype == "read":
				return self.can_read_history and "System Manager" in self.roles
			return False

		def check_team_permission(team_name: str, permtype: str) -> None:
			if permtype == "write" and team_name not in self.writable_teams:
				raise PermissionDenied(team_name)
			if permtype == "read" and team_name not in self.readable_teams:
				raise PermissionDenied(team_name)

		def get_doc(first_arg, second_arg=None):
			if isinstance(first_arg, str):
				if first_arg != "Team":
					raise AssertionError(f"unexpected get_doc type {first_arg}")
				return SimpleNamespace(
					name=second_arg,
					check_permission=lambda permtype: check_team_permission(second_arg, permtype),
				)
			if not isinstance(first_arg, dict):
				raise AssertionError("expected document mapping")
			expect_history_doctype(first_arg.get("doctype", ""))
			payload = dict(first_arg)

			def insert(*, set_name: str | None = None, ignore_permissions: bool = False):
				if ignore_permissions:
					raise AssertionError("history insert must check Frappe permissions")
				if not has_permission(DOCTYPE, "create"):
					raise PermissionDenied(DOCTYPE)
				if not set_name:
					raise AssertionError("expected deterministic primary key name")
				self.insert_attempts += 1
				if set_name in self.records:
					raise DuplicateEntryFailed(set_name)
				stored = {
					"name": set_name,
					"team": payload["team"],
					"operation_id": payload["operation_id"],
					"deleted_at": payload["deleted_at"],
					"deleted_count": payload["deleted_count"],
				}
				extra_keys = set(payload) - {"doctype", "team", "operation_id", "deleted_at", "deleted_count"}
				if extra_keys:
					raise AssertionError(f"unexpected extra fields written to storage: {extra_keys}")
				self.records[set_name] = stored
				return SimpleNamespace(**stored)

			return SimpleNamespace(insert=insert, **payload)

		def get_value(doctype: str, name: str, fields, as_dict: bool = False, for_update: bool = False):
			expect_history_doctype(doctype)
			if not as_dict or not for_update:
				raise AssertionError("expected locked dictionary lookup")
			stored_row = self.records.get(name)
			if stored_row is None:
				return None
			self.team_reads.append(str(stored_row["team"]))
			return {field: stored_row.get(field) for field in fields}

		def get_list(doctype: str, filters=None, fields=None, order_by=None, limit_page_length=None):
			expect_history_doctype(doctype)
			if not has_permission(doctype, "read"):
				raise PermissionDenied(doctype)
			filter_map = dict(filters or {})
			target_team = filter_map.get("team")
			matching_rows = []
			for stored_row in self.records.values():
				if target_team is not None and stored_row["team"] != target_team:
					continue
				name_condition = filter_map.get("name")
				if isinstance(name_condition, list) and name_condition[0] == ">":
					if not str(stored_row["name"]) > str(name_condition[1]):
						continue
				matching_rows.append(stored_row)
			matching_rows.sort(key=lambda entry: str(entry["name"]))
			if limit_page_length is not None:
				matching_rows = matching_rows[:limit_page_length]
			self.team_reads.extend(str(entry["team"]) for entry in matching_rows)
			return [{field: entry.get(field) for field in fields} for entry in matching_rows]

		framework.only_for = only_for
		framework.throw = throw
		framework.has_permission = has_permission
		framework.get_doc = get_doc
		framework.get_list = get_list
		framework.db = SimpleNamespace(get_value=get_value)

		frappe_utils = ModuleType("frappe.utils")
		framework.utils = frappe_utils

		deletion_stub = ModuleType("press_tr.press_identity.deletion")
		deletion_stub.DELETION_CONNECT_TIMEOUT = 10
		deletion_stub.KEY_REMOVAL_TIMEOUT = 30
		deletion_stub.service_token = lambda configured_credential: self.bearer_value

		requests_stub = ModuleType("requests")
		requests_stub.RequestException = RuntimeError
		requests_stub.ReadTimeout = TimeoutError
		if self.upstream is not None:
			requests_stub.get = self.upstream.get
			requests_stub.post = self.upstream.post

		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(APP / "press_tr" / "api")]

		return {
			"frappe": framework,
			"frappe.utils": frappe_utils,
			"press_tr.api": api_package,
			"press_tr.press_identity.deletion": deletion_stub,
			"requests": requests_stub,
		}


def load_product_modules(site: FakeSite):
	"""Load ``press_identity.deletion_history`` and ``api.deletion_history`` under the site stub."""
	domain_path = APP / "press_tr" / "press_identity" / "deletion_history.py"
	endpoint_path = APP / "press_tr" / "api" / "deletion_history.py"
	sys.modules.pop("press_tr.press_identity.deletion_history", None)
	sys.modules.pop("press_tr.api.deletion_history", None)

	domain_spec = importlib.util.spec_from_file_location(
		"press_tr.press_identity.deletion_history", domain_path
	)
	if domain_spec is None or domain_spec.loader is None:
		raise ImportError(f"cannot load {domain_path}")
	domain_module = importlib.util.module_from_spec(domain_spec)
	sys.modules["press_tr.press_identity.deletion_history"] = domain_module
	domain_spec.loader.exec_module(domain_module)

	endpoint_spec = importlib.util.spec_from_file_location("press_tr.api.deletion_history", endpoint_path)
	if endpoint_spec is None or endpoint_spec.loader is None:
		raise ImportError(f"cannot load {endpoint_path}")
	endpoint_module = importlib.util.module_from_spec(endpoint_spec)
	sys.modules["press_tr.api.deletion_history"] = endpoint_module
	endpoint_spec.loader.exec_module(endpoint_module)
	return domain_module, endpoint_module


class CompanyDeletionHistoryTest(unittest.TestCase):
	def run_with_site(self, site: FakeSite, callback):
		with patch.dict(sys.modules, site.modules()):
			try:
				domain_module, endpoint_module = load_product_modules(site)
				return callback(domain_module, endpoint_module)
			finally:
				sys.modules.pop("press_tr.api.deletion_history", None)
				sys.modules.pop("press_tr.press_identity.deletion_history", None)

	def test_cc_47_a_three_deleted_records_outcome_records_count_without_contents(self):
		"""CC-47-A: processing a three-record outcome stores count three and hides record contents."""
		upstream = FakeIdentitySyncServer({})
		site = FakeSite(upstream=upstream)
		sample_event = sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)

		def exercise(_domain, endpoint):
			write_report = endpoint.record_deletion_outcome("company-a", sample_event)
			history_report = endpoint.get_deletion_history("company-a")
			return write_report, history_report

		write_report, history_report = self.run_with_site(site, exercise)

		self.assertTrue(write_report["created"])
		self.assertEqual(write_report["total_deleted"], 3)
		self.assertEqual(history_report["team"], "company-a")
		self.assertEqual(history_report["total_deleted"], 3)
		self.assertEqual(
			history_report["entries"],
			[
				{
					"operation_id": "T1",
					"team": "company-a",
					"deleted_at": DELETED_TIME_TEXT,
					"deleted_count": 3,
				}
			],
		)

		serialized_storage = json.dumps(site.records, default=str)
		serialized_response = json.dumps(history_report, default=str)
		for forbidden_fragment in (
			"REC-101",
			"REC-102",
			"REC-103",
			"Confidential sample note",
			"member@example.test",
		):
			self.assertNotIn(forbidden_fragment, serialized_storage)
			self.assertNotIn(forbidden_fragment, serialized_response)
		# Scope boundary: recording deletion history never initiates an account or record deletion.
		self.assertEqual(upstream.post_calls, [])

	def test_cc_47_b_second_identical_outcome_keeps_single_row_and_total_three(self):
		"""CC-47-B: sending the identical T1 outcome a second time leaves one row and total three."""
		first_identical = sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)
		second_identical = sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)
		upstream = FakeIdentitySyncServer({"company-a": [first_identical, second_identical]})
		site = FakeSite(upstream=upstream)

		def exercise(domain, endpoint):
			# Trial path 1: local event source emits two identical outcomes for single operation T1.
			local_source = domain.LocalDeletionEventSource([first_identical, second_identical])
			recorder = domain.DeletionHistoryRecorder(
				domain.FrappeDeletionHistoryStore(sys.modules["frappe"]),
				local_source,
			)
			local_sync_report = recorder.sync_team("company-a")
			# Trial path 2: product HTTP endpoints receive and sync the identical T1 outcome again.
			replay_report = endpoint.record_deletion_outcome("company-a", second_identical)
			remote_sync_report = endpoint.sync_deletion_history("company-a")
			final_history = endpoint.get_deletion_history("company-a")
			return local_sync_report, replay_report, remote_sync_report, final_history

		local_sync_report, replay_report, remote_sync_report, final_history = self.run_with_site(
			site, exercise
		)

		self.assertEqual(len(site.records), 1)
		self.assertFalse(replay_report["created"])
		self.assertEqual(replay_report["total_deleted"], 3)
		for report in (local_sync_report, remote_sync_report, final_history):
			self.assertEqual(report["team"], "company-a")
			self.assertEqual(report["total_deleted"], 3)
			self.assertEqual(len(report["entries"]), 1)
			self.assertEqual(report["entries"][0]["operation_id"], "T1")
			self.assertEqual(report["entries"][0]["deleted_count"], 3)
		self.assertEqual(len(upstream.get_calls), 1)
		self.assertEqual(upstream.get_calls[0]["path"], "/v1/deletion-outcomes")
		self.assertEqual(upstream.get_calls[0]["params"], {"team": "company-a"})
		self.assertEqual(upstream.post_calls, [])

	def test_cc_47_other_company_history_is_isolated_and_accumulates_separately(self):
		site = FakeSite(
			writable_teams=("company-a", "company-b"),
			readable_teams=("company-a",),
		)

		def exercise(_domain, endpoint):
			endpoint.record_deletion_outcome(
				"company-a", sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)
			)
			endpoint.record_deletion_outcome(
				"company-a", sample_outcome_event(operation_id="T2", team="company-a", deleted_count=2)
			)
			endpoint.record_deletion_outcome(
				"company-b", sample_outcome_event(operation_id="T1", team="company-b", deleted_count=4)
			)
			site.team_reads.clear()
			return endpoint.get_deletion_history("company-a")

		company_a_history = self.run_with_site(site, exercise)
		self.assertEqual(company_a_history["total_deleted"], 5)
		self.assertEqual(
			[entry["operation_id"] for entry in company_a_history["entries"]],
			["T1", "T2"],
		)
		self.assertNotIn("company-b", site.team_reads)

	def test_cc_47_conflicting_outcome_with_same_operation_id_is_rejected(self):
		site = FakeSite()

		def exercise(_domain, endpoint):
			endpoint.record_deletion_outcome(
				"company-a", sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)
			)
			with self.assertRaises(ValidationFailed) as raised:
				endpoint.record_deletion_outcome(
					"company-a", sample_outcome_event(operation_id="T1", team="company-a", deleted_count=5)
				)
			self.assertEqual(getattr(raised.exception, "http_status_code", None), 422)
			return endpoint.get_deletion_history("company-a")

		history_after_conflict = self.run_with_site(site, exercise)
		self.assertEqual(len(history_after_conflict["entries"]), 1)
		self.assertEqual(history_after_conflict["total_deleted"], 3)

	def test_cc_47_server_checks_user_company_and_record_permissions(self):
		sample_event = sample_outcome_event(operation_id="T1", team="company-a", deleted_count=3)

		no_role_site = FakeSite(roles=())
		with self.assertRaises(PermissionDenied):
			self.run_with_site(
				no_role_site,
				lambda _domain, endpoint: endpoint.record_deletion_outcome("company-a", sample_event),
			)

		no_company_write_site = FakeSite(writable_teams=(), readable_teams=("company-a",))
		with self.assertRaises(PermissionDenied):
			self.run_with_site(
				no_company_write_site,
				lambda _domain, endpoint: endpoint.record_deletion_outcome("company-a", sample_event),
			)

		no_record_create_site = FakeSite(can_create_history=False)
		with self.assertRaises(PermissionDenied):
			self.run_with_site(
				no_record_create_site,
				lambda _domain, endpoint: endpoint.record_deletion_outcome("company-a", sample_event),
			)

		no_company_read_site = FakeSite(writable_teams=("company-a",), readable_teams=())
		with self.assertRaises(PermissionDenied):
			self.run_with_site(
				no_company_read_site,
				lambda _domain, endpoint: endpoint.get_deletion_history("company-a"),
			)

		no_record_read_site = FakeSite(can_read_history=False)
		with self.assertRaises(PermissionDenied):
			self.run_with_site(
				no_record_read_site,
				lambda _domain, endpoint: endpoint.get_deletion_history("company-a"),
			)

		mismatched_team_site = FakeSite(writable_teams=("company-a", "company-b"))
		with self.assertRaises(ValidationFailed):
			self.run_with_site(
				mismatched_team_site,
				lambda _domain, endpoint: endpoint.record_deletion_outcome(
					"company-a",
					sample_outcome_event(operation_id="T1", team="company-b", deleted_count=3),
				),
			)
		self.assertEqual(mismatched_team_site.records, {})

	def test_cc_47_sync_deletion_history_against_real_identity_sync_server(self):
		"""CC-P185: Press syncs completed deletion outcomes from the real identity-sync HTTP server."""
		import http.client
		import threading
		from urllib.parse import urlencode

		sync_root = APP.parents[1] / "identity" / "identity_sync"
		added_paths = [str(sync_root)] if str(sync_root) not in sys.path else []
		sys.path[:0] = added_paths
		try:
			from identity_sync.app import build_app
			from identity_sync.auth import TokenRejected
			from identity_sync.config import Settings
			from identity_sync.events import Event
			from identity_sync.mapping import Tenant
			from identity_sync.server import make_server
			from tests import fakes as sync_fakes
		finally:
			for entry in added_paths:
				if entry in sys.path:
					sys.path.remove(entry)

		keycloak_server = sync_fakes.FakeKeycloak()
		press_target = sync_fakes.FakePress()
		tenant_alpha = sync_fakes.FakeTenant()
		tenant_beta = sync_fakes.FakeTenant()
		for local_server in (keycloak_server, press_target, tenant_alpha, tenant_beta):
			self.addCleanup(local_server.close)

		org_alpha_id = "22222222-2222-4222-8222-222222222222"
		org_beta_id = "33333333-3333-4333-8333-333333333333"
		press_target.teams[org_alpha_id] = {"name": "company-a", "members": set()}
		press_target.teams[org_beta_id] = {"name": "company-b", "members": set()}
		org_alpha = keycloak_server.add_organization(org_alpha_id, "company-a")
		keycloak_server.add_organization(org_beta_id, "company-b")

		first_subject = "11111111-1111-4111-8111-111111111111"
		second_subject = "44444444-4444-4444-8444-444444444444"
		keycloak_server.add_user(
			sync_fakes.keycloak_user(subject=first_subject, email="first@company-a.example.test"),
			[org_alpha],
		)
		keycloak_server.add_user(
			sync_fakes.keycloak_user(subject=second_subject, email="second@company-a.example.test"),
			[org_alpha],
		)

		site_clients = frozenset({"site-company-a-service", "site-company-b-service"})
		service_settings = Settings(
			keycloak_public_url=keycloak_server.url,
			realm=sync_fakes.ISSUER_REALM,
			client_id="identity-sync",
			client_secret=uuid4().hex,
			press_url=press_target.url,
			tenants=(
				Tenant(name="company-a", base_url=tenant_alpha.url, organization="company-a"),
				Tenant(name="company-b", base_url=tenant_beta.url, organization="company-b"),
			),
			webhook_secret=sync_fakes.WEBHOOK_SECRET,
			db_path=":memory:",
			admin_scope=sync_fakes.ADMIN_SCOPE,
			digest_key=sync_fakes.DIGEST_KEY,
			http_timeout=5.0,
			realm_id=sync_fakes.REALM_ID,
			execute_azp=site_clients,
			session_azp=site_clients,
			operator_azp=frozenset({"identity-sync-operator"}),
			preview_azp=frozenset({"ai-agent"}),
			deletion_azp=frozenset({"press-service"}),
			trial_azp=frozenset({"press-service"}),
		)
		sync_app = build_app(service_settings, sleep=lambda _pause: None)
		self.addCleanup(sync_app.close)

		press_site = FakeSite(
			writable_teams=("company-a", "company-b"),
			readable_teams=("company-a", "company-b"),
		)
		press_bearer = press_site.bearer_value
		unauthorized_bearer = uuid4().hex

		def verify_bearer(raw_bearer: str) -> dict[str, object]:
			if raw_bearer == press_bearer:
				return {"azp": "press-service", "aud": "identity-sync"}
			if raw_bearer == unauthorized_bearer:
				return {"azp": "site-company-a-service", "aud": "identity-sync"}
			raise TokenRejected("invalid_bearer")

		clock_now = 1_795_000_000.0
		sync_httpd = make_server(
			sync_app,
			verify_bearer,
			host="127.0.0.1",
			port=0,
			request_timeout=2.0,
			clock=lambda: clock_now,
		)
		server_thread = threading.Thread(
			target=sync_httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
		)
		server_thread.start()
		self.addCleanup(server_thread.join, 5)
		self.addCleanup(sync_httpd.server_close)
		self.addCleanup(sync_httpd.shutdown)
		sync_port = sync_httpd.server_address[1]
		sync_url = f"http://127.0.0.1:{sync_port}"

		for seq_num, member_subject in enumerate((first_subject, second_subject), start=1):
			verified_event = Event(
				id=f"verify-{seq_num}",
				kind="user",
				type="VERIFY_EMAIL",
				realm=sync_fakes.ISSUER_REALM,
				time=seq_num,
				user_id=member_subject,
			)
			self.assertEqual(sync_app.processor.handle(verified_event).status, "processed")

		for member_subject in (first_subject, second_subject):
			deletion_connection = http.client.HTTPConnection("127.0.0.1", sync_port, timeout=10.0)
			try:
				deletion_body = json.dumps(
					{
						"issuer": service_settings.issuer,
						"subject": member_subject,
						"reauthenticated_at": int(clock_now) - 5,
					}
				).encode("utf-8")
				deletion_connection.request(
					"POST",
					"/v1/account-deletions",
					body=deletion_body,
					headers={
						"Authorization": f"Bearer {press_site.bearer_value}",
						"Content-Type": "application/json",
					},
				)
				deletion_reply = deletion_connection.getresponse()
				parsed_deletion = json.loads(deletion_reply.read().decode("utf-8"))
				self.assertEqual(deletion_reply.status, 200)
				self.assertEqual(parsed_deletion["status"], "processed")
			finally:
				deletion_connection.close()

		def loopback_get(url: str, *, headers=None, params=None, timeout=None, allow_redirects=None, stream=None):
			del timeout, allow_redirects, stream
			parsed_target = urlsplit(url)
			query_string = urlencode(params or {})
			target_path = f"{parsed_target.path}?{query_string}" if query_string else parsed_target.path
			connection = http.client.HTTPConnection("127.0.0.1", parsed_target.port, timeout=10.0)
			try:
				connection.request("GET", target_path, headers=dict(headers or {}))
				http_reply = connection.getresponse()
				raw_payload = json.loads(http_reply.read().decode("utf-8"))
				return FakeUpstreamResponse(http_reply.status, raw_payload)
			finally:
				connection.close()

		def exercise_live(domain, endpoint):
			sys.modules["frappe"].conf.identity_sync_url = sync_url
			sys.modules["requests"].get = loopback_get
			alpha_report = endpoint.sync_deletion_history("company-a")
			beta_report = endpoint.sync_deletion_history("company-b")

			press_site.bearer_value = unauthorized_bearer
			with self.assertRaises(domain.BadGateway):
				endpoint.sync_deletion_history("company-a")
			return alpha_report, beta_report

		alpha_report, beta_report = self.run_with_site(press_site, exercise_live)
		self.assertEqual(alpha_report["team"], "company-a")
		self.assertEqual(alpha_report["total_deleted"], 2)
		self.assertEqual(len(alpha_report["entries"]), 2)
		self.assertEqual(beta_report, {"team": "company-b", "total_deleted": 0, "entries": []})


if __name__ == "__main__":
	unittest.main()
