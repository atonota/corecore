# SPDX-License-Identifier: MIT
"""CC-P439 acceptance tests: Raven opens with the panel session and follows the company membership.

Raven v3.3.0 is a separate app of the trial site (docs/decisions/0049-raven-trial.md). Each test opens
two isolated "cc-p439" trial sites with Raven installed: company A and company B. Each site has its own
Raven channels and messages. Members are invented and are Website Users, as idpass provisions them.

- CC-P439-A: an A member with the panel session goes to Raven. The `/raven` page and Raven's own
  methods take the same session. Sign-in is not asked again.
- CC-P439-B: the A membership ends. The member's channels and old messages do not open, also with a
  token that has no session record (the Raven native app signs in with OAuth).
- CC-P439-C: an A member asks for a channel of company B. The answer is the same as for a channel
  that does not exist, so the B channel's existence is not shown.

The tests call the product where Frappe calls it: the `auth_hooks` entry of `hooks.py`, the Website
User method guard (`native_metadata.guard_native_metadata`), the record permission hooks
(`access.hooks.has_permission` and `query_conditions`) and the membership record event
(`site_membership.close_membership`). Frappe and Raven are represented by in-memory stand-ins.
The host check of `site_guard`, Access Rules and support operators are outside this task and are off.
"""

from __future__ import annotations

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
HOOKS = PACKAGE / "hooks.py"
MEMBERSHIP = "PLT Organization Membership"
RAVEN_GUARD = "platform_core.access.raven_access.guard_request"
RAVEN_SETTINGS_STEP = "platform_core.access.raven_access.apply_settings"
MEMBER = "deniz@cc-p439-a.example.test"
COLLEAGUE = "ece@cc-p439-a.example.test"
A_CHANNEL = "cc-p439-a-genel"
B_CHANNEL = "cc-p439-b-finans"
OLD_MESSAGE = "cc-p439-a-msg-0001"


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	created.__path__ = []
	return created


class _PermissionError(PermissionError):
	http_status_code = 403


class _DoesNotExistError(LookupError):
	http_status_code = 404


class _ValidationError(ValueError):
	http_status_code = 417


class _Criterion:
	"""The pypika criterion of a list condition. `matches` evaluates it on one row."""

	def __init__(self, predicate):
		self.matches = predicate

	@staticmethod
	def all(criteria):
		parts = list(criteria)
		return _Criterion(lambda row: all(part.matches(row) for part in parts))


class _Term:
	def __init__(self, resolver):
		self.resolver = resolver

	def __eq__(self, other):  # type: ignore[override]
		return _Criterion(lambda row: self.resolver(row) == other.resolver(row))

	__hash__ = object.__hash__


class _Dict(dict):
	def __getattr__(self, name):
		return self.get(name)


def _named(module: str, name: str, function):
	"""A whitelisted function as Frappe resolves it: the module path is the dotted name."""
	function.__module__ = module
	function.__name__ = function.__qualname__ = name
	return function


# Raven v3.3.0 methods the web client calls, and the generic Frappe methods it calls on Raven types.
GET_ALL_CHANNELS = _named("raven.api.raven_channel", "get_all_channels", lambda: [])
GET_MESSAGES = _named("raven.api.chat_stream", "get_messages", lambda channel_id: [])
GET_VALUE = _named("frappe.client", "get_value", lambda doctype, fieldname, filters=None: None)
DELETE_DOC = _named("frappe.client", "delete", lambda doctype, name: None)
UPLOAD_FILE = _named("frappe.handler", "upload_file", lambda: None)
METHODS = {f"{function.__module__}.{function.__name__}": function for function in (
	GET_ALL_CHANNELS, GET_MESSAGES, GET_VALUE, DELETE_DOC, UPLOAD_FILE)}


