# SPDX-License-Identifier: MIT
"""CC-P710 (Utopia HYB-MKT02): verify campaign conditional transition with one conversion event."""

from __future__ import annotations

import ast
import importlib.abc
import importlib.machinery
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager, suppress
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core.sdk import campaign_transition
from platform_core.sdk.campaign_transition import (
	CampaignJourneyPort,
	CampaignTransitionPermissionError,
	ConversionSignal,
	JourneySnapshot,
	TenantScopeError,
	TransitionRule,
	apply_conversion_transition,
	suggest_next_campaign,
)
from platform_core.sdk.campaign_transition_frappe import (
	PERMITTED_ROLE,
	UNPERMITTED_ROLE,
	IncompatibleTrialProfileError,
	ProductionTrialRefusedError,
	ensure_mkt02_trial_profile,
	handle_conversion_event,
	suggest_transition_campaign,
	verify_mkt02_trial_profile,
)

TENANT_A, TENANT_B = "mkt02-a.localhost", "mkt02-b.localhost"
RULE = TransitionRule(source_campaign="CAMP-NURTURE", next_campaign="CAMP-WELCOME", recipient_type="Lead")


class _AttrDict(dict):
	__getattr__ = dict.get
	__setattr__ = dict.__setitem__


class _CallbackQueue:
	def __init__(self) -> None:
		self._callbacks: list = []

	def add(self, callback) -> None:
		self._callbacks.append(callback)

	def run(self) -> None:
		while self._callbacks:
			self._callbacks.pop(0)()

	def reset(self) -> None:
		self._callbacks.clear()

	def __len__(self) -> int:
		return len(self._callbacks)


class _StubModule(types.ModuleType):
	def __init__(self, module_name: str, **attrs) -> None:
		super().__init__(module_name)
		self.__path__ = []
		self.__dict__.update(attrs)

	def __getattr__(self, attr_name: str):
		if attr_name.startswith("__"):
			raise AttributeError(attr_name)
		child = _StubModule(f"{self.__name__}.{attr_name}")
		sys.modules.setdefault(child.__name__, child)
		setattr(self, attr_name, child)
		return child

	def __call__(self, *args, **_kwargs):
		return (lambda fn: fn) if not args else args[0]


class _BenchlessFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
	def find_spec(self, fullname: str, _path, _target=None):
		if fullname.split(".")[0] in {"frappe", "werkzeug", "requests"}:
			return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
		return None

	def create_module(self, spec):
		return sys.modules.get(spec.name) or _StubModule(spec.name)

	def exec_module(self, _module) -> None:
		return None


def _load_cc_p640_automation():
	if importlib.util.find_spec("frappe") is not None:
		from platform_core.sdk import automation

		return automation, ()
	before_modules, finder = set(sys.modules), _BenchlessFinder()
	utils_mod = _StubModule("frappe.utils", CallbackManager=_CallbackQueue)
	frappe_mod = _StubModule(
		"frappe",
		_=lambda message, **_kw: message,
		whitelist=lambda **_kw: (lambda fn: fn),
		_dict=_AttrDict,
		PermissionError=PermissionError,
		ValidationError=ValueError,
		DoesNotExistError=LookupError,
		local=SimpleNamespace(db=None, flags=_AttrDict(), conf=_AttrDict()),
		utils=utils_mod,
	)
	sys.meta_path.append(finder)
	try:
		sys.modules.setdefault("frappe", frappe_mod)
		sys.modules.setdefault("frappe.utils", utils_mod)
		sys.modules.setdefault("werkzeug.exceptions", _StubModule("werkzeug.exceptions", HTTPException=Exception))
		sys.modules.setdefault("requests", SimpleNamespace(post=lambda *_a, **_kw: None, RequestException=OSError))
		from platform_core.sdk import automation

		return automation, tuple(set(sys.modules) - before_modules)
	finally:
		if finder in sys.meta_path:
			sys.meta_path.remove(finder)


