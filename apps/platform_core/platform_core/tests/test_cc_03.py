# SPDX-License-Identifier: MIT
"""CC-03: Block another company's record across list and direct read requests."""

from __future__ import annotations

import json
import unittest
from contextlib import ExitStack
from dataclasses import dataclass, replace
from importlib.util import find_spec
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from platform_core.site_guard import (
	SESSION_SITE_FIELD,
	InMemorySessionSiteStore,
	RequestSiteContext,
	SessionSiteStore,
	SiteGuard,
)

SITE_A = "company-a.example.test"
SITE_B = "company-b.example.test"
USER_A = "member.a@company-a.example.test"
USER_B = "member.b@company-b.example.test"
SESSION_A = "sid-company-a-0001"
SESSION_B = "sid-company-b-0001"
SESSION_B_SHARED_USER = "sid-company-b-shared-0002"
DOCTYPE = "PLT Test Note"
ITEM_A1 = "ITEM-A-0001"
ITEM_A1_TITLE = "Unique record O1 in company A"


@dataclass(frozen=True, slots=True)
class StoredRecord:
	"""Synthetic record stored inside a single company site database."""

	doctype: str
	name: str
	title: str
	owner: str


class _FakeRuntime:
	"""Test double injected into `SiteGuard` through its constructor."""

	def __init__(self) -> None:
		self.site = ""
		self.sid = ""
		self.user = "Guest"
		self.context: RequestSiteContext | None = None
		self.cleared = False

	def active_site(self) -> str:
		return self.site

	def current_session(self) -> tuple[str, str]:
		return self.sid, self.user

	def request_context(self) -> RequestSiteContext | None:
		return self.context

	def clear_untrusted_session(self) -> None:
		self.cleared = True
		self.sid = "Guest"
		self.user = "Guest"

	def deny(self) -> None:
		raise PermissionError("Site verification failed")


class _IsolatedCompanyCatalog:
	"""Two-site repository harness guarded by an injected `SiteGuard`."""

	def __init__(self, guard: SiteGuard, runtime: _FakeRuntime, store: SessionSiteStore) -> None:
		self._guard = guard
		self._runtime = runtime
		self._store = store
		self._records: dict[str, dict[str, StoredRecord]] = {SITE_A: {}, SITE_B: {}}
		self._sessions: dict[str, tuple[str, str]] = {}

	def open_session(self, site: str, sid: str, user: str) -> None:
		self._runtime.site = site
		self._runtime.sid = sid
		self._runtime.user = user
		self._guard.bind_session()
		self._sessions[sid] = (site, user)

	def insert_record(self, site: str, record: StoredRecord) -> None:
		self._records[site][record.name] = record

	def _prepare_request(
		self,
		*,
		target_site: str,
		host_site: str,
		path: str,
		sid: str,
		header_site: str = "",
		query_site: str = "",
		edge_forwarded: bool = False,
	) -> None:
		active_site = header_site or target_site
		session_entry = self._sessions.get(sid)
		if session_entry is not None:
			_recorded_site, session_user = session_entry
			bound_site = self._store.bound_site(sid)
			active_sid = sid
		else:
			session_user = "Guest"
			bound_site = ""
			active_sid = "Guest"
		self._runtime.site = active_site
		self._runtime.sid = active_sid
		self._runtime.user = session_user
		self._runtime.cleared = False
		self._runtime.context = RequestSiteContext(
			active_site=active_site,
			initialised=True,
			method="GET",
			path=path,
			command="",
			host_site=host_site,
			header_site=header_site,
			query_site=query_site,
			edge_forwarded=edge_forwarded,
			has_authorization_header=False,
			raw_session_id=sid,
			session_id=active_sid,
			session_user=session_user,
			session_site=bound_site,
		)
		self._guard.verify_request(after_auth=True)

	def list_records(
		self, *, site: str, sid: str, header_site: str = "", query_site: str = ""
	) -> list[StoredRecord]:
		self._prepare_request(
			target_site=site,
			host_site=site,
			path=f"/api/v2/document/{DOCTYPE}",
			sid=sid,
			header_site=header_site,
			query_site=query_site,
		)
		return list(self._records[self._runtime.site].values())

	def read_record(
		self,
		name: str,
		*,
		site: str,
		sid: str,
		header_site: str = "",
		query_site: str = "",
	) -> StoredRecord:
		self._prepare_request(
			target_site=site,
			host_site=site,
			path=f"/api/v2/document/{DOCTYPE}/{name}",
			sid=sid,
			header_site=header_site,
			query_site=query_site,
		)
		record = self._records[self._runtime.site].get(name)
		if record is None:
			raise LookupError(name)
		return record


