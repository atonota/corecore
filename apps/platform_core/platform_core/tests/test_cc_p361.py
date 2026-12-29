# SPDX-License-Identifier: MIT
"""CC-P361: the support operator reads the access audit report of one tenant site.

Expected behaviour comes from task CC-P361 and the contract
`contracts/platform_core-access.openapi.yaml`:

- CC-P361-A: the tenant approved support access for the report. The operator asks for the report.
  The rows come back and the read is written to the audit records (“Access Log”).
- CC-P361-B: the tenant gave no approval. The operator asks for the report. The server answers 403
  and returns no row.

The report holds no personal data as plain text. User names become pseudonyms, IP addresses
are left out and e-mail addresses in the text are masked.

The tests call the whitelisted endpoint `platform_core.api.access.list_operator_audit_records`,
the place the panel calls through platform_core. Each test builds its own trial site
(`cc-p361-*.localhost`) with its own users, approvals and rows. When no bench is installed, only the
framework boundary is stood in. The audit service, the support approval service and its cache
store run as they are. All people are made up.
"""

import importlib
import importlib.util
import inspect
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]

OPERATOR = "cc-p361.destek@example.test"
APPROVER = "cc-p361.yonetici@example.test"
MEMBER = "cc-p361.uye@example.test"
ORGANIZATION = "org-cc-p361"


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class InvalidError(Exception):
	"""Stands in for `frappe.ValidationError`."""

	http_status_code = 417


class InvalidInputError(InvalidError):
	http_status_code = 400


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _package(name: str, folder: str) -> types.ModuleType:
	package = _module(name)
	package.__path__ = [str(PACKAGE / folder)]
	return package


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Only the framework boundary and the unrelated services, used when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	access_pkg = _package("platform_core.access", "access")
	identity_pkg = _package("platform_core.identity", "identity")
	modules = {
		"frappe": _module(
			"frappe",
			whitelist=decorator,
			_=lambda text, context=None: text,
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
		),
		"frappe.permissions": _module("frappe.permissions", is_system_user=lambda: False),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.utils": _module("frappe.utils"),
		"frappe.utils.synchronization": _module("frappe.utils.synchronization", filelock=None),
		"platform_core.access": access_pkg,
		"platform_core.api": _package("platform_core.api", "api"),
		"platform_core.identity": identity_pkg,
		"platform_core.privacy": _package("platform_core.privacy", "privacy"),
		"platform_core.access.permission_log": _module(
			"platform_core.access.permission_log", InvalidInput=InvalidInputError
		),
		"platform_core.identity.step_up": _module("platform_core.identity.step_up"),
		"platform_core.identity.site_membership": _module(
			"platform_core.identity.site_membership", active_membership=lambda user, organization: None
		),
		"platform_core.identity.exceptions": _module(
			"platform_core.identity.exceptions",
			KeycloakKeysUnavailable=type("KeycloakKeysUnavailable", (Exception,), {}),
			ServiceTokenRejected=type("ServiceTokenRejected", (Exception,), {}),
		),
		"platform_core.identity.mcp_tokens": _module(
			"platform_core.identity.mcp_tokens", mcp_oauth_config=None, verify_mcp_token=None
		),
		"platform_core.net": _module("platform_core.net", safe_fetch=None),
		"platform_core.net.safe_fetch": _module("platform_core.net.safe_fetch"),
	}
	for name in (
		"ai_action_log",
		"audit_delivery",
		"explain",
		"field_level",
		"files",
		"record_links",
		"service_keys",
		"tenant_admin",
	):
		full = f"platform_core.access.{name}"
		modules[full] = _module(full, ROLE="Tenant Admin")
		setattr(access_pkg, name, modules[full])
	for name in ("helpers", "jwks", "oidc_endpoints", "site_settings"):
		full = f"platform_core.identity.{name}"
		modules[full] = _module(full)
	# `identity.api` names these classes in its signatures, so the stand-in carries them.
	modules["platform_core.identity.parental_consent"] = _module(
		"platform_core.identity.parental_consent",
		DigitalConsentAgePolicy=type("DigitalConsentAgePolicy", (), {}),
		ParentalConsentService=type("ParentalConsentService", (), {}),
	)
	for full, module in modules.items():
		parent, _dot, name = full.rpartition(".")
		if parent in ("platform_core.access", "platform_core.identity"):
			setattr(modules[parent], name, module)
	return modules


REAL_MODULES = (
	"platform_core.api.access",
	"platform_core.access.audit_records",
	"platform_core.identity.api",
	"platform_core.identity.support_access",
	"platform_core.privacy.masking",
)


def _load():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.api.access")
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	with patch.dict(sys.modules, _stand_ins()):
		for name in REAL_MODULES:
			sys.modules.pop(name, None)
		module = importlib.import_module("platform_core.api.access")
		# The real services stay reachable after the stand-ins leave `sys.modules`.
		module.audit_records = sys.modules["platform_core.access.audit_records"]
		module.identity_api = sys.modules["platform_core.identity.api"]
	return module


access = _load()
identity_api = getattr(access, "identity_api", None) or importlib.import_module("platform_core.identity.api")
support_access = identity_api.support_access