class FakeCampaignJourneyPort:
	"""In-memory domain port double used to test pure conditional transition rules."""

	def __init__(self, active_tenant: str, *, permitted: bool = True) -> None:
		self.active_tenant, self.permitted, self.journeys = active_tenant, permitted, []

	def authorize(self, tenant_id: str, *, creates_journey: bool) -> None:
		if tenant_id != self.active_tenant:
			raise TenantScopeError("Cross-tenant transition refused.")
		if not self.permitted or (creates_journey and not self.permitted):
			raise CampaignTransitionPermissionError("Role is not permitted.")

	def journeys_for(self, tenant_id: str, campaign_name: str, recipient_type: str, recipient: str) -> list[JourneySnapshot]:
		return [
			row
			for row in self.journeys
			if (tenant_id, row.campaign_name, row.recipient_type, row.recipient) == (self.active_tenant, campaign_name, recipient_type, recipient)
		]

	def stop_journey(self, _tenant_id: str, journey_name: str) -> None:
		self.journeys = [
			JourneySnapshot(row.name, row.campaign_name, row.recipient_type, row.recipient, "Unsubscribed") if row.name == journey_name else row
			for row in self.journeys
		]

	def start_journey(self, _tenant_id: str, campaign_name: str, recipient_type: str, recipient: str, _start_date: str) -> str:
		journey_name = f"EC-{len(self.journeys) + 1:04d}"
		self.journeys.append(JourneySnapshot(journey_name, campaign_name, recipient_type, recipient, "In Progress"))
		return journey_name


class _TrialDoc:
	def __init__(self, site: _Mkt02TenantSite, fields: dict) -> None:
		self._site, self._fields = site, dict(fields)
		self.doctype, self.name = fields["doctype"], fields.get("name", "")

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def check_permission(self, action: str = "read") -> None:
		if not self._site.has_permission(self.doctype, action):
			raise self._site.PermissionError(f"Denied {action} on {self.doctype}")

	def insert(self):
		self.check_permission("create")
		return self._site.insert_record(self._fields)


class _Mkt02Transaction:
	def __init__(self, site: _Mkt02TenantSite) -> None:
		self._site = site
		self.before_commit, self.after_commit, self.after_rollback = _CallbackQueue(), _CallbackQueue(), _CallbackQueue()

	def exists(self, doctype: str, name_or_filters) -> str | None:
		if isinstance(name_or_filters, str):
			return name_or_filters if name_or_filters in self._site.tables.get(doctype, {}) else None
		matches = self._site.query_rows(doctype, name_or_filters)
		return matches[0]["name"] if matches else None

	def set_value(self, doctype: str, name: str, fieldname: str, field_value) -> None:
		self._site.tables[doctype][name][fieldname] = field_value

	def commit(self) -> None:
		self.after_rollback.reset()
		self.before_commit.run()
		while len(self.after_commit):
			with suppress(Exception):
				self.after_commit.run()

	def rollback(self) -> None:
		self.before_commit.reset()
		self.after_commit.reset()
		self.after_rollback.run()


