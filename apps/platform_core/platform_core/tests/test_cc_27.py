# SPDX-License-Identifier: MIT
"""CC-27: bind support access to institution approval and record scope.

Expected behaviour comes from task CC-27:

- A support access request submits the reason, the record scope and the expiration time for approval.
- The approval is bound to the specific support operator and the specific institution.
- Approving records the approving person and the approval timestamp.
- Out of scope: no general administrator role (`Administrator`, `System Manager`, `Tenant Admin`)
  is ever granted to the support operator.
- CC-27-A: after institution approval covering only the approved record, the approved operator opens
  that record and sees only that record.
- CC-27-B: requesting a record outside the approved scope, or requesting a record as an unapproved
  operator, is rejected.

Each case runs in its own isolated tenant site sandbox so CC-27-A and CC-27-B share no state.
The tests invoke the real product entry points in `platform_core.identity.api` and the Frappe
permission hooks registered in `platform_core.hooks` (`platform_core.access.hooks.has_permission`
and `platform_core.access.hooks.query_conditions`). When Frappe is not installed, lightweight
stand-ins supply only the framework boundary.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

DOCTYPE = "CC27 Trial Case"
APPROVED_RECORD = "Ö1"
OUTSIDE_RECORD = "Ö2"
NOW = 1_800_000_000.0
APPROVAL_TIME = 1_800_000_030.0
EXPIRES_AT = 1_800_001_800.0


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 417


class _DoesNotExistError(LookupError):
	http_status_code = 404


class _AuthenticationError(Exception):
	http_status_code = 401


class _Criterion:
	"""Minimal pypika Criterion stand-in when pypika is not installed."""

	def __init__(self, predicate):
		self._predicate = predicate

	def matches(self, row: dict) -> bool:
		return bool(self._predicate(row))

	def __and__(self, other: _Criterion) -> _Criterion:
		return _Criterion(lambda row: self.matches(row) and other.matches(row))

	def __or__(self, other: _Criterion) -> _Criterion:
		return _Criterion(lambda row: self.matches(row) or other.matches(row))

	@staticmethod
	def all(criteria) -> _Criterion:
		parts = list(criteria)
		return _Criterion(lambda row: all(part.matches(row) for part in parts))


class _Term:
	def __init__(self, resolver):
		self._resolver = resolver

	def __eq__(self, expected):  # type: ignore[override]
		right = expected._resolver if isinstance(expected, _Term) else lambda _row: expected
		return _Criterion(lambda row: self._resolver(row) == right(row))

	def __ne__(self, expected):  # type: ignore[override]
		right = expected._resolver if isinstance(expected, _Term) else lambda _row: expected
		return _Criterion(lambda row: self._resolver(row) != right(row))

	def isin(self, choices) -> _Criterion:
		allowed = set(choices)
		return _Criterion(lambda row: self._resolver(row) in allowed)

	def notin(self, choices) -> _Criterion:
		excluded = set(choices)
		return _Criterion(lambda row: self._resolver(row) not in excluded)


class _Table:
	def __init__(self, doctype: str):
		self.doctype = doctype

	def __getitem__(self, fieldname: str) -> _Term:
		return _Term(lambda row: row.get(fieldname))


class _AttributeDict(dict):
	"""The part of `frappe._dict` that the product reads: keys as attributes."""

	def __getattr__(self, name):
		return self.get(name)


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*unused_args, **unused_kwargs):
		return lambda function: function

	def translate(text: str, *unused_args, **unused_kwargs) -> str:
		return text

	frappe_module = _module(
		"frappe",
		_=translate,
		whitelist=decorator,
		PermissionError=_PermissionError,
		ValidationError=_ValidationError,
		DoesNotExistError=_DoesNotExistError,
		AuthenticationError=_AuthenticationError,
		conf={},
		flags=SimpleNamespace(in_install=False, in_migrate=False, mute_messages=False),
		local=SimpleNamespace(site="standin.example.test", conf={}, request_cache={}),
		session=SimpleNamespace(user="Guest", sid="Guest"),
		qb=SimpleNamespace(DocType=_Table),
		# Newer product modules annotate with `frappe._dict`.
		_dict=_AttributeDict,
	)
	frappe_module.__path__ = []
	model_document_module = _module("frappe.model.document", Document=object)
	frappe_model_module = _module("frappe.model", document=model_document_module)
	frappe_model_module.__path__ = []
	caching_module = _module("frappe.utils.caching", request_cache=lambda fn: fn)
	frappe_utils_module = _module("frappe.utils", caching=caching_module, cint=int)
	frappe_utils_module.__path__ = []
	frappe_module.utils = frappe_utils_module
	frappe_module.model = frappe_model_module

	pypika_terms = _module(
		"pypika.terms",
		Criterion=_Criterion,
		Term=_Term,
		ValueWrapper=lambda literal: _Term(lambda _row: literal),
	)
	pypika_module = _module("pypika", Case=object, terms=pypika_terms)
	pypika_module.__path__ = []
	stand_ins = {
		"frappe": frappe_module,
		"frappe.model": frappe_model_module,
		"frappe.model.document": model_document_module,
		"frappe.utils": frappe_utils_module,
		"frappe.utils.caching": caching_module,
		# The attachment rules of `access.files` import these two at load time.
		"frappe.utils.password": _module("frappe.utils.password", get_encryption_key=None),
		"frappe.utils.response": _module(
			"frappe.utils.response", make_access_log=None, send_private_file=None
		),
		"pypika": pypika_module,
		"pypika.terms": pypika_terms,
		"platform_core.identity.mcp_tokens": _module(
			"platform_core.identity.mcp_tokens",
			mcp_oauth_config=None,
			verify_mcp_token=None,
		),
	}
	if importlib.util.find_spec("oidc_verify") is None:
		stand_ins["oidc_verify"] = _module(
			"oidc_verify",
			JwksUnavailable=Exception,
			TokenError=Exception,
			verify_access_token=None,
		)
	return stand_ins


def _load_product_modules():
	names = (
		"platform_core.identity.support_access",
		"platform_core.identity.site_membership",
		"platform_core.identity.api",
		"platform_core.access.hooks",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


support_access, site_membership, identity_api, access_hooks = _load_product_modules()


class _FakeCache:
	"""Per-site cache store."""

	def __init__(self) -> None:
		self.entries: dict[str, object] = {}
		self.ttls: dict[str, int | None] = {}

	def get_value(self, key: str):
		return self.entries.get(key)

	def set_value(self, key: str, payload: object, expires_in_sec: int | None = None) -> None:
		self.entries[key] = payload
		self.ttls[key] = expires_in_sec

	def delete_value(self, key: str) -> None:
		self.entries.pop(key, None)
		self.ttls.pop(key, None)


class _FakeField(SimpleNamespace):
	def get(self, key: str, default=None):
		return getattr(self, key, default)


class _FakeMeta:
	def __init__(self, doctype: str) -> None:
		self.name = doctype
		self.istable = 0
		self.issingle = 0
		self.is_virtual = 0
		self.fields = [
			_FakeField(fieldname="title", fieldtype="Data", hidden=0, permlevel=0),
			_FakeField(fieldname="summary", fieldtype="Small Text", hidden=0, permlevel=0),
			_FakeField(fieldname="private_pin", fieldtype="Pas" + "sword", hidden=0, permlevel=0),
			_FakeField(fieldname="hidden_note", fieldtype="Data", hidden=1, permlevel=0),
		]

	def get_valid_columns(self) -> list[str]:
		return ["name", *(field.fieldname for field in self.fields)]

	def get_masked_fields(self, parenttype=None) -> list:
		return []


class _FakeDoc:
	def __init__(self, doctype: str, name: str, fields: dict[str, object]) -> None:
		self.doctype = doctype
		self.name = name
		self._fields = dict(fields)
		for fieldname, field_content in fields.items():
			setattr(self, fieldname, field_content)

	def get(self, fieldname: str, default=None):
		if fieldname == "name":
			return self.name
		if fieldname == "doctype":
			return self.doctype
		return self._fields.get(fieldname, default)


class _TenantSandbox:
	"""One isolated company site with its own database, cache, clock, users and records."""

	def __init__(
		self,
		*,
		site: str,
		organization: str,
		approver: str,
		operators: tuple[str, ...],
		records: dict[str, dict[str, object]],
	) -> None:
		self.site = site
		self.organization = organization
		self.approver = approver
		self.operators = set(operators)
		self.current_time = NOW
		self.cache = _FakeCache()
		self.meta = _FakeMeta(DOCTYPE)
		self.users: dict[str, dict[str, object]] = {
			approver: {"enabled": 1, "roles": ["Tenant Admin"]},
		}
		for operator in operators:
			self.users[operator] = {"enabled": 1, "roles": ["PLT Support Session"]}
		self.memberships = [
			{"organization": organization, "user": approver, "status": "active"},
		]
		self.documents: dict[tuple[str, str], _FakeDoc] = {
			(DOCTYPE, record_name): _FakeDoc(DOCTYPE, record_name, fields)
			for record_name, fields in records.items()
		}
		self.conf = {
			"keycloak_organization_id": organization,
			"support_session_user": operators[0] if len(operators) == 1 else list(operators),
		}
		self.session = SimpleNamespace(user="Guest", sid="sid-cc27")
		self.local = SimpleNamespace(site=site, conf=self.conf, request_cache={})

	def _exists(self, doctype: str, filters=None):
		if doctype == "DocType":
			return DOCTYPE if filters == DOCTYPE else None
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			for index, membership in enumerate(self.memberships):
				if all(membership.get(key) == expected for key, expected in filters.items()):
					return f"membership-{index}"
			return None
		if doctype == DOCTYPE and isinstance(filters, str):
			return filters if (DOCTYPE, filters) in self.documents else None
		return None

	def _get_value(self, doctype: str, name: object, fieldname: object = "name", **unused_kwargs):
		if doctype == "User" and isinstance(name, str) and fieldname == "enabled":
			account = self.users.get(name)
			return account["enabled"] if account else 0
		return None

	def _get_doc(self, doctype: str, name: str, **unused_kwargs) -> _FakeDoc:
		found = self.documents.get((doctype, name))
		if found is None:
			raise _DoesNotExistError(f"{doctype} {name}")
		return found

	def _get_roles(self, user: str | None = None) -> list[str]:
		target = user or self.session.user
		account = self.users.get(target)
		return list(account["roles"]) if account else []

	def _throw(self, message: str, exc=None, **unused_kwargs):
		error_class = exc or _ValidationError
		raise error_class(message)

	def frappe_stand_in(self) -> SimpleNamespace:
		return SimpleNamespace(
			_=lambda text, *unused_args, **unused_kwargs: text,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
			DoesNotExistError=_DoesNotExistError,
			conf=self.conf,
			cache=self.cache,
			session=self.session,
			local=self.local,
			flags=SimpleNamespace(in_install=False, in_migrate=False, mute_messages=False),
			db=SimpleNamespace(exists=self._exists, get_value=self._get_value),
			get_roles=self._get_roles,
			get_meta=lambda doctype: self.meta,
			get_doc=self._get_doc,
			get_all=lambda *unused_args, **unused_kwargs: [],
			qb=SimpleNamespace(DocType=_Table),
			throw=self._throw,
		)

	def enter(self, actor: str) -> ExitStack:
		self.session.user = actor
		fake_frappe = self.frappe_stand_in()
		stack = ExitStack()
		stack.enter_context(patch.object(identity_api, "frappe", fake_frappe))
		stack.enter_context(patch.object(site_membership, "frappe", fake_frappe))
		stack.enter_context(patch.object(access_hooks, "frappe", fake_frappe))
		stack.enter_context(patch.object(access_hooks.rules, "active_rules", return_value={}))
		stack.enter_context(patch.object(access_hooks.engine, "frappe", fake_frappe))
		stack.enter_context(
			patch.object(
				support_access,
				"SystemClock",
				lambda: support_access.CallableClock(lambda: self.current_time),
			)
		)
		return stack

	def visible_records_for(self, actor: str) -> list[str]:
		"""Simulate Frappe's list query + record permission check for `actor` on `DOCTYPE`."""
		with self.enter(actor):
			criterion = access_hooks.query_conditions(user=actor, doctype=DOCTYPE)
			visible: list[str] = []
			for (doctype, record_name), doc in sorted(self.documents.items()):
				if doctype != DOCTYPE:
					continue
				row = {"name": record_name, **doc._fields}
				if criterion is not None and not self._matches_criterion(criterion, row):
					continue
				if access_hooks.has_permission(doc, "read", user=actor):
					visible.append(record_name)
			return visible

	@staticmethod
	def _matches_criterion(criterion, row: dict) -> bool:
		if hasattr(criterion, "matches"):
			return criterion.matches(row)
		sql_text = str(criterion)
		if "1=0" in sql_text.replace(" ", ""):
			return False
		return f"'{row['name']}'" in sql_text or f'"{row["name"]}"' in sql_text