class TrialSite:
	"""One isolated "cc-p439" trial site: its company, memberships, roles and Raven records."""

	def __init__(self, name: str, organization: str) -> None:
		self.name = name
		self.organization = organization
		self.memberships: dict[str, dict] = {}
		self.roles: dict[str, list[str]] = {}
		self.records: dict[tuple[str, str], dict] = {}
		self.role_desk_access = {"Raven User": 1, "Raven Admin": 1}
		self.raven_settings = {
			"enable_ai_integration": 1,
			"enable_openai_services": 1,
			"enable_local_llm": 0,
			"enable_google_apis": 1,
		}
		self.cleared_sessions: list[str] = []

	def add_member(self, user: str, roles=("Raven User",)) -> dict:
		record = _Dict(name=f"{self.name}-m{len(self.memberships) + 1}", user=user,
			organization=self.organization, status="active")
		self.memberships[record.name] = record
		self.roles[user] = list(roles)
		return record


class _Database:
	def __init__(self, harness: Harness) -> None:
		self.harness = harness
		self.after_commit = None

	@property
	def site(self) -> TrialSite:
		return self.harness.site

	def exists(self, doctype, filters=None):
		if doctype == MEMBERSHIP:
			for record in self.site.memberships.values():
				if all(self._match(record.get(field), wanted) for field, wanted in (filters or {}).items()):
					return record.name
			return None
		if doctype == "Role":
			return filters if filters in self.site.role_desk_access else None
		return None

	@staticmethod
	def _match(stored, wanted) -> bool:
		if isinstance(wanted, tuple) and wanted[0] == "!=":
			return stored != wanted[1]
		return stored == wanted

	def get_single_value(self, doctype, fieldname):
		return self.site.raven_settings.get(fieldname) if doctype == "Raven Settings" else None

	def set_single_value(self, doctype, values, setting=None):
		if doctype != "Raven Settings":
			raise AssertionError(f"unexpected single record {doctype}")
		self.site.raven_settings.update(values if isinstance(values, dict) else {values: setting})


class _Role(SimpleNamespace):
	def save(self):
		self.site.role_desk_access[self.name] = self.desk_access