class _Mkt02TenantSite:
	"""Isolated mkt02 trial tenant modelling ERPNext 16 Campaign, Email Campaign and CC-P640 hooks."""

	PermissionError, ValidationError, DoesNotExistError = PermissionError, ValueError, LookupError

	def __init__(
		self,
		site_name: str,
		automation_module,
		*,
		bind_cc_p640_rule: bool = True,
		frappe_version: str = "16.68.0",
		erpnext_version: str = "16.6.0",
		erpnext_license: str = "GNU General Public License (v3)",
		in_test: bool = True,
		site_environment: str = "trial",
	) -> None:
		self.site_name, self._automation, self.__version__, self.erpnext_version = site_name, automation_module, frappe_version, erpnext_version
		self.licenses = {"frappe": "MIT", "platform_core": "MIT", "erpnext": erpnext_license, "mkt02": "MIT"}
		self.roles, self.ai_enabled, self.today, self.bind_cc_p640_rule = {PERMITTED_ROLE}, True, date(2027, 1, 2), bind_cc_p640_rule
		self.flags = _AttrDict(in_test=in_test, in_install=False, in_migrate=False, in_patch=False, mute_messages=True)
		self.conf = {"site_environment": site_environment, "closed_app_modules": []}
		self.db = _Mkt02Transaction(self)
		self.local = SimpleNamespace(site=site_name, flags=self.flags, conf=self.conf, db=self.db)
		self.utils = SimpleNamespace(today=lambda: self.today.isoformat(), CallbackManager=_CallbackQueue)
		self.sent_deliveries, self.errors, self.seen_events = [], [], set()
		self.tables: dict[str, dict[str, dict]] = {
			"Campaign": {
				"CAMP-NURTURE": {"doctype": "Campaign", "name": "CAMP-NURTURE", "campaign_schedules": [{"send_after_days": 0, "email_template": "TPL-DAY0"}, {"send_after_days": 3, "email_template": "TPL-DAY3"}]},
				"CAMP-WELCOME": {"doctype": "Campaign", "name": "CAMP-WELCOME", "campaign_schedules": [{"send_after_days": 0, "email_template": "TPL-WELCOME"}]},
			},
			"Lead": {"LEAD-0001": {"doctype": "Lead", "name": "LEAD-0001", "email_id": f"lead1@{site_name}.example.test", "unsubscribed": 0}},
			"Email Campaign": {},
			"Email Unsubscribe": {},
			"Communication": {},
			"MKT02 Conversion": {},
		}

	def get_installed_apps(self, **_kwargs) -> list[str]:
		return ["frappe", "platform_core", "erpnext", "mkt02"]

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		if hook_name == "app_license":
			return [self.licenses[app_name]] if app_name in self.licenses else []
		if hook_name == self._automation.RECORD_EVENTS_HOOK and app_name == "mkt02":
			return {"MKT02 Conversion": ["conversion_recorded"]}
		if hook_name == "module_event_listeners" and app_name == "mkt02" and self.bind_cc_p640_rule:
			return {"mkt02.conversion_recorded": ["mkt02.rules.on_conversion_recorded"]}
		return {}

	def get_attr(self, dotted_path: str):
		if dotted_path == "erpnext.__version__":
			return self.erpnext_version
		if dotted_path == "mkt02.rules.on_conversion_recorded":
			def on_conversion_recorded(event) -> None:
				with self.activate():
					handle_conversion_event(event, RULE, frappe_module=self, start_date=self.today.isoformat(), seen_events=self.seen_events)

			on_conversion_recorded.__module__ = "mkt02.rules"
			return on_conversion_recorded
		raise AttributeError(dotted_path)

	def has_permission(self, _doctype: str, _action: str = "read") -> bool:
		return PERMITTED_ROLE in self.roles

	def get_doc(self, first, record_name: str | None = None):
		if isinstance(first, dict):
			return _TrialDoc(self, first)
		stored = self.tables.get(first, {}).get(record_name or "")
		if stored is None:
			raise self.DoesNotExistError(f"{first} {record_name}")
		return _TrialDoc(self, stored)

	def query_rows(self, doctype: str, filters: dict) -> list[dict]:
		rows = []
		for row in self.tables.get(doctype, {}).values():
			if all(
				(row.get(k) != cond[1] if isinstance(cond, tuple) and cond[0] == "!=" else row.get(k) in cond[1] if isinstance(cond, tuple) and cond[0] == "in" else row.get(k) == cond)
				for k, cond in filters.items()
			):
				rows.append(dict(row))
		return rows

	def get_list(self, doctype: str, *, filters: dict | None = None, fields: list[str] | None = None, pluck: str | None = None):
		if not self.has_permission(doctype, "read"):
			raise self.PermissionError(f"Denied read on {doctype}")
		rows = self.query_rows(doctype, filters or {})
		return [row[pluck] for row in rows] if pluck else ([{k: row.get(k) for k in fields} for row in rows] if fields else rows)

	def insert_record(self, raw_fields: dict) -> _TrialDoc:
		doctype = raw_fields["doctype"]
		bucket = self.tables.setdefault(doctype, {})
		record_name = raw_fields.get("name") or f"{doctype[:3].upper()}-{len(bucket) + 1:04d}"
		stored = {**raw_fields, "name": record_name}
		if doctype == "Email Campaign":
			# Matches erpnext/crm/doctype/email_campaign/email_campaign.py at 3eb2a94354.
			if self.query_rows("Email Campaign", {"campaign_name": stored["campaign_name"], "recipient": stored["recipient"], "status": ("in", ["In Progress", "Scheduled"])}):
				raise self.ValidationError("Email Campaign already active.")
			max_days = max(step["send_after_days"] for step in self.tables["Campaign"][stored["campaign_name"]]["campaign_schedules"])
			start_day = date.fromisoformat(stored["start_date"])
			stored["end_date"] = (start_day + timedelta(days=max_days)).isoformat()
			stored["status"] = "Scheduled" if start_day > self.today else "In Progress"
		if doctype == "Email Unsubscribe" and self.query_rows("Email Unsubscribe", {"email": stored["email"], "reference_doctype": stored["reference_doctype"], "reference_name": stored["reference_name"]}):
			raise self.ValidationError("Already unsubscribed.")
		bucket[record_name] = stored
		doc = _TrialDoc(self, stored)
		if doctype == "Email Unsubscribe" and stored.get("reference_doctype") == "Email Campaign":
			self.db.set_value("Email Campaign", stored["reference_name"], "status", "Unsubscribed")
		with self.activate():
			self._automation.publish_record_change(doc, "on_change")
		return doc

	def save_conversion(self, conversion_name: str, recipient: str, *, converted: int = 1) -> None:
		stored = {"doctype": "MKT02 Conversion", "name": conversion_name, "recipient_type": "Lead", "recipient": recipient, "converted": converted}
		self.tables["MKT02 Conversion"][conversion_name] = stored
		with self.activate():
			self._automation.publish_record_change(_TrialDoc(self, stored), "on_change")

	def send_due_campaign_emails(self) -> None:
		"""Matches ERPNext `set_email_campaign_status` + `send_email_to_leads_or_contacts`."""
		for row in self.tables["Email Campaign"].values():
			if row["status"] != "Unsubscribed":
				start_day, end_day = date.fromisoformat(row["start_date"]), date.fromisoformat(row["end_date"])
				row["status"] = "Scheduled" if start_day > self.today else ("In Progress" if end_day >= self.today else "Completed")
		for journey in list(self.tables["Email Campaign"].values()):
			start_day, end_day = date.fromisoformat(journey["start_date"]), date.fromisoformat(journey["end_date"])
			if journey["status"] == "Unsubscribed" or not (start_day <= self.today <= end_day):
				continue
			for step in self.tables["Campaign"][journey["campaign_name"]]["campaign_schedules"]:
				comm_key = f"{journey['name']}:{step['email_template']}"
				if start_day + timedelta(days=step["send_after_days"]) == self.today and comm_key not in self.tables["Communication"]:
					self.tables["Communication"][comm_key] = {"name": comm_key}
					self.sent_deliveries.append((journey["name"], journey["recipient"], step["email_template"]))

	@contextmanager
	def activate(self):
		gateway = SimpleNamespace(complete=self._complete_model)
		with ExitStack() as stack:
			stack.enter_context(patch.object(self._automation.frappe, "local", self.local))
			stack.enter_context(patch.object(self._automation.frappe, "db", self.db, create=True))
			stack.enter_context(patch.object(self._automation.frappe, "flags", self.flags, create=True))
			stack.enter_context(patch.object(self._automation.frappe, "log_error", lambda title=None, **_kw: self.errors.append(str(title))))
			stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_installed_apps", side_effect=self.get_installed_apps))
			stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.get_hooks))
			stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=self.get_attr))
			stack.enter_context(patch("platform_core.shell.app_modules._endpoints_open", return_value=True))
			stack.enter_context(patch("platform_core.subscription.record_module_event", return_value=None))
			stack.enter_context(patch("platform_core.shell.app_modules.frappe.get_doctype_app", side_effect=lambda dt: "mkt02" if dt == "MKT02 Conversion" else "erpnext"))
			stack.enter_context(patch.dict(sys.modules, {"platform_core.model_gateway.api": gateway}))
			import platform_core.model_gateway

			stack.enter_context(patch.object(platform_core.model_gateway, "api", gateway, create=True))
			yield

	def _complete_model(self, _route: str, _messages: list[dict], **_kwargs) -> dict:
		if not self.ai_enabled:
			raise RuntimeError("AI model gateway is offline.")
		return {"text": json.dumps({"next_campaign": "CAMP-WELCOME", "reason": "Post-conversion onboarding"})}