class Row(dict):
	__getattr__ = dict.get


class FakeCache:
	"""The site cache. The support approvals live here."""

	def __init__(self):
		self.values: dict[str, object] = {}

	def get_value(self, key, use_local_cache=True):
		return self.values.get(key)

	def set_value(self, key, cached, expires_in_sec=None):
		self.values[key] = cached


class OperatorSite:
	"""One isolated trial site: its session, its approvals, its audit rows and the written logs."""

	OPERATORS: ClassVar[dict] = {
		"=": lambda left, right: left == right,
		">=": lambda left, right: left is not None and left >= right,
		"<=": lambda left, right: left is not None and left <= right,
	}

	def __init__(self, site: str, user: str = OPERATOR):
		self.site = site
		self.cache = FakeCache()
		self.inserted: list[dict] = []
		self.tables: dict[str, list[Row]] = {"Activity Log": [], "Access Log": [], "Version": []}
		self.roles = {OPERATOR: ["Agent"], APPROVER: ["Tenant Admin"], MEMBER: ["Employee"]}
		self.frappe = SimpleNamespace(
			conf={
				"keycloak_organization_id": ORGANIZATION,
				"support_session_user": OPERATOR,
			},
			local=SimpleNamespace(
				site=site, conf={}, response={}, response_headers={}, flags=SimpleNamespace(commit=False)
			),
			session=SimpleNamespace(user=user),
			form_dict={},
			cache=self.cache,
			PermissionError=getattr(access.frappe, "PermissionError", ForbiddenError),
			ValidationError=getattr(access.frappe, "ValidationError", InvalidError),
			get_roles=lambda who=None: list(self.roles.get(who or self.frappe.session.user, [])),
			throw=self._throw,
			get_all=self._get_all,
			get_doc=self._get_doc,
			db=SimpleNamespace(get_value=lambda doctype, name, field: name in self.roles),
		)

	def add(self, doctype: str, **values) -> None:
		self.tables[doctype].append(Row(values))

	def approve(self, scope, *, operator=OPERATOR, expires_in=3600.0, site=None):
		"""Store an approval as the tenant administrator would leave it."""
		now = time.time()
		approval = support_access.SupportApproval(
			approval_id=f"SUP-{len(self.cache.values):04d}",
			organization=ORGANIZATION,
			site=site or self.site,
			operator=operator,
			reason="KVKK erisim denetimi incelemesi",
			scope=tuple(support_access.RecordScope.coerce(entry) for entry in scope),
			requested_at=now - 120,
			expires_at=now + expires_in,
			status=support_access.ACTIVE,
			approved_by=APPROVER,
			approved_at=now - 60,
		)
		support_access.FrappeApprovalStore(self.cache).save(approval, now=now)
		return approval

	@staticmethod
	def _throw(message, exception=InvalidError, **_options):
		raise exception(message)

	def _get_doc(self, values, *args, **kwargs):
		if not isinstance(values, dict):
			raise AssertionError(f"unexpected read of {values}")
		document = SimpleNamespace(**values)
		document.insert = lambda **_options: self.inserted.append({**values, "via": "insert"})
		document.db_insert = lambda: self.inserted.append({**values, "via": "db_insert"})
		return document

	def _get_all(
		self, doctype, filters=None, fields=None, order_by=None, limit_start=0, limit_page_length=None, **_options
	):
		rows = [
			row
			for row in self.tables[doctype]
			if all(self.OPERATORS[operator](row.get(field), wanted) for field, operator, wanted in filters or [])
		]
		rows.sort(key=lambda row: (row["creation"], row["name"]), reverse=True)
		end = None if limit_page_length is None else limit_start + limit_page_length
		return [Row({field: row.get(field) for field in fields}) for row in rows[limit_start:end]]

	def call(self, endpoint: str, **query):
		"""Call a whitelisted endpoint as Frappe does. Only the named fields reach the function."""
		self.frappe.form_dict = {**query, "cmd": f"platform_core.api.access.{endpoint}"}
		function = getattr(access, endpoint)
		named = inspect.signature(function).parameters
		return function(**{field: given for field, given in query.items() if field in named})


class OperatorTest(unittest.TestCase):
	def make_site(self, name: str, user: str = OPERATOR) -> OperatorSite:
		site = OperatorSite(name, user)
		for target in (access, identity_api):
			patcher = patch.object(target, "frappe", site.frappe)
			patcher.start()
			self.addCleanup(patcher.stop)
		# Frappe keeps one encryption key for each site. The pseudonyms are made with it.
		patcher = patch.object(access, "_encryption_key", lambda: f"{name}-test-only-key")
		patcher.start()
		self.addCleanup(patcher.stop)
		return site

	@staticmethod
	def fill(site: OperatorSite) -> None:
		site.add(
			"Activity Log",
			name="ACT-0001",
			creation="2026-12-03 08:00:00",
			user=MEMBER,
			operation="Login",
			status="Success",
			subject=f"{MEMBER} giris yapti",
			reference_doctype="User",
			reference_name=MEMBER,
			ip_address="192.0.2.10",
		)
		site.add(
			"Access Log",
			name="ACC-0001",
			creation="2026-12-04 08:00:00",
			user=MEMBER,
			export_from="ToDo",
			reference_document="TODO-0001",
			file_type="PDF",
			method="PDF",
		)


