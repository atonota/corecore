# SPDX-License-Identifier: MIT
"""CC-P740 (Utopia HYB-DDD04): verify producer and consumer versions of business events."""

from __future__ import annotations

import ast
import copy
import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))


def _real_frappe_bench() -> bool:
	loaded = sys.modules.get("frappe")
	return (getattr(loaded, "__file__", None) is not None) if loaded is not None else (importlib.util.find_spec("frappe") is not None)


REAL_FRAPPE_BENCH = _real_frappe_bench()


def _stand_in_module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _load_webhook_sdk():
	if "requests" not in sys.modules and importlib.util.find_spec("requests") is None:
		adapters = _stand_in_module("requests.adapters", HTTPAdapter=object, BaseAdapter=object)
		for mod_name, mod_obj in {
			"requests": _stand_in_module("requests", Session=object, RequestException=OSError, adapters=adapters),
			"requests.adapters": adapters,
			"urllib3": _stand_in_module("urllib3"),
			"urllib3.connection": _stand_in_module("urllib3.connection", HTTPConnection=object, HTTPSConnection=object),
			"urllib3.connectionpool": _stand_in_module("urllib3.connectionpool", HTTPSConnectionPool=object),
			"urllib3.exceptions": _stand_in_module("urllib3.exceptions", ConnectTimeoutError=TimeoutError, NewConnectionError=ConnectionError),
		}.items():
			sys.modules.setdefault(mod_name, mod_obj)
	if "babel" not in sys.modules and importlib.util.find_spec("babel") is None:
		for mod_name, mod_obj in {
			"babel": _stand_in_module("babel", Locale=object, UnknownLocaleError=ValueError),
			"babel.lists": _stand_in_module("babel.lists", format_list=lambda seq, **kw: ", ".join(map(str, seq))),
			"babel.numbers": _stand_in_module("babel.numbers", format_decimal=lambda num, **kw: str(num)),
		}.items():
			sys.modules.setdefault(mod_name, mod_obj)
	added_frappe = False
	if "frappe" not in sys.modules and not REAL_FRAPPE_BENCH:
		sys.modules["frappe"] = _stand_in_module(
			"frappe", _=lambda text, **kw: text, local=SimpleNamespace(site=None),
			ValidationError=ValueError, PermissionError=PermissionError, DoesNotExistError=LookupError,
		)
		added_frappe = True
	try:
		return importlib.import_module("platform_core.sdk.webhooks")
	finally:
		if added_frappe:
			sys.modules.pop("frappe", None)


webhooks = _load_webhook_sdk()
import platform_core.model_gateway  # noqa: E402
from platform_core.sdk import event_contracts, frappe_events  # noqa: E402
from platform_core.sdk.event_contracts import (  # noqa: E402
	BusinessEventExchange, EventConsumerContract, EventContractRegistry, EventOwnershipError,
	EventPermissionError, EventProducerContract, EventTransportPort, FakeEventTransport,
	FakeProjectionStore, FakeTenantEventWorkspace, IncompatibleEventSchemaError,
	InvalidEventEnvelopeError, ProjectionStorePort, SourceTableWriteError, TenantMismatchError,
)
from platform_core.sdk.frappe_events import (  # noqa: E402
	PERMITTED_ROLE, PROJECTION_DOCTYPE, SOURCE_DOCTYPE, UNPERMITTED_ROLE, FrappeEventTransport,
	FrappeProjectionStore, IncompatibleTrialProfileError, ProductionTrialRefusedError,
	ensure_ddd04_trial_schema, guard_source_write, suggest_consumer_mapping, verify_ddd04_trial_profile,
)