class TestCampaignTransitionDomainPort(unittest.TestCase):
	def test_cc_p710_a_fake_provider_conversion_stops_source_and_excludes_external_types(self) -> None:
		port = FakeCampaignJourneyPort(TENANT_A)
		self.assertIsInstance(port, CampaignJourneyPort)
		port.start_journey(TENANT_A, "CAMP-NURTURE", "Lead", "LEAD-0001", "2027-01-02")

		ignored = apply_conversion_transition(ConversionSignal(TENANT_A, "evt-0", "Lead", "LEAD-0001", False, "2027-01-02"), RULE, port=port)
		self.assertEqual((ignored.stopped, ignored.started, port.journeys[0].status), ((), None, "In Progress"))

		outcome = apply_conversion_transition(ConversionSignal(TENANT_A, "evt-1", "Lead", "LEAD-0001", True, "2027-01-02"), RULE, port=port)
		self.assertEqual((outcome.stopped, outcome.started), (("EC-0001",), "EC-0002"))
		self.assertEqual([row.status for row in port.journeys], ["Unsubscribed", "In Progress"])

		tree = ast.parse(Path(campaign_transition.__file__).read_text(encoding="utf-8"))
		imports = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names} | {
			node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
		}
		names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(any(mod.split(".")[0] in {"frappe", "erpnext"} for mod in imports))
		self.assertNotIn("Document", names)

	def test_cc_p710_b_fake_provider_same_event_starts_no_second_journey_and_checks_access(self) -> None:
		port, seen = FakeCampaignJourneyPort(TENANT_A), set()
		port.start_journey(TENANT_A, "CAMP-NURTURE", "Lead", "LEAD-0001", "2027-01-02")
		signal = ConversionSignal(TENANT_A, "evt-1", "Lead", "LEAD-0001", True, "2027-01-02")

		first = apply_conversion_transition(signal, RULE, port=port, seen_events=seen)
		second = apply_conversion_transition(signal, RULE, port=port, seen_events=seen)
		port.journeys[1] = JourneySnapshot("EC-0002", "CAMP-WELCOME", "Lead", "LEAD-0001", "Completed")
		third = apply_conversion_transition(signal, RULE, port=port)

		self.assertEqual((first.started, second.started, third.started, len(port.journeys)), ("EC-0002", None, None, 2))
		with self.assertRaises(TenantScopeError):
			apply_conversion_transition(ConversionSignal(TENANT_B, "evt-2", "Lead", "LEAD-0001", True, "2027-01-02"), RULE, port=port)
		with self.assertRaises(CampaignTransitionPermissionError):
			apply_conversion_transition(signal, RULE, port=FakeCampaignJourneyPort(TENANT_A, permitted=False))