class TestSiteGuardService(unittest.TestCase):
	"""Unit tests for constructor-injected `SiteGuard` across Company A and Company B."""

	def setUp(self) -> None:
		self.runtime = _FakeRuntime()
		self.store = InMemorySessionSiteStore()
		self.guard = SiteGuard(runtime=self.runtime, session_store=self.store)
		self.catalog = _IsolatedCompanyCatalog(self.guard, self.runtime, self.store)
		self.catalog.open_session(SITE_A, SESSION_A, USER_A)
		self.catalog.open_session(SITE_B, SESSION_B, USER_B)
		self.item = StoredRecord(doctype=DOCTYPE, name=ITEM_A1, title=ITEM_A1_TITLE, owner=USER_A)
		self.catalog.insert_record(SITE_A, self.item)

	def test_cc_03_a_authorized_company_session_reads_item_via_list_and_address(self) -> None:
		self.assertEqual(self.store.bound_site(SESSION_A), SITE_A)
		self.assertEqual(self.store.bound_site(SESSION_B), SITE_B)

		listed = self.catalog.list_records(site=SITE_A, sid=SESSION_A)
		direct = self.catalog.read_record(ITEM_A1, site=SITE_A, sid=SESSION_A)

		self.assertEqual(listed, [self.item])
		self.assertEqual(direct, self.item)

	def test_cc_03_b_second_company_cannot_read_first_company_item(self) -> None:
		self.assertEqual(self.catalog.list_records(site=SITE_B, sid=SESSION_B), [])
		with self.assertRaises(LookupError):
			self.catalog.read_record(ITEM_A1, site=SITE_B, sid=SESSION_B)

		with self.assertRaises(PermissionError):
			self.catalog.list_records(site=SITE_A, sid=SESSION_B)
		self.assertTrue(self.runtime.cleared)

		with self.assertRaises(PermissionError):
			self.catalog.read_record(ITEM_A1, site=SITE_A, sid=SESSION_B)
		self.assertTrue(self.runtime.cleared)

		with self.assertRaises(PermissionError):
			self.catalog.list_records(site=SITE_B, sid=SESSION_B, header_site=SITE_A)
		with self.assertRaises(PermissionError):
			self.catalog.read_record(ITEM_A1, site=SITE_B, sid=SESSION_B, header_site=SITE_A)

		with self.assertRaises(PermissionError):
			self.catalog.list_records(site=SITE_B, sid=SESSION_B, query_site=SITE_A)
		with self.assertRaises(PermissionError):
			self.catalog.read_record(ITEM_A1, site=SITE_B, sid=SESSION_B, query_site=SITE_A)

	def test_edge_forwarded_loopback_cannot_select_site_with_header(self) -> None:
		base_context = RequestSiteContext(
			active_site=SITE_A,
			initialised=True,
			method="GET",
			path=f"/api/v2/document/{DOCTYPE}/{ITEM_A1}",
			command="",
			host_site="localhost",
			header_site=SITE_A,
			query_site="",
			edge_forwarded=True,
			has_authorization_header=False,
			raw_session_id=SESSION_A,
			session_id=SESSION_A,
			session_user=USER_A,
			session_site=SITE_A,
		)
		self.runtime.context = base_context
		with self.assertRaises(PermissionError):
			self.guard.verify_request(after_auth=True)

		# Local development without edge proxy headers may still route loopback via X-Frappe-Site-Name.
		self.runtime.context = replace(base_context, edge_forwarded=False)
		self.guard.verify_request(after_auth=True)


class _FakeFieldMeta:
	def get_field(self, _fieldname: str):
		return None


class _FakeDocument(dict):
	def __init__(self, record: StoredRecord, permitted_users: set[str]):
		payload = {
			"doctype": record.doctype,
			"name": record.name,
			"title": record.title,
			"owner": record.owner,
		}
		super().__init__(payload)
		self.doctype = record.doctype
		self.name = record.name
		self.title = record.title
		self.owner = record.owner
		self.meta = _FakeFieldMeta()
		self._permitted_users = permitted_users

	def get_table_fields(self):
		return []

	def check_permission(self, ptype: str = "read") -> None:
		import frappe

		if ptype != "read" or frappe.session.user not in self._permitted_users:
			raise frappe.PermissionError

	def apply_fieldlevel_read_permissions(self) -> None:
		return None

	def copy_with_fieldlevel_read_permissions(self):
		return self.as_dict()

	def as_dict(self) -> dict[str, str]:
		return {
			"doctype": self.doctype,
			"name": self.name,
			"title": self.title,
			"owner": self.owner,
		}