TENANT_A, TENANT_B = "ddd04-a.localhost", "ddd04-b.localhost"
COMPANY_A, COMPANY_B = "DDD04 Tenant A Logistics", "DDD04 Tenant B Logistics"
EVENT_NAME, PRODUCER_APP, CONSUMER_APP = "fulfilment.dispatched", "ddd04_fulfilment", "ddd04_projection"
BASE_REQ = {"shipment_id": "string", "units": "integer"}
V1_0_PRODUCER = EventProducerContract(EVENT_NAME, PRODUCER_APP, SOURCE_DOCTYPE, "1.0.0", BASE_REQ)
V1_1_PRODUCER = EventProducerContract(EVENT_NAME, PRODUCER_APP, SOURCE_DOCTYPE, "1.1.0", BASE_REQ, {"carrier_note": "string"})
V2_0_PRODUCER = EventProducerContract(EVENT_NAME, PRODUCER_APP, SOURCE_DOCTYPE, "2.0.0", {"shipment_id": "string", "packages": "integer"})
V1_0_CONSUMER = EventConsumerContract(CONSUMER_APP, EVENT_NAME, PRODUCER_APP, ">=1.0.0,<2.0.0", BASE_REQ, projection_table=PROJECTION_DOCTYPE)
V1_1_CONSUMER = EventConsumerContract(CONSUMER_APP, EVENT_NAME, PRODUCER_APP, ">=1.0.0,<2.0.0", BASE_REQ, {"carrier_note": "string"}, PROJECTION_DOCTYPE)


def _registry() -> EventContractRegistry:
	registry = EventContractRegistry()
	registry.register_producer(V1_1_PRODUCER)
	registry.register_consumer(V1_0_CONSUMER)
	return registry