class Harness:
	"""The Frappe boundary of the product, bound to the site that serves the current request."""

	def __init__(self) -> None:
		self.site: TrialSite | None = None
		self.frappe = self._frappe()

	def _frappe(self) -> types.ModuleType:
		harness = self

		def throw(message, exc=_ValidationError, *unused_args, **unused_kwargs):
			raise exc(message)

		def get_doc(doctype, name=None):
			if doctype != "Role":
				raise AssertionError(f"unexpected record {doctype}")
			return _Role(site=harness.site, name=name, desk_access=harness.site.role_desk_access[name])

		def get_roles(user=None):
			user = user or frappe.session.user
			return ["Guest", *harness.site.roles.get(user, [])]

		frappe = _module(
			"frappe",
			_=lambda text, *unused_args, **unused_kwargs: text,
			_dict=_Dict,
			whitelist=lambda *unused_args, **unused_kwargs: (lambda function: function),
			PermissionError=_PermissionError,
			DoesNotExistError=_DoesNotExistError,
			ValidationError=_ValidationError,
			AuthenticationError=type("AuthenticationError", (Exception,), {"http_status_code": 401}),
			SessionExpired=type("SessionExpired", (Exception,), {"http_status_code": 401}),
			throw=throw,
			flags=_Dict(),
			form_dict=_Dict(),
			conf=_Dict(),
			local=SimpleNamespace(request=None, site=None, conf=_Dict(), request_cache={}),
			session=_Dict(user="Guest", sid="Guest", data=_Dict()),
			cache=SimpleNamespace(
				values={},
				get_value=lambda key, *unused_args, **unused_kwargs: frappe.cache.values.get(key),
				set_value=lambda key, cached, *unused_args, **unused_kwargs: frappe.cache.values.update({key: cached}),
				delete_value=lambda key: frappe.cache.values.pop(key, None),
			),
			get_roles=get_roles,
			get_doc=get_doc,
			# Frappe reads the hooks of the installed apps. Here only the core's `hooks.py` adds entries.
			# The listed portal methods of the core are outside this task and stay out of the list.
			get_hooks=lambda name=None, *unused_args, **unused_kwargs: (
				[] if name == "website_user_allowed_methods" else _hook_list(name)),
			get_installed_apps=lambda *unused_args, **unused_kwargs: ["frappe", "platform_core", "raven"],
			get_request_header=lambda name, default=None: default,
			override_whitelisted_method=lambda method: method,
			get_attr=lambda name: METHODS.get(name) or _product_attribute(name),
			clear_cache=lambda **unused_kwargs: None,
			qb=SimpleNamespace(DocType=lambda doctype: {}),
		)
		frappe.db = _Database(self)
		return frappe

	def stand_ins(self) -> dict[str, types.ModuleType]:
		frappe = self.frappe
		harness = self

		def match(environ):
			path = environ["PATH_INFO"]
			if path.startswith("/api/method/"):
				return v1.handle_rpc_call, {"method": path[len("/api/method/"):]}
			raise http_exception()

		v1 = _module("frappe.api.v1", handle_rpc_call=object())
		v2 = _module("frappe.api.v2", handle_rpc_call=object(), logout=object(), get_meta=object())
		http_exception = type("HTTPException", (Exception,), {})
		url_map = SimpleNamespace(bind_to_environ=lambda environ: SimpleNamespace(match=lambda: match(environ)))
		sessions = _module(
			"frappe.sessions",
			clear_sessions=lambda user=None, keep_current=False, force=False: harness.site.cleared_sessions.append(user),
		)
		frappe.sessions = sessions
		frappe_utils = _module("frappe.utils", cint=lambda number: int(number or 0), cstr=str)
		frappe_utils.caching = _module("frappe.utils.caching", request_cache=lambda function: function)
		frappe.utils = frappe_utils
		pypika_terms = _module(
			"pypika.terms", Criterion=_Criterion, Term=_Term,
			ValueWrapper=lambda literal: _Term(lambda _row: literal),
		)
		return {
			"frappe": frappe,
			"frappe.sessions": sessions,
			"frappe.utils": frappe_utils,
			"frappe.utils.caching": frappe_utils.caching,
			"frappe.utils.password": _module("frappe.utils.password", get_encryption_key=None),
			"frappe.utils.response": _module("frappe.utils.response", make_access_log=None, send_private_file=None),
			"frappe.model": _module("frappe.model"),
			"frappe.model.document": _module("frappe.model.document", Document=object),
			"frappe.api": _module("frappe.api", API_URL_MAP=url_map, v1=v1, v2=v2),
			"frappe.api.v1": v1,
			"frappe.api.v2": v2,
			"frappe.core": _module("frappe.core"),
			"frappe.core.doctype": _module("frappe.core.doctype"),
			"frappe.core.doctype.server_script": _module("frappe.core.doctype.server_script"),
			"frappe.core.doctype.server_script.server_script_utils": _module(
				"frappe.core.doctype.server_script.server_script_utils", get_server_script_map=lambda: {}),
			"frappe.handler": _module("frappe.handler", get_attr=lambda name: METHODS[name], logout=object()),
			"frappe.modules": _module("frappe.modules"),
			"frappe.modules.utils": _module("frappe.modules.utils", load_doctype_module=None),
			"frappe.permissions": _module(
				"frappe.permissions",
				# Members are Website Users: Frappe's check reads the user type of the session.
				is_system_user=lambda user=None: False,
			),
			"werkzeug": _module("werkzeug"),
			"werkzeug.exceptions": _module("werkzeug.exceptions", HTTPException=http_exception),
			"pypika": _module("pypika", Case=object, terms=pypika_terms),
			"pypika.terms": pypika_terms,
			"platform_core.shell.api": _module("platform_core.shell.api", forget_user_bootstrap=lambda user: None),
			"platform_core.identity.mcp_tokens": _module(
				"platform_core.identity.mcp_tokens", mcp_oauth_config=None, verify_mcp_token=None),
			"oidc_verify": _module(
				"oidc_verify", JwksUnavailable=Exception, TokenError=Exception, verify_access_token=None),
		}

	def serve(self, site: TrialSite, user: str, path: str, *, sid: str | None = None, form=None) -> None:
		"""One request on `site`. A token identity has no session record: Frappe sets `sid` to the user."""
		self.site = site
		frappe = self.frappe
		frappe.local.site = site.name
		frappe.conf.clear()
		frappe.conf.update(keycloak_organization_id=site.organization, identity_keycloak_only=1)
		frappe.local.request = SimpleNamespace(path=path, method="GET", environ={"PATH_INFO": path}, headers={})
		frappe.form_dict.clear()
		frappe.form_dict.update(form or {})
		frappe.session.update(user=user, sid=sid or user, data=_Dict())