class TestMkt02CampaignTransitionIntegration(unittest.TestCase):
	_added_modules: tuple[str, ...] = ()
	_automation = None

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls._automation, cls._added_modules = _load_cc_p640_automation()

	@classmethod
	def tearDownClass(cls) -> None:
		for mod_name in cls._added_modules:
			sys.modules.pop(mod_name, None)
			parent_name, _dot, attr_name = mod_name.rpartition(".")
			if parent_name in sys.modules:
				with suppress(AttributeError):
					delattr(sys.modules[parent_name], attr_name)
		super().tearDownClass()

	def _site(self, site_name: str, **kwargs) -> _Mkt02TenantSite:
		return _Mkt02TenantSite(site_name, self._automation, **kwargs)

	def test_cc_p710_a_conversion_event_stops_subsequent_delivery_via_cc_p640(self) -> None:
		unbound = self._site(TENANT_A, bind_cc_p640_rule=False)
		unbound.insert_record({"doctype": "Email Campaign", "name": "EC-RAW", "campaign_name": "CAMP-NURTURE", "email_campaign_for": "Lead", "recipient": "LEAD-0001", "start_date": "2027-01-02"})
		unbound.send_due_campaign_emails()
		unbound.tables["Email Campaign"]["EC-RAW"]["status"] = "Completed"
		unbound.save_conversion("CONV-RAW", "LEAD-0001")
		with unbound.activate():
			unbound.db.commit()
		unbound.today = date(2027, 1, 5)
		unbound.send_due_campaign_emails()
		self.assertEqual([tpl for _ec, _rec, tpl in unbound.sent_deliveries], ["TPL-DAY0", "TPL-DAY3"])

		tenant_a, tenant_b = self._site(TENANT_A), self._site(TENANT_B)
		for tenant in (tenant_a, tenant_b):
			tenant.insert_record({"doctype": "Email Campaign", "name": "EC-N1", "campaign_name": "CAMP-NURTURE", "email_campaign_for": "Lead", "recipient": "LEAD-0001", "start_date": "2027-01-02"})
			tenant.send_due_campaign_emails()

		tenant_a.save_conversion("CONV-0001", "LEAD-0001")
		with tenant_a.activate():
			tenant_a.db.commit()
		self.assertEqual((tenant_a.tables["Email Campaign"]["EC-N1"]["status"], tenant_b.tables["Email Campaign"]["EC-N1"]["status"]), ("Unsubscribed", "In Progress"))

		for tenant in (tenant_a, tenant_b):
			tenant.today = date(2027, 1, 5)
			tenant.send_due_campaign_emails()
		self.assertNotIn("TPL-DAY3", [tpl for _ec, _rec, tpl in tenant_a.sent_deliveries])
		self.assertIn("TPL-DAY3", [tpl for _ec, _rec, tpl in tenant_b.sent_deliveries])

	def test_cc_p710_b_same_event_starts_no_second_journey_and_checks_role_ai_and_profile(self) -> None:
		tenant_a = self._site(TENANT_A)
		tenant_a.insert_record({"doctype": "Email Campaign", "name": "EC-N1", "campaign_name": "CAMP-NURTURE", "email_campaign_for": "Lead", "recipient": "LEAD-0001", "start_date": "2027-01-02"})
		tenant_a.save_conversion("CONV-0001", "LEAD-0001")
		tenant_a.save_conversion("CONV-0001", "LEAD-0001")
		with tenant_a.activate():
			tenant_a.db.commit()
		welcome_journeys = [row for row in tenant_a.tables["Email Campaign"].values() if row["campaign_name"] == "CAMP-WELCOME"]
		self.assertEqual((len(welcome_journeys), tenant_a.errors), (1, []))

		tenant_a.save_conversion("CONV-0001", "LEAD-0001")
		with tenant_a.activate():
			tenant_a.db.commit()
		welcome_journeys[0]["status"] = "Completed"
		tenant_a.seen_events.clear()
		tenant_a.save_conversion("CONV-0001", "LEAD-0001")
		with tenant_a.activate():
			tenant_a.db.commit()
		self.assertEqual(len(tenant_a.tables["Email Campaign"]), 2)

		tenant_a.roles = {UNPERMITTED_ROLE}
		fake_event = SimpleNamespace(key="mkt02.conversion_recorded", payload={"doctype": "MKT02 Conversion", "name": "CONV-0001"})
		with self.assertRaises(CampaignTransitionPermissionError):
			handle_conversion_event(fake_event, RULE, frappe_module=tenant_a)
		with tenant_a.activate(), self.assertRaises(CampaignTransitionPermissionError):
			suggest_transition_campaign("CAMP-NURTURE", ["CAMP-WELCOME"], "Trial converted", frappe_module=tenant_a)

		tenant_a.roles = {PERMITTED_ROLE}
		with tenant_a.activate():
			proposal = suggest_transition_campaign("CAMP-NURTURE", ["CAMP-WELCOME"], "Trial converted without contact details", frappe_module=tenant_a)
			self.assertEqual((proposal["next_campaign"], proposal["needs_human_approval"], len(tenant_a.tables["Email Campaign"])), ("CAMP-WELCOME", True, 2))
			with self.assertRaises(ValueError):
				suggest_next_campaign("CAMP-NURTURE", ["CAMP-WELCOME"], "lead1@mkt02.example.test", advisor=SimpleNamespace(propose_next_campaign=lambda *_a: {}))
			tenant_a.ai_enabled = False
			with self.assertRaises(RuntimeError):
				suggest_transition_campaign("CAMP-NURTURE", ["CAMP-WELCOME"], "Trial converted", frappe_module=tenant_a)

		tenant_b = self._site(TENANT_B)
		tenant_b.ai_enabled = False
		tenant_b.insert_record({"doctype": "Email Campaign", "name": "EC-B1", "campaign_name": "CAMP-NURTURE", "email_campaign_for": "Lead", "recipient": "LEAD-0001", "start_date": "2027-01-02"})
		tenant_b.save_conversion("CONV-B1", "LEAD-0001")
		with tenant_b.activate():
			tenant_b.db.commit()
		self.assertEqual(tenant_b.tables["Email Campaign"]["EC-B1"]["status"], "Unsubscribed")

		self.assertTrue(ensure_mkt02_trial_profile(tenant_a)["compatible"])
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_mkt02_trial_profile(self._site(TENANT_A, erpnext_version="15.40.0"), ensure_compatible=True)
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_mkt02_trial_profile(self._site(TENANT_A, erpnext_license="AGPL-3.0"), ensure_compatible=True)
		with self.assertRaises(ProductionTrialRefusedError):
			ensure_mkt02_trial_profile(self._site(TENANT_A, in_test=False, site_environment="production"))


if __name__ == "__main__":
	unittest.main()