class BusinessEventContractChecks:
	def test_unregistered_event_or_producer_cannot_reuse_a_projection(self):
		exchange = self.exchange_for(TENANT_A)
		for event, owner in ((EVENT_NAME, "ddd04_intruder"), ("other.dispatched", PRODUCER_APP)):
			producer = EventProducerContract(event, owner, SOURCE_DOCTYPE, "1.0.0", BASE_REQ)
			envelope = producer.build_envelope(
				tenant=TENANT_A, actor_module=owner, fields={"shipment_id": "SHP-1", "units": 2}
			)
			consumer = EventConsumerContract(
				CONSUMER_APP, event, owner, ">=1.0.0,<2.0.0", BASE_REQ, projection_table=PROJECTION_DOCTYPE
			)
			with self.assertRaises(EventOwnershipError):
				exchange.consume(consumer, envelope, active_tenant=TENANT_A, record_id="SHP-1")
			self.assertIsNone(exchange.projections.read_projection(TENANT_A, PROJECTION_DOCTYPE, "SHP-1"))

	def test_projection_rejects_system_fields_and_unregistered_targets(self):
		store = self.exchange_for(TENANT_A).projections
		values = {"shipment_id": "SHP-1", "units": 5}
		for target in ("Unregistered", SOURCE_DOCTYPE):
			with self.assertRaises(SourceTableWriteError):
				store.write_projection(CONSUMER_APP, TENANT_A, target, "SHP-1", values)
		for existing in (False, True):
			if existing:
				store.write_projection(CONSUMER_APP, TENANT_A, PROJECTION_DOCTYPE, "SHP-1", values)
			before = store.read_projection(TENANT_A, PROJECTION_DOCTYPE, "SHP-1")
			for key in ("doctype", "name", "tenant_id", "record_key", "flags", "owner", "docstatus"):
				with self.subTest(key=key, existing=existing), self.assertRaises(EventPermissionError):
					store.write_projection(CONSUMER_APP, TENANT_A, PROJECTION_DOCTYPE, "SHP-1", values | {key: "other"})
			self.assertEqual(store.read_projection(TENANT_A, PROJECTION_DOCTYPE, "SHP-1"), before)

	"""Shared contract suite executed against both the fake domain ports and the Frappe ddd04 trial profile."""

	def exchange_for(self, tenant_id: str, *, permitted: bool = True) -> BusinessEventExchange:
		raise NotImplementedError

	def test_cc_p740_a_validates_envelope_and_old_consumer_reads_new_optional_field(self) -> None:
		exchange_a, exchange_b = self.exchange_for(TENANT_A), self.exchange_for(TENANT_B)
		self.assertIsInstance(exchange_a.transport, EventTransportPort)
		self.assertIsInstance(exchange_a.projections, ProjectionStorePort)

		emitted_v1_0 = exchange_a.publish(V1_0_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-100", "units": 3})
		self.assertEqual((emitted_v1_0.producer, emitted_v1_0.version, emitted_v1_0.tenant), (PRODUCER_APP, "1.0.0", TENANT_A))
		self.assertTrue(emitted_v1_0.event_id)
		projected_v1_0 = exchange_a.consume(V1_1_CONSUMER, emitted_v1_0, active_tenant=TENANT_A, record_id="SHP-100")
		self.assertEqual(projected_v1_0["fields"], {"shipment_id": "SHP-100", "units": 3})

		for tenant_id, exchange, code in ((TENANT_A, exchange_a, "SHP-101"), (TENANT_B, exchange_b, "SHP-201")):
			emitted_v1_1 = exchange.publish(
				V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=tenant_id,
				fields={"shipment_id": code, "units": 5, "carrier_note": "Cold chain"},
			)
			consumed = exchange.consume(V1_0_CONSUMER, emitted_v1_1, active_tenant=tenant_id, record_id=code)
			self.assertEqual((consumed["version"], consumed["event_id"], consumed["fields"]), ("1.1.0", emitted_v1_1.event_id, {"shipment_id": code, "units": 5}))
			stored = exchange.projections.read_projection(tenant_id, PROJECTION_DOCTYPE, code)
			self.assertEqual((stored["shipment_id"], stored["units"]), (code, 5))

		for bad_id in ("", "   ", "bad id"):
			with self.assertRaises(InvalidEventEnvelopeError):
				exchange_a.publish(V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-109", "units": 1}, event_id=bad_id)

	def test_cc_p740_b_rejects_incompatible_schema_ownership_violation_and_source_table_write(self) -> None:
		exchange_a, exchange_b = self.exchange_for(TENANT_A), self.exchange_for(TENANT_B)
		emitted_v2_0 = exchange_a.publish(V2_0_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-300", "packages": 2})
		with self.assertRaises(IncompatibleEventSchemaError):
			exchange_a.consume(V1_0_CONSUMER, emitted_v2_0, active_tenant=TENANT_A, record_id="SHP-300")
		self.assertIsNone(exchange_a.projections.read_projection(TENANT_A, PROJECTION_DOCTYPE, "SHP-300"))

		for invalid_fields in ({"shipment_id": "SHP-301"}, {"shipment_id": "SHP-301", "units": "five"}, {"shipment_id": "SHP-301", "units": True}, {"shipment_id": "SHP-301", "units": 2, "extra": "x"}):
			with self.subTest(invalid_fields=invalid_fields), self.assertRaises(IncompatibleEventSchemaError):
				exchange_a.publish(V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields=invalid_fields)

		with self.assertRaises(EventOwnershipError):
			exchange_a.publish(V1_1_PRODUCER, actor_module="ddd04_intruder", tenant_id=TENANT_A, fields={"shipment_id": "SHP-302", "units": 1})

		emitted_a = exchange_a.publish(V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-303", "units": 4, "carrier_note": "Fragile"})
		with self.assertRaises(TenantMismatchError):
			exchange_b.consume(V1_0_CONSUMER, emitted_a, active_tenant=TENANT_B, record_id="SHP-303")
		with self.assertRaises(TenantMismatchError):
			exchange_b.publish(V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-304", "units": 1})
		self.assertIsNone(exchange_b.projections.read_projection(TENANT_B, PROJECTION_DOCTYPE, "SHP-303"))

		with self.assertRaises(SourceTableWriteError):
			exchange_a.consume(V1_0_CONSUMER, emitted_a, active_tenant=TENANT_A, record_id="SHP-303", target_table=SOURCE_DOCTYPE)
		with self.assertRaises(SourceTableWriteError):
			exchange_a.projections.write_projection(CONSUMER_APP, TENANT_A, SOURCE_DOCTYPE, "SHP-303", {"shipment_id": "SHP-303", "units": 4})

		unpermitted = self.exchange_for(TENANT_A, permitted=False)
		with self.assertRaises(EventPermissionError):
			unpermitted.publish(V1_1_PRODUCER, actor_module=PRODUCER_APP, tenant_id=TENANT_A, fields={"shipment_id": "SHP-305", "units": 2})
		with self.assertRaises(EventPermissionError):
			unpermitted.consume(V1_0_CONSUMER, emitted_a, active_tenant=TENANT_A, record_id="SHP-303")


class FakeEventProviderContractTest(BusinessEventContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.workspace = FakeTenantEventWorkspace()

	def exchange_for(self, tenant_id: str, *, permitted: bool = True) -> BusinessEventExchange:
		registry = _registry()
		roles = (PERMITTED_ROLE,) if permitted else (UNPERMITTED_ROLE,)
		return BusinessEventExchange(
			registry,
			FakeEventTransport(self.workspace, active_tenant=tenant_id, roles=roles),
			FakeProjectionStore(self.workspace, registry=registry, active_tenant=tenant_id, roles=roles),
		)


class _StandInDoc:
	"""Document stand-in matching Frappe 16.68.0 permission checks and `before_validate` / `on_trash` hooks."""

	def __init__(self, host: _TrialFrappeHost, fields: dict) -> None:
		self._host, self._fields, self.doctype = host, copy.deepcopy(fields), fields["doctype"]

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def set(self, key: str, field_value) -> None:
		self._fields[key] = copy.deepcopy(field_value)

	def check_permission(self, permtype: str = "read") -> None:
		if not self._host.has_permission(self.doctype, permtype):
			raise self._host.PermissionError(permtype)

	def insert(self, ignore_permissions: bool = False):
		self._host.run_doc_hooks(self, "before_validate")
		if not ignore_permissions:
			self.check_permission("create")
		key = self._fields.get("name") or self._fields.get("record_key") or self._fields.get("role_name")
		self._fields["name"] = key
		self._host.tables[self._host.local.site].setdefault(self.doctype, {})[key] = copy.deepcopy(self._fields)
		return self

	def save(self, ignore_permissions: bool = False):
		self._host.run_doc_hooks(self, "before_validate")
		if not ignore_permissions:
			self.check_permission("write")
		self._host.tables[self._host.local.site].setdefault(self.doctype, {})[self._fields["name"]] = copy.deepcopy(self._fields)
		return self

	def delete(self):
		self._host.run_doc_hooks(self, "on_trash")
		self.check_permission("write")
		self._host.tables[self._host.local.site].get(self.doctype, {}).pop(self._fields["name"], None)


class _TrialFrappeHost:
	"""Two-tenant Frappe 16.68.0 trial stand-in with `doc_events` hooks, webhook store and model toggle."""

	class PermissionError(PermissionError):
		pass

	class DoesNotExistError(LookupError):
		pass

	def __init__(self, *, frappe_version: str = "16.68.0", frappe_license: str = "MIT", in_test: bool = True, site_environment: str = "trial") -> None:
		self.ValidationError = ValueError
		self.__version__ = frappe_version
		self._licenses = {"frappe": frappe_license, "platform_core": "mit"}
		self.flags = SimpleNamespace(in_test=in_test, active_event_consumer=None)
		self.conf = {"site_environment": site_environment}
		self.local = SimpleNamespace(site=TENANT_A, lang="en-GB")
		self.roles = (PERMITTED_ROLE,)
		self.ai_enabled = True
		self.tables: dict[str, dict[str, dict[str, dict]]] = {TENANT_A: {}, TENANT_B: {}}
		self.dispatched: dict[str, list[tuple[str, str, bytes]]] = {TENANT_A: [], TENANT_B: []}
		self.db = SimpleNamespace(exists=lambda doctype, name: name in self.tables[self.local.site].get(doctype, {}))
		vars(self)["_"] = lambda text, **kw: text

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		if hook_name == "app_license" and app_name in self._licenses:
			return [self._licenses[app_name]]
		return []

	def has_permission(self, doctype: str, ptype: str = "read") -> bool:
		if doctype in {"Role", "DocType"}:
			return "System Manager" in self.roles or PERMITTED_ROLE in self.roles
		return PERMITTED_ROLE in self.roles and ptype in {"read", "write", "create"}

	def get_doc(self, first, name: str | None = None):
		if isinstance(first, dict):
			return _StandInDoc(self, first)
		stored = self.tables[self.local.site].get(first, {}).get(name or "")
		if stored is None:
			raise self.DoesNotExistError(f"{first} {name}")
		return _StandInDoc(self, stored)

	def run_doc_hooks(self, doc: _StandInDoc, hook_event: str) -> None:
		guard_source_write(doc, hook_event)

	def complete(self, route: str, messages: list[dict], schema=None, limit: int | None = None) -> dict:
		if not self.ai_enabled:
			raise TimeoutError("Model gateway is unavailable.")
		return {"text": json.dumps({"compatible_fields": ["shipment_id", "units"], "ignored_optional": ["carrier_note"]})}


def _parsed_doc_events() -> dict:
	hooks_source = Path(frappe_events.__file__).parents[1] / "hooks.py"
	for node in ast.parse(hooks_source.read_text(encoding="utf-8")).body:
		if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == "doc_events" for target in node.targets):
			return ast.literal_eval(node.value)
	raise AssertionError("doc_events is missing from hooks.py")


class FrappeTrialEventContractTest(BusinessEventContractChecks, unittest.TestCase):
	def setUp(self) -> None:
		self.host = _TrialFrappeHost()
		for site in (TENANT_A, TENANT_B):
			with self._activate(site, ("System Manager", PERMITTED_ROLE)):
				ensure_ddd04_trial_schema(self.host)
				self.host.get_doc({"doctype": SOURCE_DOCTYPE, "record_key": f"{site}:SHP-SEED", "tenant_id": site, "shipment_id": "SHP-SEED", "units": 2}).insert()

	@contextmanager
	def _activate(self, tenant_id: str, roles: tuple[str, ...]):
		previous_site, previous_roles = self.host.local.site, self.host.roles
		self.host.local.site, self.host.roles = tenant_id, roles
		frappe_mod = _stand_in_module("frappe", **self.host.__dict__)
		for attr in ("get_hooks", "has_permission", "get_doc", "PermissionError", "DoesNotExistError"):
			setattr(frappe_mod, attr, getattr(self.host, attr))
		gateway_api = _stand_in_module("platform_core.model_gateway.api", complete=self.host.complete)

		def record_publish(published_event: str, company: str, body):
			payload_bytes = body.to_bytes("en-GB") if isinstance(body, webhooks.EventPayload) else body
			self.host.dispatched[self.host.local.site].append((published_event, company, payload_bytes))
			return ["00000000-0000-4000-8000-000000000740"]

		with (
			patch.dict(sys.modules, {"frappe": frappe_mod, "platform_core.model_gateway.api": gateway_api}),
			patch.object(platform_core.model_gateway, "api", gateway_api, create=True),
			patch.object(webhooks, "for_current_site", lambda: SimpleNamespace(publish=record_publish)),
		):
			try:
				yield
			finally:
				self.host.local.site, self.host.roles = previous_site, previous_roles

	def exchange_for(self, tenant_id: str, *, permitted: bool = True) -> BusinessEventExchange:
		roles = (PERMITTED_ROLE,) if permitted else (UNPERMITTED_ROLE,)
		company = COMPANY_A if tenant_id == TENANT_A else COMPANY_B
		registry = _registry()
		return BusinessEventExchange(
			registry,
			FrappeEventTransport(company=company, activate=lambda: self._activate(tenant_id, roles)),
			FrappeProjectionStore(registry=registry, activate=lambda: self._activate(tenant_id, roles)),
		)

	def test_cc_p740_b_consumer_scope_blocks_direct_frappe_doc_write_to_source_table(self) -> None:
		before = copy.deepcopy(self.host.tables[TENANT_A][SOURCE_DOCTYPE])
		with self._activate(TENANT_A, (PERMITTED_ROLE,)):
			self.host.flags.active_event_consumer = CONSUMER_APP
			try:
				for ignore_flag in (False, True):
					with self.assertRaises(SourceTableWriteError):
						self.host.get_doc({"doctype": SOURCE_DOCTYPE, "record_key": f"{TENANT_A}:SHP-TAMPER", "tenant_id": TENANT_A, "shipment_id": "SHP-TAMPER", "units": 9}).insert(ignore_permissions=ignore_flag)
					with self.assertRaises(SourceTableWriteError):
						self.host.get_doc(SOURCE_DOCTYPE, f"{TENANT_A}:SHP-SEED").delete()
			finally:
				self.host.flags.active_event_consumer = None
		self.assertEqual(self.host.tables[TENANT_A][SOURCE_DOCTYPE], before)


class WebhookSdkAndBoundaryTrialTest(unittest.TestCase):
	def test_missing_declarations_do_not_allow_consumer_writes(self):
		host = _TrialFrappeHost()
		host.flags.active_event_consumer = CONSUMER_APP
		with patch.object(frappe_events, "_frappe", return_value=host), patch.object(host, "get_hooks", return_value=[]):
			with self.assertRaises(SourceTableWriteError):
				guard_source_write(SimpleNamespace(doctype=SOURCE_DOCTYPE))

	def test_cc_p740_a_webhook_sdk_signs_and_verifies_versioned_payload_and_ai_fallback(self) -> None:
		secret = webhooks.new_secret()
		captured: list[dict] = []
		envelope = V1_1_PRODUCER.build_envelope(tenant=TENANT_A, actor_module=PRODUCER_APP, fields={"shipment_id": "SHP-740", "units": 7, "carrier_note": "Express"})
		payload = webhooks.EventPayload.from_envelope(envelope, status="dispatched", code="ok")
		subscription = webhooks.EventSubscription(EVENT_NAME, COMPANY_A, "https://hooks.ddd04.example.invalid/events", webhooks.secret_key(secret))
		publisher = webhooks.EventPublisher([subscription], tenant_language="en-GB", request=lambda method, url, *, body, headers: (captured.append({"body": body, "headers": headers}), SimpleNamespace(status_code=202))[1])
		with patch.dict(sys.modules, {"frappe": SimpleNamespace(local=SimpleNamespace(site=TENANT_B))}):
			with self.assertRaises(TenantMismatchError):
				publisher.publish(EVENT_NAME, COMPANY_A, payload)
		self.assertEqual(captured, [])
		with patch.dict(sys.modules, {"frappe": SimpleNamespace(local=SimpleNamespace(site=TENANT_A))}):
			publisher.publish(EVENT_NAME, COMPANY_A, payload)
		self.assertEqual(len(captured), 1)

		for delta in (-301, 301):
			stamp = int(captured[0]["headers"]["webhook-timestamp"])
			with patch.object(webhooks.time, "time", return_value=stamp + delta), self.assertRaises(EventPermissionError):
				webhooks.verify_webhook_delivery(secret, captured[0]["headers"], captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_A)
		for field, invalid_header in (("webhook-id", "ö"), ("webhook-timestamp", None), ("webhook-signature", 1)):
			with self.assertRaises(EventPermissionError):
				webhooks.verify_webhook_delivery(secret, captured[0]["headers"] | {field: invalid_header}, captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_A)
		for key in (b"", b"short", None):
			with self.assertRaises(EventPermissionError):
				webhooks.verify_webhook_delivery(key, captured[0]["headers"], captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_A)

		verified = webhooks.verify_webhook_delivery(secret, captured[0]["headers"], captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_A)
		self.assertEqual((verified["producer"], verified["version"], verified["tenant"], verified["event_id"]), (PRODUCER_APP, "1.1.0", TENANT_A, envelope.event_id))
		self.assertEqual(verified["fields"], {"shipment_id": "SHP-740", "units": 7})

		with self.assertRaises(TenantMismatchError):
			webhooks.verify_webhook_delivery(secret, captured[0]["headers"], captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_B)
		with self.assertRaises(EventPermissionError):
			webhooks.verify_webhook_delivery(webhooks.new_secret(), captured[0]["headers"], captured[0]["body"], V1_0_CONSUMER, active_tenant=TENANT_A)
		with self.assertRaises(InvalidEventEnvelopeError):
			webhooks.EventPayload(event=EVENT_NAME, producer=PRODUCER_APP, version="1.0")

		trial = FrappeTrialEventContractTest("test_cc_p740_a_validates_envelope_and_old_consumer_reads_new_optional_field")
		trial.setUp()
		tables_before = copy.deepcopy(trial.host.tables)
		with trial._activate(TENANT_A, (PERMITTED_ROLE,)):
			suggestion = suggest_consumer_mapping(V1_0_CONSUMER, envelope.to_dict())
			self.assertEqual((suggestion["needs_human_approval"], suggestion["compatible_fields"], trial.host.tables), (True, ["shipment_id", "units"], tables_before))
			trial.host.ai_enabled = False
			with self.assertRaises(TimeoutError):
				suggest_consumer_mapping(V1_0_CONSUMER, envelope.to_dict())
		self.assertEqual(trial.exchange_for(TENANT_A).consume(V1_0_CONSUMER, envelope, active_tenant=TENANT_A, record_id="SHP-740")["fields"], {"shipment_id": "SHP-740", "units": 7})

	def test_cc_p740_b_domain_purity_hooks_guard_and_ddd04_trial_profile(self) -> None:
		tree = ast.parse(Path(event_contracts.__file__).read_text(encoding="utf-8"))
		imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names} | {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
		identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(imported & {"frappe", "requests", "urllib3"})
		self.assertFalse(identifiers & {"frappe", "Document", "sql", "model_gateway"})

		registry = _registry()
		with self.assertRaises(EventOwnershipError):
			registry.register_producer(EventProducerContract(EVENT_NAME, "ddd04_other", "DDD04 Other", "1.0.0", {"shipment_id": "string"}))
		with self.assertRaises(SourceTableWriteError):
			registry.register_consumer(EventConsumerContract("ddd04_bad_consumer", EVENT_NAME, PRODUCER_APP, ">=1.0.0,<2.0.0", {"shipment_id": "string"}, projection_table=SOURCE_DOCTYPE))

		wildcard_hooks = _parsed_doc_events()["*"]
		self.assertIn("platform_core.sdk.frappe_events.guard_source_write", wildcard_hooks["before_validate"])
		self.assertIn("platform_core.sdk.frappe_events.guard_source_write", wildcard_hooks["on_trash"])

		report = verify_ddd04_trial_profile(_TrialFrappeHost(frappe_version="16.68.0", frappe_license="MIT"))
		self.assertEqual((report["compatible"], report["trial"], report["frappe_version"], report["frappe_range"], report["sdk_range"], report["license"]), (True, "ddd04", "16.68.0", ">=16.56.0,<17.0.0", ">=1.0.0,<2.0.0", "MIT"))
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_ddd04_trial_profile(_TrialFrappeHost(frappe_version="16.55.0"), ensure_compatible=True)
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_ddd04_trial_profile(_TrialFrappeHost(frappe_version="15.40.0"), ensure_compatible=True)
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_ddd04_trial_profile(_TrialFrappeHost(frappe_license="AGPL-3.0"), ensure_compatible=True)
		for live_env in ("production", "", "unconfirmed"):
			production = _TrialFrappeHost(in_test=False, site_environment=live_env)
			with self.assertRaises(ProductionTrialRefusedError):
				ensure_ddd04_trial_schema(production)
			self.assertEqual(production.tables[TENANT_A], {})


if __name__ == "__main__":
	unittest.main()