def _product_attribute(dotted: str):
	module_name, _dot, attribute = dotted.rpartition(".")
	return getattr(importlib.import_module(module_name), attribute)


def _hook_list(name: str) -> list[str]:
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == name for target in node.targets):
			return list(ast.literal_eval(node.value))
	return []


class RavenTrialTestCase(unittest.TestCase):
	"""Opens the two trial sites and loads the product modules against the stand-ins."""

	def setUp(self) -> None:
		self.harness = Harness()
		modules_patch = patch.dict(sys.modules, self.harness.stand_ins())
		modules_patch.start()
		self.addCleanup(modules_patch.stop)
		for loaded in [name for name in sys.modules if name.startswith("platform_core.") and name not in (
			"platform_core.shell.api", "platform_core.identity.mcp_tokens")]:
			sys.modules.pop(loaded)
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		self.site_membership = importlib.import_module("platform_core.identity.site_membership")
		self.native_metadata = importlib.import_module("platform_core.shell.native_metadata")
		self.access_hooks = importlib.import_module("platform_core.access.hooks")
		for target, attribute, replacement in (
			(self.native_metadata, "verify_current_request", lambda **unused_kwargs: None),
			(self.access_hooks, "is_support_operator", lambda user: False),
			(self.access_hooks.rules, "is_governed", lambda doctype: False),
		):
			attribute_patch = patch.object(target, attribute, replacement)
			attribute_patch.start()
			self.addCleanup(attribute_patch.stop)

		self.site_a = TrialSite("cc-p439-a.example.test", "org-cc-p439-a")
		self.site_b = TrialSite("cc-p439-b.example.test", "org-cc-p439-b")
		self.membership = self.site_a.add_member(MEMBER)
		self.site_a.add_member(COLLEAGUE)
		self.site_b.add_member("baran@cc-p439-b.example.test")
		self.site_a.records[("Raven Channel", A_CHANNEL)] = {"name": A_CHANNEL}
		self.site_a.records[("Raven Message", OLD_MESSAGE)] = {"name": OLD_MESSAGE, "channel_id": A_CHANNEL}
		self.site_b.records[("Raven Channel", B_CHANNEL)] = {"name": B_CHANNEL}

	def run_auth_hook(self) -> None:
		"""Frappe runs every `auth_hooks` entry after it knows the user, for cookies and tokens alike."""
		hooks = _hook_list("auth_hooks")
		self.assertIn(RAVEN_GUARD, hooks)
		module_name, _dot, function = RAVEN_GUARD.rpartition(".")
		getattr(importlib.import_module(module_name), function)()

	def open_record(self, doctype: str, name: str, user: str) -> bool:
		"""What Frappe's record check asks the core: `has_permission` with the stored record."""
		site = self.harness.site
		if (doctype, name) not in site.records:
			raise _DoesNotExistError(f"{doctype} {name} not found")
		doc = _Dict(doctype=doctype, **site.records[(doctype, name)])
		return self.access_hooks.has_permission(doc, "read", user)

	def listed(self, doctype: str, user: str) -> list[str]:
		criterion = self.access_hooks.query_conditions(user, doctype)
		rows = [row for (kind, _name), row in self.harness.site.records.items() if kind == doctype]
		return [row["name"] for row in rows if criterion is None or criterion.matches(row)]

	def refusal(self, call) -> tuple[type, int, str]:
		with self.assertRaises(Exception) as caught:
			call()
		error = caught.exception
		return type(error).__name__, getattr(error, "http_status_code", None), str(error)