class _FakeListQuery:
	def __init__(self, rows: list[dict[str, str]]):
		self._rows = rows

	def run(self, *, as_dict: bool = True, debug: bool = False):
		if as_dict:
			return [dict(row) for row in self._rows]
		return [tuple(row.values()) for row in self._rows]


@unittest.skipIf(find_spec("frappe") is None, "Requires Frappe to run WSGI application tests.")
class TestCrossCompanyRecordIsolationWSGI(unittest.TestCase):
	"""Exercise real Frappe WSGI list and direct read routes across two company sites."""

	def setUp(self):
		self.site_configs = {
			SITE_A: {
				"db_name": "db_company_a",
				"db_type": "mariadb",
				"allow_cors": [],
				"allowed_referrers": [],
			},
			SITE_B: {
				"db_name": "db_company_b",
				"db_type": "mariadb",
				"allow_cors": [],
				"allowed_referrers": [],
			},
		}
		# Item O1 (ITEM_A1) exists only inside Company A's database.
		self.records_by_site: dict[str, dict[str, StoredRecord]] = {
			SITE_A: {
				ITEM_A1: StoredRecord(
					doctype=DOCTYPE,
					name=ITEM_A1,
					title=ITEM_A1_TITLE,
					owner=USER_A,
				)
			},
			SITE_B: {},
		}
		self.members_by_site: dict[str, set[str]] = {
			SITE_A: {USER_A},
			SITE_B: {USER_B, USER_A},
		}
		self.sessions: dict[str, dict] = {}
		self._create_company_session(SITE_A, SESSION_A, USER_A)
		self._create_company_session(SITE_B, SESSION_B, USER_B)
		# A session opened on Company B by the same e-mail address must still remain bound to SITE_B.
		self._create_company_session(SITE_B, SESSION_B_SHARED_USER, USER_A)

	def _create_company_session(self, site: str, sid: str, user: str) -> None:
		import frappe

		from platform_core.identity import session_policy

		def _open():
			cache = Mock()
			cache.hget.return_value = {}
			with (
				patch("frappe.get_site_config", lambda **_kwargs: frappe._dict(self.site_configs[site])),
				patch("frappe.setup_module_map", lambda **_kwargs: None),
				patch("frappe.cache", cache),
				patch("frappe.client_cache", Mock()),
			):
				frappe.init(site, sites_path=".", force=True)
				try:
					frappe.local.session = frappe._dict(
						user=user,
						sid=sid,
						data=frappe._dict(
							user=user,
							creation="2026-12-23 08:00:00",
							last_updated="2026-12-23 08:00:00",
							session_expiry="01:00:00",
							user_type="System User",
						),
					)
					frappe.local.cache = {}
					with patch.object(session_policy, "mark_activity", lambda *_args, **_kwargs: None):
						session_policy.on_session_creation()
					self.sessions[sid] = {
						"user": user,
						"sid": sid,
						"data": dict(frappe.local.session.data),
					}
				finally:
					frappe.destroy()

		self._run_in_thread(_open)

	@staticmethod
	def _run_in_thread(fn):
		outcome: dict[str, object] = {}

		def _target():
			try:
				outcome["value"] = fn()
			except BaseException as exc:
				outcome["error"] = exc

		worker = Thread(target=_target)
		worker.start()
		worker.join()
		if "error" in outcome:
			raise outcome["error"]  # type: ignore[misc]
		return outcome.get("value")

	def _dispatch(
		self,
		path: str,
		*,
		host: str,
		sid: str | None = None,
		headers: dict[str, str] | None = None,
		query: dict[str, str] | None = None,
		shared_session_lookup: bool = False,
	):
		import frappe
		import frappe.app
		import frappe.auth
		from werkzeug.test import Client
		from werkzeug.wrappers import Response

		from platform_core import hooks

		def _call():
			with ExitStack() as stack:
				cache = Mock()
				cache.get_value.return_value = 1_900_000_000
				cache.hget.return_value = {}

				def _site_config(**_kwargs):
					active = getattr(frappe.local, "site", None) or host
					if active not in self.site_configs:
						raise frappe.DoesNotExistError(active)
					return frappe._dict(self.site_configs[active])

				def _set_session(_http_request):
					request = frappe.local.request
					raw_sid = request.cookies.get("sid") or frappe.form_dict.get("sid")
					record = self.sessions.get(raw_sid or "")
					active_site = frappe.local.site
					same_site = bool(record and record["data"].get(SESSION_SITE_FIELD) == active_site)
					if record and (shared_session_lookup or same_site):
						frappe.local.session = frappe._dict(
							user=record["user"],
							sid=record["sid"],
							data=frappe._dict(dict(record["data"])),
						)
					else:
						if raw_sid and raw_sid != "Guest":
							frappe.response["session_expired"] = 1
						frappe.local.session = frappe._dict(user="Guest", sid="Guest", data=frappe._dict())

				def _get_doc(doctype: str, name: str | None = None, **_kwargs):
					active_site = frappe.local.site
					stored = self.records_by_site.get(active_site, {}).get(str(name))
					if doctype != DOCTYPE or stored is None:
						raise frappe.DoesNotExistError
					allowed = set(self.members_by_site.get(active_site, set())) | {"Guest"}
					return _FakeDocument(stored, allowed)

				def _get_query(
					table: str, fields=None, filters=None, ignore_permissions: bool = True, **_kwargs
				):
					active_site = frappe.local.site
					if not ignore_permissions and frappe.session.user not in self.members_by_site.get(
						active_site, set()
					):
						raise frappe.PermissionError
					if table != DOCTYPE:
						return _FakeListQuery([])
					selected = list(fields) if fields else ["name", "title"]
					rows = []
					for stored in self.records_by_site.get(active_site, {}).values():
						row_fields = {"name": stored.name, "title": stored.title, "owner": stored.owner}
						if isinstance(filters, dict) and any(
							row_fields.get(k) != v for k, v in filters.items()
						):
							continue
						rows.append({key: row_fields[key] for key in selected if key in row_fields})
					return _FakeListQuery(rows)

				def _get_list(doctype: str, fields=None, filters=None, **_kwargs):
					return _get_query(doctype, fields=fields, filters=filters, ignore_permissions=False).run(
						as_dict=True
					)

				def _get_hooks(name=None, default=None, **_kwargs):
					values = {
						"before_request": [
							"platform_core.identity.session_policy.before_request",
							"platform_core.shell.native_metadata.guard_website_rpc_before_request",
						],
						"auth_hooks": [
							"platform_core.shell.native_metadata.guard_native_metadata",
						],
						"website_user_allowed_methods": hooks.website_user_allowed_methods,
						"override_whitelisted_methods": {},
					}
					return values.get(name, default if default is not None else [])

				replacements = {
					"frappe.app._site": None,
					"frappe.get_site_config": _site_config,
					"frappe.setup_module_map": lambda **_kwargs: None,
					"frappe.connect": lambda **_kwargs: None,
					"frappe.cache": cache,
					"frappe.client_cache": Mock(),
					"frappe.get_hooks": _get_hooks,
					"frappe.get_installed_apps": lambda *_args, **_kwargs: ["frappe", "platform_core"],
					"frappe.get_system_settings": lambda *_args: None,
					"frappe.auth.HTTPRequest.set_session": _set_session,
					"frappe.auth.HTTPRequest.set_lang": lambda _instance: None,
					"frappe.auth.get_expiry_in_seconds": lambda: 3600,
					"frappe.app.sync_database": lambda: None,
					"frappe.app.log_request": lambda *_args: None,
					"frappe.app.log_error_snapshot": lambda *_args: None,
					"frappe.app.run_after_request_hooks": lambda *_args: None,
					"frappe.app.is_oauth_metadata_enabled": lambda *_args: False,
					"frappe.api.add_data_to_monitor": lambda **_kwargs: None,
					"frappe.api.capture_app_heartbeat": lambda *_args: None,
					"frappe.monitor.get_trace_id": lambda: None,
					"frappe.utils.response.is_traceback_allowed": lambda: False,
					"frappe.get_doc": _get_doc,
					"frappe.qb": SimpleNamespace(get_query=_get_query),
					"frappe.client.get_list": _get_list,
					"frappe.model.document.get_controller": lambda _doctype: object,
					"frappe.permissions.has_permission": lambda *_args, **_kwargs: (
						frappe.session.user in self.members_by_site.get(frappe.local.site, set())
					),
					"platform_core.shell.native_metadata.is_system_user": lambda: True,
					"platform_core.shell.native_metadata.get_server_script_map": lambda: {},
					"platform_core.identity.session_policy._lifespan_reached": lambda: False,
					"platform_core.identity.session_policy._idle_limit_reached": lambda _sid: False,
					"platform_core.identity.session_policy.mark_activity": lambda *_args: None,
				}
				for target, replacement in replacements.items():
					stack.enter_context(patch(target, replacement))

				client = Client(frappe.app.application, Response)
				request_headers = {"Accept": "application/json", **(headers or {})}
				if sid is not None:
					client.set_cookie("sid", sid, domain=host)
				full_path = f"{path}?{urlencode(query)}" if query else path
				return client.open(
					full_path,
					method="GET",
					base_url=f"https://{host}",
					headers=request_headers,
				)

		return self._run_in_thread(_call)

	def test_cc_03_a_first_company_reads_item_from_list_and_direct_address(self):
		"""CC-03-A: Company A's authorized session sees item O1 from both list and direct address."""
		self.assertEqual(self.sessions[SESSION_A]["data"].get(SESSION_SITE_FIELD), SITE_A)
		self.assertEqual(self.sessions[SESSION_B]["data"].get(SESSION_SITE_FIELD), SITE_B)

		for base_route in ("/api/v2/document", "/api/resource"):
			with self.subTest(route=base_route):
				list_response = self._dispatch(
					f"{base_route}/{DOCTYPE}",
					host=SITE_A,
					sid=SESSION_A,
					query={"fields": json.dumps(["name", "title"])},
				)
				self.assertEqual(list_response.status_code, 200, list_response.data)
				listed_items = list_response.json["data"]
				self.assertEqual(listed_items, [{"name": ITEM_A1, "title": ITEM_A1_TITLE}])

				direct_response = self._dispatch(
					f"{base_route}/{DOCTYPE}/{ITEM_A1}",
					host=SITE_A,
					sid=SESSION_A,
				)
				self.assertEqual(direct_response.status_code, 200, direct_response.data)
				direct_item = direct_response.json["data"]
				self.assertEqual(direct_item["name"], listed_items[0]["name"])
				self.assertEqual(direct_item["title"], listed_items[0]["title"])

	def test_cc_03_b_second_company_cannot_read_first_item_from_list_or_direct_address(self):
		"""CC-03-B: Company B's session cannot obtain item O1 through list or direct address."""
		routes = (
			(f"/api/v2/document/{DOCTYPE}", f"/api/v2/document/{DOCTYPE}/{ITEM_A1}"),
			(f"/api/resource/{DOCTYPE}", f"/api/resource/{DOCTYPE}/{ITEM_A1}"),
		)
		for list_path, direct_path in routes:
			# 1. Requesting list and direct address on Company B's own site never returns Company A's item.
			own_list = self._dispatch(
				list_path,
				host=SITE_B,
				sid=SESSION_B,
				query={"fields": json.dumps(["name", "title"])},
			)
			self.assertEqual(own_list.status_code, 200, own_list.data)
			self.assertEqual(own_list.json["data"], [])

			own_direct = self._dispatch(
				direct_path,
				host=SITE_B,
				sid=SESSION_B,
			)
			self.assertIn(own_direct.status_code, (403, 404), own_direct.data)
			self.assertNotIn(ITEM_A1_TITLE, own_direct.get_data(as_text=True))

			# 2. Using Company B's sessions (including a session opened by a shared e-mail on SITE_B)
			# against Company A's site is denied on both list and direct address paths.
			for foreign_sid in (SESSION_B, SESSION_B_SHARED_USER):
				for shared_lookup in (False, True):
					for path in (list_path, direct_path):
						with self.subTest(
							case="foreign_session_on_site_a",
							sid=foreign_sid,
							shared=shared_lookup,
							path=path,
						):
							denied = self._dispatch(
								path,
								host=SITE_A,
								sid=foreign_sid,
								shared_session_lookup=shared_lookup,
							)
							self.assertIn(denied.status_code, (401, 403), denied.data)
							self.assertNotIn(ITEM_A1_TITLE, denied.get_data(as_text=True))

			# 3. Spoofing X-Frappe-Site-Name to point Company B's request at Company A's site is denied.
			for sid in (SESSION_B, SESSION_A):
				for path in (list_path, direct_path):
					with self.subTest(case="header_site_spoof", sid=sid, path=path):
						spoofed = self._dispatch(
							path,
							host=SITE_B,
							sid=sid,
							headers={"X-Frappe-Site-Name": SITE_A},
						)
						self.assertEqual(spoofed.status_code, 403, spoofed.data)
						self.assertNotIn(ITEM_A1_TITLE, spoofed.get_data(as_text=True))

			# 4. Passing a foreign site query parameter on list or direct read is denied.
			for path in (list_path, direct_path):
				with self.subTest(case="query_site_spoof", path=path):
					spoofed_query = self._dispatch(
						path,
						host=SITE_B,
						sid=SESSION_B,
						query={"site": SITE_A},
					)
					self.assertEqual(spoofed_query.status_code, 403, spoofed_query.data)
					self.assertNotIn(ITEM_A1_TITLE, spoofed_query.get_data(as_text=True))


if __name__ == "__main__":
	unittest.main()