class TestCCP361ApprovedTenantReport(OperatorTest):
	"""CC-P361-A: support access is approved. The report comes back and the read is logged."""

	def test_operator_reads_the_report_and_the_read_is_logged(self):
		site = self.make_site("cc-p361-a.localhost")
		self.fill(site)
		approval = site.approve([access.audit_records.OPERATOR_REPORT_SCOPE])

		page = site.call("list_operator_audit_records", record_type="Activity Log")

		self.assertEqual(page["record_type"], "Activity Log")
		self.assertEqual(page["approval_id"], approval.approval_id)
		self.assertEqual([row["name"] for row in page["records"]], ["ACT-0001"])
		row = page["records"][0]
		self.assertEqual((row["action"], row["status"]), ("Login", "Success"))
		# No personal data as plain text: the user is a pseudonym, the IP address is left out.
		self.assertNotIn(MEMBER, str(page))
		self.assertNotIn("192.0.2.10", str(page))
		self.assertTrue(row["user"].startswith("user-"))
		self.assertIsNone(row["ip_address"])

		# The read is written to the audit records of the tenant site, as the operator.
		self.assertEqual(len(site.inserted), 1)
		log = site.inserted[0]
		self.assertEqual(log["doctype"], "Access Log")
		self.assertEqual(log["user"], OPERATOR)
		self.assertEqual(log["export_from"], "Activity Log")
		self.assertEqual(log["report_name"], access.audit_records.OPERATOR_REPORT_NAME)
		self.assertIn(approval.approval_id, log["filters"])
		# An insert-only row: no permission flag is switched off for it.
		self.assertEqual(log["via"], "db_insert")
		self.assertTrue(site.frappe.local.flags.commit)

	def test_every_read_is_logged_and_pseudonyms_stay_stable(self):
		site = self.make_site("cc-p361-a2.localhost")
		self.fill(site)
		site.approve([access.audit_records.OPERATOR_REPORT_SCOPE])

		first = site.call("list_operator_audit_records", record_type="Activity Log")
		second = site.call(
			"list_operator_audit_records",
			record_type="Access Log",
			from_date="2026-12-01",
			to_date="2026-12-31",
			reference_doctype="ToDo",
		)

		self.assertEqual([row["name"] for row in second["records"]], ["ACC-0001"])
		self.assertEqual(first["records"][0]["user"], second["records"][0]["user"])
		self.assertEqual([log["export_from"] for log in site.inserted], ["Activity Log", "Access Log"])

	def test_wrong_query_gets_400_and_no_rows(self):
		site = self.make_site("cc-p361-a3.localhost")
		self.fill(site)
		site.approve([access.audit_records.OPERATOR_REPORT_SCOPE])
		for query in (
			{},
			{"record_type": "Error Log"},
			{"record_type": "Activity Log", "user": MEMBER},
			{"record_type": "Activity Log", "page_length": "101"},
		):
			with self.subTest(query=query), self.assertRaises(Exception) as raised:
				site.call("list_operator_audit_records", **query)
			self.assertEqual(getattr(raised.exception, "http_status_code", None), 400)
		self.assertEqual(site.inserted, [])


class TestCCP361TenantWithoutApprovalIsRefused(OperatorTest):
	"""CC-P361-B: the tenant gave no approval for the report. The request is refused."""

	def test_operator_without_approval_gets_403(self):
		site = self.make_site("cc-p361-b.localhost")
		self.fill(site)

		with self.assertRaises(Exception) as raised:
			site.call("list_operator_audit_records", record_type="Activity Log")

		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertEqual(site.inserted, [])

	def test_other_approvals_do_not_open_the_report(self):
		cases = {
			"record-scope-only": {"scope": [("ToDo", "TODO-0001")]},
			"other-site": {
				"scope": [access.audit_records.OPERATOR_REPORT_SCOPE],
				"site": "cc-p361-baska.localhost",
			},
			"other-operator": {
				"scope": [access.audit_records.OPERATOR_REPORT_SCOPE],
				"operator": "cc-p361.baska@example.test",
			},
		}
		for label, given in cases.items():
			with self.subTest(case=label):
				site = self.make_site(f"cc-p361-b-{label}.localhost")
				self.fill(site)
				site.approve(given.pop("scope"), **given)
				with self.assertRaises(Exception) as raised:
					site.call("list_operator_audit_records", record_type="Activity Log")
				self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
				self.assertEqual(site.inserted, [])

	def test_tenant_admin_is_not_the_operator(self):
		site = self.make_site("cc-p361-b2.localhost", user=APPROVER)
		self.fill(site)
		site.approve([access.audit_records.OPERATOR_REPORT_SCOPE])

		with self.assertRaises(Exception) as raised:
			site.call("list_operator_audit_records", record_type="Activity Log")

		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertEqual(site.inserted, [])


if __name__ == "__main__":
	unittest.main()