class SameSessionTest(RavenTrialTestCase):
	"""CC-P439-A: the member goes from the panel to Raven with the same session."""

	def test_member_opens_raven_with_the_panel_session(self) -> None:
		session_id = "cc-p439-panel-session"
		self.harness.serve(self.site_a, MEMBER, "/raven/channel/" + A_CHANNEL, sid=session_id)
		self.run_auth_hook()
		self.native_metadata.guard_native_metadata()

		for method, form in (
			("raven.api.raven_channel.get_all_channels", {}),
			("raven.api.chat_stream.get_messages", {"channel_id": A_CHANNEL}),
			("frappe.client.get_value", {"doctype": "Raven Channel", "fieldname": "channel_name"}),
		):
			with self.subTest(method=method):
				self.harness.serve(self.site_a, MEMBER, "/api/method/" + method, sid=session_id, form=form)
				self.run_auth_hook()
				# A Website User calls only allowed methods. Before CC-P439 this refused every Raven call.
				self.native_metadata.guard_native_metadata()
				self.assertEqual(self.harness.frappe.session.sid, session_id)

		self.assertTrue(self.open_record("Raven Channel", A_CHANNEL, MEMBER))
		self.assertEqual(self.listed("Raven Message", MEMBER), [OLD_MESSAGE])
		# Sign-in sends the browser back to Raven, so a new tab of Raven needs no other step.
		helpers = importlib.import_module("platform_core.identity.helpers")
		self.assertTrue(helpers.is_safe_redirect("/raven"))

	def test_raven_role_never_makes_the_member_a_desk_user(self) -> None:
		"""G-16: idpass gives the Raven profile to Website Users only when the role has no Desk access."""
		raven_access = importlib.import_module("platform_core.access.raven_access")
		self.harness.serve(self.site_a, "Administrator", "/api/method/bench.migrate")
		self.assertIn(RAVEN_SETTINGS_STEP, _hook_list("after_migrate"))
		self.assertIn(RAVEN_SETTINGS_STEP, _hook_list("after_app_install"))
		raven_access.apply_settings("raven")
		self.assertEqual(self.site_a.role_desk_access["Raven User"], 0)
		# Raven admins are staff. Their role keeps the Desk.
		self.assertEqual(self.site_a.role_desk_access["Raven Admin"], 1)
		# Raven's own model calls stay off: no field data goes to a model outside the gateway.
		self.assertEqual(set(self.site_a.raven_settings.values()), {0})
		# CC-P398: the conductor's Raven channel opens only while every Raven model setting is off.
		self.assertFalse(raven_access.model_calls_on())
		self.site_a.raven_settings["enable_local_llm"] = 1
		self.assertTrue(raven_access.model_calls_on())
		self.site_a.raven_settings["enable_local_llm"] = 0
		raven_access.apply_settings("helpdesk")

	def test_other_methods_and_types_stay_closed_to_the_member(self) -> None:
		for method, form in (
			("frappe.client.get_value", {"doctype": "User", "fieldname": "api_key"}),
			("frappe.client.delete", {"doctype": "Raven Channel", "name": A_CHANNEL}),
		):
			with self.subTest(method=method):
				self.harness.serve(self.site_a, MEMBER, "/api/method/" + method, sid="s1", form=form)
				with self.assertRaises(_PermissionError):
					self.native_metadata.guard_native_metadata()
		# `upload_file` runs the method that its form names, so a file upload must not open another method.
		upload = "/api/method/frappe.handler.upload_file"
		self.harness.serve(self.site_a, MEMBER, upload, sid="s1", form={"doctype": "Raven Channel"})
		self.native_metadata.guard_native_metadata()
		form = {"doctype": "Raven Channel", "method": "frappe.client.get_list"}
		self.harness.serve(self.site_a, MEMBER, upload, sid="s1", form=form)
		with self.assertRaises(_PermissionError):
			self.native_metadata.guard_native_metadata()
		self.site_a.roles[MEMBER] = []
		self.harness.serve(self.site_a, MEMBER, "/api/method/raven.api.raven_channel.get_all_channels", sid="s1")
		with self.assertRaises(_PermissionError):
			self.native_metadata.guard_native_metadata()