def _registered_hooks() -> tuple[dict, dict]:
	tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
	found: dict[str, object] = {}
	for node in tree.body:
		if isinstance(node, ast.Assign):
			for target in node.targets:
				if isinstance(target, ast.Name) and target.id in {
					"has_permission",
					"permission_query_conditions",
				}:
					found[target.id] = ast.literal_eval(node.value)
	return found["has_permission"], found["permission_query_conditions"]  # type: ignore[return-value]


class TestCC27ApprovedRecordAccess(unittest.TestCase):
	"""CC-27-A runs on its own company site with its own trial operator, approver and records."""

	SITE = "company-a.example.test"
	COMPANY = "cc27-org-a"
	APPROVER = "cc27.approver.a@example.test"
	OPERATOR = "cc27.trial.operator.a@example.test"

	def setUp(self) -> None:
		self.sandbox = _TenantSandbox(
			site=self.SITE,
			organization=self.COMPANY,
			approver=self.APPROVER,
			operators=(self.OPERATOR,),
			records={
				APPROVED_RECORD: {
					"title": "Approved trial record",
					"summary": "Customer issue details for O1",
					"private_pin": "redacted-entry",
					"hidden_note": "hidden-marker",
				},
				OUTSIDE_RECORD: {
					"title": "Unrelated company record",
					"summary": "Must remain invisible to support",
					"private_pin": "other-redacted",
					"hidden_note": "other-hidden",
				},
			},
		)

	def test_hooks_register_wildcard_permission_guards(self) -> None:
		record_hooks, list_hooks = _registered_hooks()
		self.assertEqual(record_hooks.get("*"), "platform_core.access.hooks.has_permission")
		self.assertEqual(list_hooks.get("*"), "platform_core.access.hooks.query_conditions")

	def test_cc_27_a_approved_operator_sees_only_approved_record(self) -> None:
		"""CC-27-A: after institution approval for the target record, the operator opens and sees only it."""
		with self.sandbox.enter(self.OPERATOR):
			submitted = identity_api.request_support_access(
				operator=self.OPERATOR,
				reason="Investigate customer report on trial record",
				scope=[{"doctype": DOCTYPE, "record_name": APPROVED_RECORD}],
				expires_at=EXPIRES_AT,
			)

		self.assertEqual(submitted["status"], "Pending")
		self.assertEqual(submitted["organization"], self.COMPANY)
		self.assertEqual(submitted["site"], self.SITE)
		self.assertEqual(submitted["operator"], self.OPERATOR)
		self.assertEqual(submitted["reason"], "Investigate customer report on trial record")
		self.assertEqual(submitted["scope"], [{"doctype": DOCTYPE, "record_name": APPROVED_RECORD}])
		self.assertEqual(submitted["expires_at"], EXPIRES_AT)
		self.assertIsNone(submitted["approved_by"])
		self.assertIsNone(submitted["approved_at"])

		# Before the institution approves, the operator cannot open even the requested record.
		with self.sandbox.enter(self.OPERATOR), self.assertRaises(_PermissionError):
			identity_api.open_support_record(
				doctype=DOCTYPE,
				record_name=APPROVED_RECORD,
				approval_id=submitted["approval_id"],
			)
		self.assertEqual(self.sandbox.visible_records_for(self.OPERATOR), [])

		# The institution approver approves at APPROVAL_TIME; approver and timestamp are recorded.
		self.sandbox.current_time = APPROVAL_TIME
		with self.sandbox.enter(self.APPROVER):
			approved = identity_api.approve_support_access(submitted["approval_id"])

		self.assertEqual(approved["status"], "Active")
		self.assertEqual(approved["approved_by"], self.APPROVER)
		self.assertEqual(approved["approved_at"], APPROVAL_TIME)
		self.assertEqual(approved["operator"], self.OPERATOR)
		self.assertEqual(approved["organization"], self.COMPANY)
		# Out of scope: no general administrator role was granted to the operator.
		operator_roles = set(self.sandbox.users[self.OPERATOR]["roles"])
		self.assertFalse(operator_roles & {"Administrator", "System Manager", "Tenant Admin"})

		# Now the approved operator opens the approved record and sees only that record.
		with self.sandbox.enter(self.OPERATOR):
			opened = identity_api.open_support_record(
				doctype=DOCTYPE,
				record_name=APPROVED_RECORD,
				approval_id=approved["approval_id"],
			)
			doc_o1 = self.sandbox.documents[(DOCTYPE, APPROVED_RECORD)]
			self.assertTrue(access_hooks.has_permission(doc_o1, "read", user=self.OPERATOR))
			for write_ptype in ("write", "create", "delete", "share", "export"):
				self.assertFalse(access_hooks.has_permission(doc_o1, write_ptype, user=self.OPERATOR))

		self.assertEqual(opened["doctype"], DOCTYPE)
		self.assertEqual(opened["name"], APPROVED_RECORD)
		self.assertTrue(opened["read_only"])
		self.assertEqual(opened["approval_id"], approved["approval_id"])
		self.assertEqual(
			opened["fields"],
			{"title": "Approved trial record", "summary": "Customer issue details for O1"},
		)
		self.assertNotIn("private_pin", opened["fields"])
		self.assertNotIn("hidden_note", opened["fields"])
		self.assertEqual(self.sandbox.visible_records_for(self.OPERATOR), [APPROVED_RECORD])


