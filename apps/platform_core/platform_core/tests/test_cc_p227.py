# SPDX-License-Identifier: MIT
"""CC-P227: export all audit history record types with a verifiable SHA-256 hash chain.

Expected behaviour from task CC-P227:

- CC-P227-A: three audit records across `platform_core.audit_history` types are exported in an
  isolated `cc-p227` trial site. Every exported record carries the SHA-256 digest of the previous
  exported record (`previous_digest`) and its own `digest`.
- CC-P227-B: an exported record is modified (or a record is inserted in between). The hand-started
  verification operation and HTTP endpoint report `valid: False` and pinpoint the broken position.
- CC-P227-C: delivery is interrupted mid-batch. Retrying resumes from the first unconfirmed record
  without skipping or losing chain continuity.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib
import importlib.util
import io
import json
import runpy
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core import audit_history
from platform_core.access import audit_delivery

PACKAGE = Path(__file__).resolve().parents[1]
RECEIVER_URL = "https://audit.cc-p227.example.test/events"
GENESIS = "0" * 64


class ForbiddenError(PermissionError):
	"""HTTP 403 permission error stand-in for isolated trial sites."""

	http_status_code = 403


class BadRequestError(ValueError):
	"""HTTP 400 validation error stand-in for isolated trial sites."""

	http_status_code = 400


class FetchFailureError(ConnectionError):
	"""Simulated outbound HTTPS transport interruption."""


def _expected_digest(event_payload: dict) -> str:
	"""Independent SHA-256 reference calculation from the contract specification."""
	without_digest = {
		field_name: field_value
		for field_name, field_value in event_payload.items()
		if field_name != "digest"
	}
	canonical = json.dumps(without_digest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RecordingTransport:
	"""Simulated HTTPS receiver that records confirmed deliveries and can fail on a chosen call."""

	FetchError = FetchFailureError

	def __init__(self) -> None:
		self.received: list[dict] = []
		self.attempts: list[dict] = []
		self._outcomes: list[object] = []

	def queue_outcomes(self, *outcomes: object) -> None:
		self._outcomes = list(outcomes)

	def request(self, method: str, url: str, *, json: dict, timeout: int, max_bytes: int):
		if method != "POST" or url != RECEIVER_URL or timeout <= 0 or max_bytes <= 0:
			raise AssertionError("Unexpected outbound delivery request parameters.")
		snapshot = copy.deepcopy(json)
		self.attempts.append(snapshot)
		if self._outcomes:
			outcome = self._outcomes.pop(0)
			if isinstance(outcome, type) and issubclass(outcome, BaseException):
				raise outcome("receiver unreachable")
			if isinstance(outcome, BaseException):
				raise outcome
			status_code = int(outcome)
		else:
			status_code = 204
		if 200 <= status_code < 300:
			self.received.append(snapshot)
		return SimpleNamespace(status_code=status_code)


class TrialSite:
	"""Isolated `cc-p227` trial site with its own private folder, tables, roles and session."""

	def __init__(
		self,
		site_name: str,
		*,
		directory: Path,
		user: str = "yonetici@cc-p227.example.test",
		roles: tuple[str, ...] = ("System Manager",),
		extra_audit_doctypes: tuple[str, ...] = (),
	) -> None:
		self.site_name = site_name
		self.directory = directory
		self.private_dir = directory / "private"
		self.private_dir.mkdir(parents=True, exist_ok=True)
		self.roles = set(roles)
		self.readable_doctypes: set[str] | None = None
		self.extra_audit_doctypes = extra_audit_doctypes
		self.tables: dict[str, list[dict]] = {
			doctype: [] for doctype in (*audit_history.CORE_AUDIT_DOCTYPES, *extra_audit_doctypes)
		}
		self.transport = RecordingTransport()
		self.form_dict: dict[str, object] = {}
		self.conf = {
			"audit_delivery_url": RECEIVER_URL,
			"keycloak_organization_id": f"org-{site_name.split('.')[0]}",
		}
		self.local = SimpleNamespace(
			site=site_name,
			session={"user": user, "data": {"platform_site": site_name, "platform_member": user}},
			conf=self.conf,
		)
		self.session = SimpleNamespace(user=user)
		self.PermissionError = ForbiddenError
		self.ValidationError = BadRequestError
		self.db = SimpleNamespace(exists=self._db_exists)
		self.__dict__["_"] = self._translate_message

	@staticmethod
	def _translate_message(message: str, context: str | None = None) -> str:
		return message

	@staticmethod
	def whitelist(**_kwargs):
		return lambda function: function

	@staticmethod
	def rate_limit(**_kwargs):
		return lambda function: function

	@staticmethod
	def parse_json(raw_text: str):
		return json.loads(raw_text)

	def get_site_path(self, *parts: str) -> str:
		target = self.directory.joinpath(*parts)
		target.parent.mkdir(parents=True, exist_ok=True)
		return str(target)

	def get_roles(self, _user: str | None = None) -> list[str]:
		return sorted(self.roles)

	def only_for(self, allowed_roles) -> None:
		allowed = {allowed_roles} if isinstance(allowed_roles, str) else set(allowed_roles)
		if "Administrator" not in self.roles and self.roles.isdisjoint(allowed):
			self.throw("Not permitted.", self.PermissionError)

	def has_permission(self, doctype: str, ptype: str = "read", **_kwargs) -> bool:
		if ptype != "read":
			return False
		if "System Manager" not in self.roles and "Administrator" not in self.roles:
			return False
		if self.readable_doctypes is not None:
			return doctype in self.readable_doctypes
		return True

	def throw(self, message: str, exc: type[BaseException] = BadRequestError) -> None:
		raise exc(message)

	def get_installed_apps(self) -> list[str]:
		if self.extra_audit_doctypes:
			return ["frappe", "platform_core", "sample_extension"]
		return ["frappe", "platform_core"]

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		if hook_name == audit_history.AUDIT_DOCTYPES_HOOK and app_name == "sample_extension":
			return list(self.extra_audit_doctypes)
		return []

	def _db_exists(self, doctype: str, name: str) -> bool:
		if doctype == "DocType":
			return name in self.tables
		return any(row.get("name") == name for row in self.tables.get(doctype, ()))

	def get_doc(self, *args, **kwargs):
		payload = dict(args[0]) if args and isinstance(args[0], dict) else dict(kwargs)
		doctype = payload["doctype"]

		def db_insert() -> None:
			stored = copy.deepcopy(payload)
			stored.setdefault("creation", str(stored.get("communication_date", "2026-12-26 09:00:00.000000")))
			self.tables.setdefault(doctype, []).append(stored)

		return SimpleNamespace(**payload, db_insert=db_insert)

	def add_record(self, doctype: str, **fields) -> dict:
		row = copy.deepcopy(fields)
		self.tables.setdefault(doctype, []).append(row)
		return row

	def get_list(
		self, doctype: str, *, fields: list[str], filters: dict, order_by: str, limit: int
	) -> list[dict]:
		if order_by != "creation asc, name asc":
			raise AssertionError(f"Unexpected order_by: {order_by}")
		rows = sorted(
			self.tables.get(doctype, ()),
			key=lambda record: (str(record["creation"]), str(record["name"])),
		)
		for field_name, condition in (filters or {}).items():
			operator, boundary = condition
			if operator == "=":
				rows = [record for record in rows if str(record[field_name]) == str(boundary)]
			elif operator == ">":
				rows = [record for record in rows if str(record[field_name]) > str(boundary)]
			else:
				raise AssertionError(f"Unsupported filter operator: {operator}")
		selected: list[dict] = []
		for record in rows[:limit]:
			selected.append({field_name: record.get(field_name) for field_name in fields})
		return selected

	def load_access_endpoints(self) -> dict[str, object]:
		permission_log_mod = types.ModuleType("platform_core.access.permission_log")
		permission_log_mod.InvalidInput = BadRequestError
		access_pkg = SimpleNamespace(
			ai_action_log=SimpleNamespace(),
			audit_delivery=audit_delivery,
			explain=SimpleNamespace(),
			field_level=SimpleNamespace(),
			files=SimpleNamespace(),
			permission_log=permission_log_mod,
			record_links=SimpleNamespace(),
			tenant_admin=SimpleNamespace(ROLE="Tenant Admin"),
		)
		modules = {
			"frappe": self,
			"frappe.permissions": SimpleNamespace(is_system_user=lambda: "System Manager" in self.roles),
			"frappe.rate_limiter": SimpleNamespace(rate_limit=self.rate_limit),
			"frappe.utils.synchronization": SimpleNamespace(filelock=lambda _key: nullcontext()),
			"platform_core.access": access_pkg,
			"platform_core.identity": SimpleNamespace(step_up=SimpleNamespace()),
			"platform_core.net": SimpleNamespace(safe_fetch=self.transport),
		}
		with patch.dict(sys.modules, modules):
			return runpy.run_path(str(PACKAGE / "api" / "access.py"))


def _load_commands_module(site: TrialSite):
	"""Load `platform_core/commands.py` against the isolated trial site."""

	class ClickFailureError(RuntimeError):
		exit_code = 1

	def command_decorator(command_name: str):
		def wrap(function):
			function.name = command_name
			function.callback = function
			return function

		return wrap

	click_stand_in = types.ModuleType("click")
	click_stand_in.command = command_decorator
	click_stand_in.option = lambda *_args, **_kwargs: (lambda function: function)
	click_stand_in.echo = print
	click_stand_in.ClickException = ClickFailureError

	frappe_commands = types.ModuleType("frappe.commands")
	frappe_commands.pass_context = lambda function: function
	frappe_commands.get_site = lambda context: context.sites[0]

	frappe_sync = types.ModuleType("frappe.utils.synchronization")
	frappe_sync.filelock = lambda _key: nullcontext()

	site.init = lambda site: None
	site.connect = lambda: None
	site.destroy = lambda: None

	spec = importlib.util.spec_from_file_location("platform_core_commands_cc_p227", PACKAGE / "commands.py")
	module = importlib.util.module_from_spec(spec)
	with patch.dict(
		sys.modules,
		{
			"click": click_stand_in,
			"frappe": site,
			"frappe.commands": frappe_commands,
			"frappe.utils.synchronization": frappe_sync,
			"platform_core.net": SimpleNamespace(safe_fetch=site.transport),
		},
	):
		spec.loader.exec_module(module)
	return module, ClickFailureError


class TestCCP227ChainedAuditExport(unittest.TestCase):
	"""CC-P227-A, CC-P227-B and CC-P227-C on isolated `cc-p227` trial sites."""

	def make_trial_site(
		self,
		site_name: str,
		*,
		user: str = "yonetici@cc-p227.example.test",
		roles: tuple[str, ...] = ("System Manager",),
		extra_audit_doctypes: tuple[str, ...] = (),
	) -> TrialSite:
		directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
		return TrialSite(
			site_name,
			directory=directory,
			user=user,
			roles=roles,
			extra_audit_doctypes=extra_audit_doctypes,
		)

	def test_cc_p227_a_three_audit_records_carry_previous_digest_in_chain(self):
		site = self.make_trial_site("cc-p227-a.example.test")
		history = audit_history.AuditHistory(
			runtime=site,
			clock=lambda: "2026-12-26 10:00:01.000000",
			id_factory=lambda: "ACT-CC-P227-001",
		)
		history.append(
			audit_history.AuditEvent(
				subject="Record link created",
				reference_doctype="PLT Record Link",
				reference_name=" gizli-bag@cc-p227.example.test ",
				status="Success",
				content="private note that must not leave the site",
			)
		)
		site.add_record(
			"Permission Log",
			name="PERM-CC-P227-002",
			creation="2026-12-26 10:00:02.000000",
			for_doctype="Role",
			status="Updated",
			changed_by="gizli.kisi@cc-p227.example.test",
			for_document="gizli.hedef@cc-p227.example.test",
			changes={"email": "gizli.kisi@cc-p227.example.test"},
		)
		site.add_record(
			"PLT Role Change",
			name="ROLE-CC-P227-003",
			creation="2026-12-26 10:00:03.000000",
			organization="org-cc-p227-a",
			site="cc-p227-a.example.test",
			member="uye.gizli@cc-p227.example.test",
			changed_by="yonetici@cc-p227.example.test",
			added_roles="Tenant Admin",
			removed_roles="",
		)

		endpoints = site.load_access_endpoints()
		delivery_outcome = endpoints["deliver_audit_events"]()

		self.assertEqual(delivery_outcome, {"delivered": 3, "failed": False})
		self.assertEqual(len(site.transport.received), 3)
		first, second, third = site.transport.received

		self.assertEqual([first["doctype"], second["doctype"], third["doctype"]], [
			"Activity Log",
			"Permission Log",
			"PLT Role Change",
		])
		self.assertEqual([first["sequence"], second["sequence"], third["sequence"]], [1, 2, 3])
		self.assertEqual(first["previous_digest"], GENESIS)
		self.assertEqual(first["digest"], _expected_digest(first))
		self.assertEqual(second["previous_digest"], first["digest"])
		self.assertEqual(second["digest"], _expected_digest(second))
		self.assertEqual(third["previous_digest"], second["digest"])
		self.assertEqual(third["digest"], _expected_digest(third))

		serialized = json.dumps(site.transport.received, ensure_ascii=False)
		for forbidden_value in (
			"gizli.kisi@cc-p227.example.test",
			"gizli.hedef@cc-p227.example.test",
			"uye.gizli@cc-p227.example.test",
			"yonetici@cc-p227.example.test",
			"private note that must not leave the site",
		):
			self.assertNotIn(forbidden_value, serialized)

		site_verification = endpoints["verify_audit_chain"]()
		self.assertEqual(
			site_verification,
			{"valid": True, "checked": 3, "head_digest": third["digest"], "broken_at": None},
		)
		payload_verification = endpoints["verify_audit_chain"](events=site.transport.received)
		self.assertEqual(payload_verification, site_verification)

	def test_cc_p227_a_exports_every_audit_history_doctype_including_hook_types(self):
		site = self.make_trial_site(
			"cc-p227-types.example.test",
			extra_audit_doctypes=("EXT Sample Audit Log",),
		)
		sample_rows = [
			(
				"Activity Log",
				dict(
					name="AL-1",
					creation="2026-12-26 10:01:01.000000",
					reference_doctype="PLT Record Link",
					status="Success",
					subject="Link opened",
				),
			),
			(
				"Access Log",
				dict(
					name="AC-1",
					creation="2026-12-26 10:01:02.000000",
					export_from="Report",
					file_type="CSV",
					report_name="Role Summary",
					method="Export",
				),
			),
			(
				"Permission Log",
				dict(
					name="PL-1",
					creation="2026-12-26 10:01:03.000000",
					for_doctype="Role",
					status="Updated",
				),
			),
			(
				"Version",
				dict(
					name="VR-1",
					creation="2026-12-26 10:01:04.000000",
					ref_doctype="Custom DocPerm",
				),
			),
			(
				"PLT Role Change",
				dict(
					name="RC-1",
					creation="2026-12-26 10:01:05.000000",
					organization="org-cc-p227-types",
					site="cc-p227-types.example.test",
					added_roles="Tenant Admin",
					removed_roles="",
				),
			),
			(
				"PLT AI Action Log",
				dict(
					name="AI-1",
					creation="2026-12-26 10:01:06.000000",
					stage="preview",
					tool="read_schema",
					tool_class="read",
					target_doctype="Role",
					decision="allowed",
					result="succeeded",
				),
			),
			(
				"PLT Terms Acceptance",
				dict(
					name="TA-1",
					creation="2026-12-26 10:01:07.000000",
					terms_id="terms-of-use",
					terms_version="2026.1",
					shown_locale="tr",
					accepted_at="2026-12-26T07:01:07Z",
				),
			),
			("EXT Sample Audit Log", dict(name="EX-1", creation="2026-12-26 10:01:08.000000")),
		]
		for doctype, record in reversed(sample_rows):
			site.add_record(doctype, **record)

		endpoints = site.load_access_endpoints()
		outcome = endpoints["deliver_audit_events"]()
		self.assertEqual(outcome, {"delivered": 8, "failed": False})
		self.assertEqual(
			[exported["doctype"] for exported in site.transport.received],
			[doctype for doctype, _record in sample_rows],
		)
		previous = GENESIS
		for expected_seq, exported in enumerate(site.transport.received, start=1):
			self.assertEqual(exported["sequence"], expected_seq)
			self.assertEqual(exported["previous_digest"], previous)
			self.assertEqual(exported["digest"], _expected_digest(exported))
			previous = exported["digest"]

	def test_cc_p227_b_verification_pinpoints_tampered_or_inserted_record(self):
		site = self.make_trial_site("cc-p227-b.example.test")
		site.add_record(
			"Activity Log",
			name="ACT-B-001",
			creation="2026-12-26 11:00:01.000000",
			reference_doctype="PLT Record Link",
			status="Success",
			subject="Record link created",
		)
		site.add_record(
			"Permission Log",
			name="PERM-B-002",
			creation="2026-12-26 11:00:02.000000",
			for_doctype="Role",
			status="Updated",
		)
		site.add_record(
			"Version",
			name="VER-B-003",
			creation="2026-12-26 11:00:03.000000",
			ref_doctype="Custom DocPerm",
		)
		endpoints = site.load_access_endpoints()
		self.assertEqual(endpoints["deliver_audit_events"](), {"delivered": 3, "failed": False})

		# 1. Modify the second exported event's field directly.
		tampered_events = copy.deepcopy(site.transport.received)
		tampered_events[1]["status"] = "Removed"
		tampered_report = endpoints["verify_audit_chain"](events=tampered_events)
		self.assertFalse(tampered_report["valid"])
		self.assertEqual(tampered_report["checked"], 1)
		self.assertEqual(tampered_report["broken_at"]["index"], 1)
		self.assertEqual(tampered_report["broken_at"]["sequence"], 2)
		self.assertEqual(tampered_report["broken_at"]["doctype"], "Permission Log")
		self.assertEqual(tampered_report["broken_at"]["name"], "PERM-B-002")

		# 2. Insert a forged event between record 1 and record 2 (araya kayit girerse zincir kirilir).
		inserted_event = {
			"doctype": "Permission Log",
			"name": "PERM-FORGED-001A",
			"creation": "2026-12-26 11:00:01.500000",
			"for_doctype": "User",
			"status": "Updated",
			"sequence": 2,
			"previous_digest": site.transport.received[0]["digest"],
		}
		inserted_event["digest"] = _expected_digest(inserted_event)
		standalone_verifier = audit_delivery.AuditChainVerifier()
		inserted_stream = [site.transport.received[0], inserted_event, site.transport.received[1]]
		inserted_report = standalone_verifier.verify(inserted_stream)
		self.assertFalse(inserted_report["valid"])
		self.assertIsNotNone(inserted_report["broken_at"])
		self.assertEqual(inserted_report["broken_at"]["index"], 2)

		# 3. Mutate the already-exported second record directly in the site's database table.
		site.tables["Permission Log"][0]["status"] = "Tampered"
		db_tamper_report = endpoints["verify_audit_chain"]()
		self.assertFalse(db_tamper_report["valid"])
		self.assertEqual(db_tamper_report["broken_at"]["index"], 1)
		self.assertEqual(db_tamper_report["broken_at"]["sequence"], 2)
		self.assertEqual(db_tamper_report["broken_at"]["doctype"], "Permission Log")
		self.assertEqual(db_tamper_report["broken_at"]["name"], "PERM-B-002")

	def test_cc_p227_b_hand_started_commands_deliver_and_report_broken_chain(self):
		site = self.make_trial_site("cc-p227-cmd.example.test")
		site.add_record(
			"Activity Log",
			name="ACT-CMD-1",
			creation="2026-12-26 11:10:01.000000",
			reference_doctype="PLT Record Link",
			status="Success",
			subject="Created",
		)
		site.add_record(
			"Permission Log",
			name="PERM-CMD-2",
			creation="2026-12-26 11:10:02.000000",
			for_doctype="Role",
			status="Updated",
		)
		commands_mod, click_error = _load_commands_module(site)
		by_name = {command.name: command for command in commands_mod.commands}
		self.assertIn("deliver-audit-events", by_name)
		self.assertIn("verify-audit-chain", by_name)

		ctx = SimpleNamespace(sites=[site.site_name])
		net_stand_in = types.ModuleType("platform_core.net")
		net_stand_in.safe_fetch = site.transport
		with (
			patch.dict(sys.modules, {"platform_core.net": net_stand_in}),
			contextlib.redirect_stdout(io.StringIO()) as deliver_out,
		):
			by_name["deliver-audit-events"].callback(ctx)
		self.assertEqual(json.loads(deliver_out.getvalue()), {"delivered": 2, "failed": False})

		with contextlib.redirect_stdout(io.StringIO()) as verify_out:
			by_name["verify-audit-chain"].callback(ctx, events_path=None)
		verified = json.loads(verify_out.getvalue())
		self.assertTrue(verified["valid"])
		self.assertEqual(verified["checked"], 2)

		tampered_file = site.directory / "tampered.json"
		tampered_batch = copy.deepcopy(site.transport.received)
		tampered_batch[1]["for_doctype"] = "User"
		tampered_file.write_text(json.dumps(tampered_batch), encoding="utf-8")

		with (
			contextlib.redirect_stdout(io.StringIO()) as broken_out,
			self.assertRaises(click_error),
		):
			by_name["verify-audit-chain"].callback(ctx, events_path=str(tampered_file))
		broken_report = json.loads(broken_out.getvalue())
		self.assertFalse(broken_report["valid"])
		self.assertEqual(broken_report["broken_at"]["sequence"], 2)
		self.assertEqual(broken_report["broken_at"]["name"], "PERM-CMD-2")

	def test_cc_p227_c_interrupted_delivery_resumes_without_skipping_records(self):
		site = self.make_trial_site("cc-p227-c.example.test")
		# Record 2 and Record 3 intentionally share the same creation timestamp across two DocTypes.
		site.add_record(
			"Activity Log",
			name="ACT-C-001",
			creation="2026-12-26 12:00:01.000000",
			reference_doctype="PLT Record Link",
			status="Success",
			subject="First event",
		)
		site.add_record(
			"Activity Log",
			name="ACT-C-002",
			creation="2026-12-26 12:00:02.000000",
			reference_doctype="PLT Record Link",
			status="Success",
			subject="Second event at shared timestamp",
		)
		site.add_record(
			"Version",
			name="VER-C-003",
			creation="2026-12-26 12:00:02.000000",
			ref_doctype="Custom DocPerm",
		)
		site.add_record(
			"Permission Log",
			name="PERM-C-004",
			creation="2026-12-26 12:00:03.000000",
			for_doctype="Role",
			status="Updated",
		)

		# First run delivers 2 records, then suffers a transport interruption on the 3rd record.
		site.transport.queue_outcomes(204, 204, FetchFailureError)
		endpoints = site.load_access_endpoints()
		first_attempt = endpoints["deliver_audit_events"]()
		self.assertEqual(first_attempt, {"delivered": 2, "failed": True})
		self.assertEqual([row["name"] for row in site.transport.received], ["ACT-C-001", "ACT-C-002"])

		# Second run suffers an HTTP 503 on the 3rd record before succeeding on retry.
		site.transport.queue_outcomes(503)
		second_attempt = endpoints["deliver_audit_events"]()
		self.assertEqual(second_attempt, {"delivered": 0, "failed": True})

		# Third run resumes cleanly from VER-C-003 and delivers VER-C-003 and PERM-C-004.
		third_attempt = endpoints["deliver_audit_events"]()
		self.assertEqual(third_attempt, {"delivered": 2, "failed": False})
		self.assertEqual(
			[row["name"] for row in site.transport.received],
			["ACT-C-001", "ACT-C-002", "VER-C-003", "PERM-C-004"],
		)
		self.assertEqual([row["sequence"] for row in site.transport.received], [1, 2, 3, 4])

		# Fourth run has nothing left to deliver.
		self.assertEqual(endpoints["deliver_audit_events"](), {"delivered": 0, "failed": False})

		# The full chain across the interrupted and resumed runs is continuous and valid.
		verification = endpoints["verify_audit_chain"]()
		self.assertEqual(
			verification,
			{
				"valid": True,
				"checked": 4,
				"head_digest": site.transport.received[-1]["digest"],
				"broken_at": None,
			},
		)

	def test_cc_p227_refuses_unauthorized_callers_and_invalid_inputs(self):
		for caller_roles in ((), ("Employee",), ("Tenant Admin",)):
			site = self.make_trial_site("cc-p227-auth.example.test", roles=caller_roles)
			site.add_record(
				"Permission Log",
				name="PERM-AUTH-1",
				creation="2026-12-26 12:30:00.000000",
				for_doctype="Role",
				status="Updated",
			)
			endpoints = site.load_access_endpoints()
			with self.assertRaises(ForbiddenError):
				endpoints["deliver_audit_events"]()
			with self.assertRaises(ForbiddenError):
				endpoints["verify_audit_chain"]()
			self.assertEqual(site.transport.attempts, [])

		# Even a System Manager is refused if read permission on any audit DocType is missing.
		restricted_site = self.make_trial_site("cc-p227-perm.example.test")
		restricted_site.readable_doctypes = {"Permission Log"}
		restricted_endpoints = restricted_site.load_access_endpoints()
		with self.assertRaises(ForbiddenError):
			restricted_endpoints["deliver_audit_events"]()
		with self.assertRaises(ForbiddenError):
			restricted_endpoints["verify_audit_chain"]()

		# Unknown request fields and non-list `events` are refused with HTTP 400.
		valid_site = self.make_trial_site("cc-p227-input.example.test")
		valid_endpoints = valid_site.load_access_endpoints()
		valid_site.form_dict = {"unexpected": "1"}
		with self.assertRaises(BadRequestError):
			valid_endpoints["verify_audit_chain"]()
		valid_site.form_dict = {}
		with self.assertRaises(BadRequestError):
			valid_endpoints["verify_audit_chain"](events="not-a-json-list")


if __name__ == "__main__":
	unittest.main()