class MembershipEndTest(RavenTrialTestCase):
	"""CC-P439-B: after the membership ends, channels and old messages do not open."""

	def end_membership(self) -> None:
		self.harness.serve(self.site_a, "Administrator", "/api/method/identity_sync.close")
		self.membership["status"] = "ended"
		self.site_membership.close_membership(self.membership)
		self.assertEqual(self.site_a.cleared_sessions, [MEMBER])

	def test_token_of_an_ended_member_opens_no_channel_or_message(self) -> None:
		self.end_membership()
		requests = (
			("/api/method/raven.api.raven_channel.get_all_channels", {}),
			("/api/method/raven.api.chat_stream.get_messages", {"channel_id": A_CHANNEL}),
			(f"/api/resource/Raven Message/{OLD_MESSAGE}", {}),
			(f"/api/v2/document/Raven Channel/{A_CHANNEL}", {}),
			("/api/method/frappe.client.get_value", {"doctype": "Raven Message", "fieldname": "text"}),
			("/raven/channel/" + A_CHANNEL, {}),
		)
		for path, form in requests:
			with self.subTest(path=path):
				# Raven's native app signs in with an OAuth token: no session record, `sid` is the user.
				self.harness.serve(self.site_a, MEMBER, path, form=form)
				with self.assertRaises(_DoesNotExistError):
					self.run_auth_hook()
		self.assertFalse(self.open_record("Raven Message", OLD_MESSAGE, MEMBER))
		self.assertFalse(self.open_record("Raven Channel", A_CHANNEL, MEMBER))
		self.assertEqual(self.listed("Raven Channel", MEMBER), [])
		self.assertEqual(self.listed("Raven Message", MEMBER), [])

	def test_colleague_keeps_raven_and_other_entries_are_not_touched(self) -> None:
		self.end_membership()
		self.harness.serve(self.site_a, COLLEAGUE, "/api/method/raven.api.raven_channel.get_all_channels")
		self.run_auth_hook()
		self.assertEqual(self.listed("Raven Message", COLLEAGUE), [OLD_MESSAGE])
		self.harness.serve(self.site_a, MEMBER, "/api/method/platform_core.api.auth.logout")
		self.run_auth_hook()

	def test_a_request_outside_raven_reads_no_membership(self) -> None:
		raven_access = importlib.import_module("platform_core.access.raven_access")
		self.harness.serve(self.site_a, COLLEAGUE, "/api/method/platform_core.api.auth.logout")
		with patch.object(raven_access, "membership_closed", side_effect=AssertionError("membership was read")):
			raven_access.guard_request()
			self.assertFalse(raven_access.method_allowed(importlib.import_module))


class OtherCompanyChannelTest(RavenTrialTestCase):
	"""CC-P439-C: an A member asks for a B channel. The B channel looks like a missing one."""

	def test_b_channel_answers_like_a_missing_channel(self) -> None:
		answers = {}
		for channel in (B_CHANNEL, "cc-p439-b-no-such-channel"):
			answers[channel] = []
			for path in (
				f"/api/resource/Raven Channel/{channel}",
				f"/api/method/raven.api.chat_stream.get_messages?channel_id={channel}",
			):
				self.harness.serve(self.site_b, MEMBER, path.partition("?")[0], form={"channel_id": channel})
				answers[channel].append(self.refusal(self.run_auth_hook))
		self.assertEqual(answers[B_CHANNEL], answers["cc-p439-b-no-such-channel"])
		self.assertEqual({answer[1] for answer in answers[B_CHANNEL]}, {404})
		self.assertTrue(all(B_CHANNEL not in answer[2] for answer in answers[B_CHANNEL]))

		self.harness.serve(self.site_b, MEMBER, "/api/resource/Raven Channel")
		self.assertEqual(self.listed("Raven Channel", MEMBER), [])
		self.assertFalse(self.open_record("Raven Channel", B_CHANNEL, MEMBER))
		self.harness.serve(self.site_b, "baran@cc-p439-b.example.test", "/api/resource/Raven Channel")
		self.run_auth_hook()
		self.assertEqual(self.listed("Raven Channel", "baran@cc-p439-b.example.test"), [B_CHANNEL])


if __name__ == "__main__":
	unittest.main()