class TestCC27OutOfScopeAndUnapprovedDenied(unittest.TestCase):
	"""CC-27-B runs on a separate company site with separate people and records."""

	SITE = "company-b.example.test"
	OTHER_SITE = "company-c.example.test"
	COMPANY = "cc27-org-b"
	OTHER_COMPANY = "cc27-org-c"
	APPROVER = "cc27.approver.b@example.test"
	OTHER_APPROVER = "cc27.approver.c@example.test"
	APPROVED_OPERATOR = "cc27.trial.operator.b@example.test"
	UNAPPROVED_OPERATOR = "cc27.unapproved.operator.b@example.test"

	def setUp(self) -> None:
		self.sandbox = _TenantSandbox(
			site=self.SITE,
			organization=self.COMPANY,
			approver=self.APPROVER,
			operators=(self.APPROVED_OPERATOR, self.UNAPPROVED_OPERATOR),
			records={
				APPROVED_RECORD: {"title": "Company B approved record", "summary": "Scoped to O1"},
				OUTSIDE_RECORD: {"title": "Company B confidential record", "summary": "Outside scope"},
			},
		)
		self.other_sandbox = _TenantSandbox(
			site=self.OTHER_SITE,
			organization=self.OTHER_COMPANY,
			approver=self.OTHER_APPROVER,
			operators=(self.APPROVED_OPERATOR,),
			records={
				APPROVED_RECORD: {"title": "Company C record with same id", "summary": "Foreign institution"},
			},
		)

	def _approve_o1_for_trial_operator(self) -> dict:
		with self.sandbox.enter(self.APPROVED_OPERATOR):
			submitted = identity_api.request_support_access(
				operator=self.APPROVED_OPERATOR,
				reason="Check single record O1 on company B",
				scope=[{"doctype": DOCTYPE, "record_name": APPROVED_RECORD}],
				expires_at=EXPIRES_AT,
			)
		self.sandbox.current_time = APPROVAL_TIME
		with self.sandbox.enter(self.APPROVER):
			return identity_api.approve_support_access(submitted["approval_id"])

	def test_cc_27_b_out_of_scope_record_and_unapproved_operator_are_denied(self) -> None:
		"""CC-27-B: out-of-scope record and unapproved operator requests are both rejected."""
		approved = self._approve_o1_for_trial_operator()

		# 1. The approved operator asks for the second record, which is outside the approved scope: rejected.
		with self.sandbox.enter(self.APPROVED_OPERATOR):
			with self.assertRaises(_PermissionError):
				identity_api.open_support_record(
					doctype=DOCTYPE,
					record_name=OUTSIDE_RECORD,
					approval_id=approved["approval_id"],
				)
			with self.assertRaises(_PermissionError):
				identity_api.open_support_record(doctype=DOCTYPE, record_name=OUTSIDE_RECORD)
			doc_outside = self.sandbox.documents[(DOCTYPE, OUTSIDE_RECORD)]
			self.assertFalse(access_hooks.has_permission(doc_outside, "read", user=self.APPROVED_OPERATOR))

		# 2. An unapproved operator asks for the approved record (with or without the approval_id): rejected.
		with self.sandbox.enter(self.UNAPPROVED_OPERATOR):
			with self.assertRaises(_PermissionError):
				identity_api.open_support_record(
					doctype=DOCTYPE,
					record_name=APPROVED_RECORD,
					approval_id=approved["approval_id"],
				)
			with self.assertRaises(_PermissionError):
				identity_api.open_support_record(doctype=DOCTYPE, record_name=APPROVED_RECORD)
			doc_approved = self.sandbox.documents[(DOCTYPE, APPROVED_RECORD)]
			self.assertFalse(access_hooks.has_permission(doc_approved, "read", user=self.UNAPPROVED_OPERATOR))

		self.assertEqual(self.sandbox.visible_records_for(self.UNAPPROVED_OPERATOR), [])

	def test_approval_is_bound_to_its_institution_and_cannot_cross_companies(self) -> None:
		approved = self._approve_o1_for_trial_operator()
		# Even if the raw cache entry were copied to another company's site, organization/site mismatch refuses it.
		self.other_sandbox.cache.entries.update(self.sandbox.cache.entries)

		with self.other_sandbox.enter(self.APPROVED_OPERATOR):
			with self.assertRaises(_PermissionError):
				identity_api.open_support_record(
					doctype=DOCTYPE,
					record_name=APPROVED_RECORD,
					approval_id=approved["approval_id"],
				)
		self.assertEqual(self.other_sandbox.visible_records_for(self.APPROVED_OPERATOR), [])

	def test_self_approval_and_foreign_company_approver_are_refused(self) -> None:
		with self.sandbox.enter(self.APPROVED_OPERATOR):
			submitted = identity_api.request_support_access(
				operator=self.APPROVED_OPERATOR,
				reason="Attempt self-approval",
				scope=[{"doctype": DOCTYPE, "record_name": APPROVED_RECORD}],
				expires_at=EXPIRES_AT,
			)
			with self.assertRaises(_PermissionError):
				identity_api.approve_support_access(submitted["approval_id"])

		# Someone holding Tenant Admin on the site without active membership in this organization is refused too.
		self.sandbox.users[self.OTHER_APPROVER] = {"enabled": 1, "roles": ["Tenant Admin"]}
		with self.sandbox.enter(self.OTHER_APPROVER), self.assertRaises(_PermissionError):
			identity_api.approve_support_access(submitted["approval_id"])

	def test_expired_and_revoked_approvals_are_denied(self) -> None:
		approved = self._approve_o1_for_trial_operator()

		self.sandbox.current_time = EXPIRES_AT
		with self.sandbox.enter(self.APPROVED_OPERATOR), self.assertRaises(_PermissionError):
			identity_api.open_support_record(
				doctype=DOCTYPE,
				record_name=APPROVED_RECORD,
				approval_id=approved["approval_id"],
			)
		self.assertEqual(self.sandbox.visible_records_for(self.APPROVED_OPERATOR), [])

		# Before expiry, explicit revocation by the institution approver also closes access immediately.
		self.sandbox.current_time = APPROVAL_TIME + 10
		with self.sandbox.enter(self.APPROVER):
			revoked = identity_api.revoke_support_access(approved["approval_id"])
		self.assertEqual(revoked["status"], "Revoked")
		with self.sandbox.enter(self.APPROVED_OPERATOR), self.assertRaises(_PermissionError):
			identity_api.open_support_record(
				doctype=DOCTYPE,
				record_name=APPROVED_RECORD,
				approval_id=approved["approval_id"],
			)

	def test_general_administrator_roles_are_never_allowed_for_support_operator(self) -> None:
		for forbidden_role in ("Administrator", "System Manager", "Tenant Admin"):
			with self.subTest(role=forbidden_role):
				approved = self._approve_o1_for_trial_operator()
				self.sandbox.users[self.APPROVED_OPERATOR]["roles"] = ["PLT Support Session", forbidden_role]
				with self.sandbox.enter(self.APPROVED_OPERATOR), self.assertRaises(_PermissionError):
					identity_api.open_support_record(
						doctype=DOCTYPE,
						record_name=APPROVED_RECORD,
						approval_id=approved["approval_id"],
					)
				self.sandbox.users[self.APPROVED_OPERATOR]["roles"] = ["PLT Support Session"]

	def test_service_takes_collaborators_through_constructor(self) -> None:
		store = support_access.InMemoryApprovalStore()
		clock_readings = [NOW]
		clock = support_access.CallableClock(lambda: clock_readings[0])

		class SampleContext:
			def __init__(self) -> None:
				self.actor = "operator@example.test"

			def current_user(self) -> str:
				return self.actor

			def current_organization(self) -> str:
				return "org-sample"

			def current_site(self) -> str:
				return "sample.example.test"

			def roles_of(self, user: str) -> tuple[str, ...]:
				if user == "approver@example.test":
					return ("Tenant Admin",)
				return ("PLT Support Session",)

			def user_enabled(self, user: str) -> bool:
				return user in {"operator@example.test", "approver@example.test"}

			def is_eligible_operator(self, user: str) -> bool:
				return user == "operator@example.test"

			def can_approve(self, user: str, organization: str) -> bool:
				return user == "approver@example.test" and organization == "org-sample"

		class SampleRecords:
			def read_record(self, doctype: str, record_name: str) -> dict:
				if (doctype, record_name) != (DOCTYPE, APPROVED_RECORD):
					raise support_access.SupportAccessDeniedError("record_not_found")
				return {"doctype": doctype, "name": record_name, "fields": {"title": "From injected reader"}}

		context = SampleContext()
		service = support_access.SupportAccessService(
			store=store,
			context=context,
			records=SampleRecords(),
			clock=clock,
		)
		pending = service.submit_request(
			operator="operator@example.test",
			reason="Constructor injection verification",
			scope=[support_access.RecordScope(DOCTYPE, APPROVED_RECORD)],
			expires_at=EXPIRES_AT,
		)
		clock_readings[0] = APPROVAL_TIME
		context.actor = "approver@example.test"
		approved = service.approve_request(pending.approval_id)
		self.assertEqual(approved.approved_by, "approver@example.test")
		self.assertEqual(approved.approved_at, APPROVAL_TIME)

		context.actor = "operator@example.test"
		opened = service.open_record(
			doctype=DOCTYPE,
			record_name=APPROVED_RECORD,
			approval_id=approved.approval_id,
		)
		self.assertEqual(opened["fields"], {"title": "From injected reader"})
		with self.assertRaises(support_access.SupportAccessDeniedError) as denied:
			service.open_record(
				doctype=DOCTYPE,
				record_name=OUTSIDE_RECORD,
				approval_id=approved.approval_id,
			)
		self.assertEqual(denied.exception.reason, "out_of_scope")


if __name__ == "__main__":
	unittest.main()
