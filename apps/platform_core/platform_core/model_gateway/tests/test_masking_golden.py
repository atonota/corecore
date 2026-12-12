"""G-90 golden tests: personal data is masked locally before any external model call.

The tests need no Frappe site. When Frappe is not installed, a small stand-in module
supplies only ``frappe.conf``. The network record test also needs ``requests``.
"""

import importlib.util
import json
import runpy
import sys
import threading
import types
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

if importlib.util.find_spec("frappe") is None:
	stand_in = types.ModuleType("frappe")
	stand_in.conf = {}
	stand_in.PermissionError = PermissionError
	sys.modules["frappe"] = stand_in

import frappe

from platform_core.model_gateway import policy
from platform_core.privacy import masking

EXTERNAL = "https://provider.example.test"
REDACTED = "[REDACTED]"

# Each raw value must leave the gateway as exactly one "[REDACTED]" marker.
GOLDEN_SENSITIVE = {
	"tckn": "10000000146",
	"tckn_spaced": "100 000 001 46",
	"vkn": "4840847211",
	"iban": "TR33 0006 1005 1978 6457 8413 26",
	"iban_compact": "TR330006100519786457841326",
	"iban_dashed": "TR33-0006-1005-1978-6457-8413-26",
	"iban_lowercase": "tr330006100519786457841326",
	"card_spaced": "4111 1111 1111 1111",
	"card_dashed": "5500-0000-0000-0004",
	"card_compact": "4111111111111111",
	"phone_international": "+90 532 000 00 01",
	"phone_national": "0532 000 00 02",
	"phone_parenthesis": "(212) 000 00 03",
	"email": "ayse.yilmaz@example.com",
}

# These values look numeric but are not personal data. They must reach the model unchanged.
GOLDEN_KEPT = {
	"order_number": "Order 12345678901234567890",
	"non_luhn_card_like": "4111 1111 1111 1112",
	"short_number": "Invoice 2026-11",
	"amount": "Total 1.250,00 TRY",
}


@contextmanager
def site_config(config, site="tenant.test"):
	with (
		patch.object(frappe, "conf", config),
		patch.object(frappe, "local", SimpleNamespace(conf=config, site=site), create=True),
	):
		yield


def endpoints(setting):
	# frappe.conf is unbound without a site, so replace it with a plain dict.
	return patch.object(frappe, "conf", {"model_gateway_endpoints": setting})


def external_conf():
	return endpoints({EXTERNAL: "external"})


def masked_route():
	return SimpleNamespace(name="golden-route", data_policy="masked")


def outbound(request, route=None):
	with external_conf():
		return policy.outbound(EXTERNAL, "", route, request)


def message_request(content, tools=(), schema=None):
	return policy.parse([{"role": "user", "content": content}], list(tools), schema, 32)


class TestGoldenMasking(unittest.TestCase):
	def test_disabled_team_returns_a_data_policy_denial(self):
		db = Mock()
		db.get_single_value.return_value = 1
		with (
			patch.object(frappe, "conf", {}),
			patch.object(frappe, "db", db, create=True),
			self.assertRaises(policy.Denied) as failure,
		):
			policy.require_team_ai()
		self.assertEqual((failure.exception.status, failure.exception.code), (403, "data_policy_denied"))

	def test_two_sites_of_one_team_share_the_admin_choice(self):
		url = "redis://agent.example.test/3"
		records = {}
		with patch.object(policy, "connect_agent_database") as connect:
			database = connect.return_value.__enter__.return_value

			database.transaction.side_effect = lambda apply, watched: apply(database)
			database.set.side_effect = records.__setitem__
			database.get.side_effect = records.get

			def settings(team):
				return {"ai_trace_redis_url": url, "keycloak_organization_id": team}

			with site_config(settings("sample-team")):
				policy.update_team_decision("disable-token", "reserve")
			with site_config(settings("sample-team")):
				policy.update_team_decision("disable-token", "1")
				self.assertTrue(policy.team_ai_disabled())
			with site_config(settings("other-team")):
				self.assertTrue(policy.team_ai_disabled())
				policy.update_team_decision("fixture-token", "reserve")
				policy.update_team_decision("fixture-token", "0")
			with site_config(settings("sample-team")):
				self.assertTrue(policy.team_ai_disabled())
				policy.update_team_decision("fixture-token", "reserve")
				policy.update_team_decision("fixture-token", "0")
				self.assertFalse(policy.team_ai_disabled())

	def test_overlapping_disable_and_enable_keep_each_site_reserved(self):
		config = {"keycloak_organization_id": "sample", "ai_trace_redis_url": "redis://agent.test"}
		key = "ai-team:sample:disabled"
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings_type = runpy.run_module(module)["PLTAITeamSettings"]

		def reserve(decision):
			db = Mock()
			row = {"modified": "site-version", "disable_ai": decision}
			db.get_singles_dict.return_value = row
			db.get_value.return_value = None
			with site_config(dict(config), site=f"site-{decision}"), patch.object(frappe, "db", db, create=True):
				settings = settings_type()
				settings.modified = row["modified"]
				settings.disable_ai = decision
				settings.on_update()
				db.before_commit.add.call_args.args[0]()
			return db

		def finish(db, action):
			with site_config(dict(config)), patch.object(frappe, "db", db, create=True):
				callback = db.after_rollback if action == "rollback" else db.after_commit
				callback.add.call_args.args[0]()

		for first, second in (("disable", "enable"), ("enable", "disable")):
			for disable in ("1", "rollback"):
				for enable in ("0", "rollback"):
					actions = {"disable": disable, "enable": enable}
					records = {key: "0"}
					with (
						self.subTest(first=first, disable=disable, enable=enable),
						patch.object(policy, "connect_agent_database") as connect,
					):
						db = connect.return_value.__enter__.return_value
						db.get.side_effect = records.get
						db.set.side_effect = records.__setitem__
						db.transaction.side_effect = lambda apply, watched: apply(db)
						sites = {"disable": reserve("1"), "enable": reserve("0")}
						finish(sites[first], actions[first])
						with site_config(config), self.assertRaises(policy.Denied):
							policy.require_team_ai()
						finish(sites[second], actions[second])
						disabled = disable == "1" and (enable == "rollback" or second == "disable")
						with site_config(config):
							self.assertEqual(policy.team_ai_disabled(), disabled)

	def test_organization_without_shared_backend_denies_use_and_save(self):
		for config in ({}, {"ai_trace_redis_url": ""}, {"ai_trace_redis_url": "  "}):
			with (
				self.subTest(config=config),
				site_config({"keycloak_organization_id": "sample-team", **config}),
				patch.object(frappe, "db", Mock(), create=True),
				patch.object(policy, "connect_agent_database") as connect,
			):
				with self.assertRaises(policy.Denied):
					policy.require_team_ai()
				with self.assertRaises(policy.Denied):
					policy.update_team_decision("disable-token", "reserve")
				connect.assert_not_called()

	def test_save_requires_shared_publication_before_local_commit(self):
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings = runpy.run_module(module)["PLTAITeamSettings"]()
		settings.disable_ai = 1
		settings.modified = "test-version"
		pending = []
		db = Mock()
		db.get_singles_dict.return_value = {"disable_ai": "1", "modified": settings.modified}
		db.before_commit.add.side_effect = pending.append
		with (
			patch.object(frappe, "db", db, create=True),
			patch.object(policy, "update_team_decision") as publish,
		):
			settings.on_update()
			self.assertEqual(len(pending), 1)
			publish.side_effect = policy.Denied(503, "endpoint_unavailable")
			with self.assertRaises(policy.Denied):
				pending.pop()()
			self.assertEqual(publish.call_args.args[1], "reserve")
		db.after_commit.add.assert_not_called()

	def test_rolled_back_disable_is_not_published(self):
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings = runpy.run_module(module)["PLTAITeamSettings"]()
		settings.disable_ai = 1
		settings.modified = "test-version"
		db = Mock()
		with (
			patch.object(frappe, "db", db, create=True),
			patch.object(policy, "update_team_decision") as publish,
		):
			settings.on_update()
			publish_on_commit = db.before_commit.add.call_args.args[0]
			# A savepoint rollback restores the earlier enabled row, then the outer work commits.
			for row in (
				{"disable_ai": "0", "modified": "previous-version"},
				{"disable_ai": "0", "modified": settings.modified},
				{"disable_ai": "1", "modified": "previous-version"},
			):
				with self.subTest(row=row):
					db.get_singles_dict.return_value = row
					publish_on_commit()
					publish.assert_not_called()
			db.get_singles_dict.return_value = {"disable_ai": "1", "modified": settings.modified}
			publish_on_commit()
			self.assertEqual(publish.call_args.args[1], "reserve")

	def test_rollout_seeds_an_absent_decision_without_replacing_a_disable(self):
		from platform_core.model_gateway.patches import seed_team_ai_decision

		config = {"ai_trace_redis_url": "redis://agent.example.test/3", "keycloak_organization_id": "sample"}
		key = "ai-team:sample:disabled"
		for stored, local, expected in (
			(None, 0, False),
			(None, 1, True),
			("1", 0, True),
			("pending-enable", 0, True),
			(None, None, False),
			("0", 1, False),
		):
			records = {} if stored is None else {key: stored}
			db = Mock()
			db.get_single_value.return_value = local

			def write(name, decision, nx=False):
				if nx and name in records:
					return None
				records[name] = decision
				return True

			with (
				self.subTest(stored=stored, local=local),
				site_config(config),
				patch.object(frappe, "db", db, create=True),
				patch.object(policy, "connect_agent_database") as connect,
			):
				database = connect.return_value.__enter__.return_value
				database.get.side_effect = records.get
				database.set.side_effect = write
				# Only an explicit enable permits access before the deployment step.
				self.assertEqual(policy.team_ai_disabled(), stored != "0")
				seed_team_ai_decision.execute()
				self.assertEqual(policy.team_ai_disabled(), expected)
				seed_team_ai_decision.execute()
				self.assertEqual(policy.team_ai_disabled(), expected)
				if stored is not None:
					self.assertEqual(records[key], stored)

	def test_rollout_fails_loudly_and_runtime_stays_closed_when_backend_fails(self):
		from platform_core.model_gateway.patches import seed_team_ai_decision

		config = {"ai_trace_redis_url": "redis://user:secret@agent.example.test/3", "keycloak_organization_id": "sample"}
		db = Mock()
		db.get_single_value.return_value = 0
		with (
			site_config(config),
			patch.object(frappe, "db", db, create=True),
			patch.object(policy, "connect_agent_database") as connect,
		):
			database = connect.return_value.__enter__.return_value
			database.set.side_effect = OSError("redis://user:secret@agent.example.test/3 offline")
			database.get.side_effect = OSError("offline")
			with self.assertRaises(RuntimeError) as failure:
				seed_team_ai_decision.execute()
			self.assertNotIn("secret", str(failure.exception))
			self.assertIsNone(failure.exception.__cause__)
			self.assertTrue(policy.team_ai_disabled())

	def test_rollout_skips_sites_without_a_shared_decision(self):
		from platform_core.model_gateway.patches import seed_team_ai_decision

		for config in ({}, {"keycloak_organization_id": "sample"}, {"ai_trace_redis_url": "redis://agent.test"}):
			with (
				self.subTest(config=config),
				site_config(config),
				patch.object(frappe, "db", Mock(), create=True),
				patch.object(policy, "connect_agent_database") as connect,
			):
				seed_team_ai_decision.execute()
				connect.assert_not_called()

	def test_rollout_runs_after_the_settings_doctype_exists(self):
		from pathlib import Path

		patches = (Path(__file__).resolve().parents[2] / "patches.txt").read_text(encoding="utf-8")
		post_sync = patches.split("[post_model_sync]", 1)[1].splitlines()
		self.assertIn("platform_core.model_gateway.patches.seed_team_ai_decision", post_sync)

	def test_outer_rollback_preserves_last_committed_team_decision(self):
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings = runpy.run_module(module)["PLTAITeamSettings"]()
		config = {"keycloak_organization_id": "sample", "ai_trace_redis_url": "redis://agent.test"}
		key = "ai-team:sample:disabled"
		for decision in ("0", "1"):
			for later_disable in (False, True):
				db = Mock()
				db.get_value.return_value = None
				settings.disable_ai = decision
				settings.modified = "test-version"
				db.get_singles_dict.return_value = {"disable_ai": decision, "modified": settings.modified}
				records = {key: "0"}
				with (
					self.subTest(decision=decision, later_disable=later_disable),
					site_config(config),
					patch.object(frappe, "db", db, create=True),
					patch.object(policy, "connect_agent_database") as connect,
				):
					database = connect.return_value.__enter__.return_value
					database.get.side_effect = records.get
					database.set.side_effect = records.__setitem__
					database.transaction.side_effect = lambda apply, watched: apply(database)
					settings.on_update()
					db.before_commit.add.call_args.args[0]()
					self.assertTrue(policy.team_ai_disabled())
					if later_disable:
						other_db = Mock()
						other_db.get_value.return_value = None
						other_db.get_singles_dict.return_value = {"disable_ai": "1", "modified": "other-version"}
						with site_config(dict(config), site="other.test"), patch.object(frappe, "db", other_db):
							other_settings = type(settings)()
							other_settings.disable_ai = "1"
							other_settings.modified = "other-version"
							other_settings.on_update()
							other_db.before_commit.add.call_args.args[0]()
							other_db.after_commit.add.call_args.args[0]()
					db.after_rollback.add.call_args.args[0]()
					self.assertEqual(policy.team_ai_disabled(), later_disable)

	def test_enable_is_reserved_until_commit_and_superseded_by_disable(self):
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings = runpy.run_module(module)["PLTAITeamSettings"]()
		settings.disable_ai = 0
		settings.modified = "test-version"
		config = {"keycloak_organization_id": "sample", "ai_trace_redis_url": "redis://agent.test"}
		db = Mock()
		receipts = {}
		db.get_value.side_effect = lambda doctype, filters, field, **kwargs: receipts.get(filters["defkey"])
		db.set_default.side_effect = lambda key, value, parent: receipts.update({key: value})
		db.get_singles_dict.return_value = {"disable_ai": "0", "modified": settings.modified}
		state = {}
		with (
			site_config(config),
			patch.object(frappe, "db", db, create=True),
			patch.object(policy, "connect_agent_database") as connect,
		):
			redis = connect.return_value.__enter__.return_value

			def apply_transaction(apply, watched):
				apply(redis)

			redis.transaction.side_effect = apply_transaction
			redis.set.side_effect = state.__setitem__
			redis.get.side_effect = state.get
			settings.on_update()
			db.before_commit.add.call_args.args[0]()
			self.assertTrue(policy.team_ai_disabled())
			finish = db.after_commit.add.call_args.args[0]
			policy.update_team_decision("disable-token", "reserve")
			policy.update_team_decision("disable-token", "1")
			finish()
			self.assertTrue(policy.team_ai_disabled())
			# A savepoint rollback must not register a publication for a discarded save.
			db.after_commit.add.reset_mock()
			db.get_singles_dict.return_value["modified"] = "previous-version"
			settings.on_update()
			db.before_commit.add.call_args.args[0]()
			db.after_commit.add.assert_not_called()

			db.get_singles_dict.return_value["modified"] = settings.modified
			settings.on_update()
			db.before_commit.add.call_args.args[0]()
			redis.transaction.side_effect = OSError("offline")
			with self.assertRaises(policy.Denied):
				db.after_commit.add.call_args.args[0]()
			self.assertTrue(policy.team_ai_disabled())

			# Repeating the authorized save recovers from a failed publication.
			redis.transaction.side_effect = apply_transaction
			policy.update_team_decision("other-site", "reserve")
			settings.on_update()
			db.before_commit.add.call_args.args[0]()
			db.after_commit.add.call_args.args[0]()
			self.assertTrue(policy.team_ai_disabled())
			policy.update_team_decision("other-site", "rollback")
			self.assertFalse(policy.team_ai_disabled())

	def test_retry_after_worker_exit_reconciles_only_its_site(self):
		module = "platform_core.model_gateway.doctype.plt_ai_team_settings.plt_ai_team_settings"
		with patch.dict(sys.modules, {"frappe.model.document": SimpleNamespace(Document=object)}):
			settings_type = runpy.run_module(module)["PLTAITeamSettings"]
		config = {"keycloak_organization_id": "sample", "ai_trace_redis_url": "redis://agent.test"}
		records = {"ai-team:sample:disabled": "0"}

		def save(site, decision, receipt=None):
			db = Mock()
			db.get_value.return_value = receipt
			db.get_singles_dict.return_value = {"disable_ai": decision, "modified": "version"}
			with site_config(config, site), patch.object(frappe, "db", db, create=True):
				settings = settings_type()
				settings.disable_ai, settings.modified = decision, "version"
				settings.on_update()
				db.before_commit.add.call_args.args[0]()
			return db

		with site_config(config), patch.object(policy, "connect_agent_database") as connect:
			database = connect.return_value.__enter__.return_value
			database.get.side_effect = records.get
			database.set.side_effect = records.__setitem__
			database.transaction.side_effect = lambda apply, watched: apply(database)
			# The disable committed locally but its after_commit callback never ran.
			committed = save("tenant.test", "1")
			receipt = committed.set_default.call_args.args[1]
			# This save lost its worker before committing its tenant receipt.
			save("tenant.test", "0", receipt)
			other = save("other.test", "0")
			retry = save("tenant.test", "0", receipt)
			retry.after_rollback.add.call_args.args[0]()
			other.after_rollback.add.call_args.args[0]()
			self.assertEqual(records["ai-team:sample:disabled"], "1")
			# Repeat with a live reservation on a sibling site and a successful retry.
			save("tenant.test", "1", receipt)
			other = save("other.test", "1")
			# Even a copied tenant receipt cannot finalize the other site's live save.
			foreign_receipt = other.set_default.call_args.args[1]
			retry = save("tenant.test", "0", foreign_receipt)
			retry.after_commit.add.call_args.args[0]()
			self.assertTrue(policy.team_ai_disabled())
			other.after_rollback.add.call_args.args[0]()
			self.assertFalse(policy.team_ai_disabled())

	def test_failed_disable_can_be_retried_after_backend_recovery(self):
		config = {
			"ai_trace_redis_url": "redis://agent.example.test/3",
			"keycloak_organization_id": "sample-team",
		}
		with site_config(config), patch.object(policy, "connect_agent_database") as connect:
			database = connect.return_value.__enter__.return_value
			database.get.return_value = "0"
			self.assertFalse(policy.team_ai_disabled())
			database.get.side_effect = OSError("offline")
			database.transaction.side_effect = OSError("offline")
			self.assertTrue(policy.team_ai_disabled())
			with self.assertRaises(policy.Denied):
				policy.update_team_decision("disable-token", "reserve")
			database.get.side_effect = None
			database.transaction.side_effect = lambda apply, watched: apply(database)

			def recover(key, decision):
				self.assertEqual(key, "ai-team:sample-team:disabled")
				database.get.return_value = decision

			database.set.side_effect = recover
			policy.update_team_decision("disable-token", "reserve")
			policy.update_team_decision("disable-token", "1")
			self.assertTrue(policy.team_ai_disabled())

	def test_each_sensitive_class_is_masked_in_messages(self):
		for label, raw in GOLDEN_SENSITIVE.items():
			with self.subTest(label=label):
				sent = outbound(message_request(f"Customer value: {raw}.")).messages[0]["content"]
				self.assertEqual(sent, f"Customer value: {REDACTED}.")

	def test_gateway_masks_text_with_the_shared_dictionary(self):
		# SA-36: the gateway and the AI tools read one dictionary. The gateway keeps no copy.
		self.assertIs(policy.mask_text, masking.mask_text)

	def test_values_that_are_not_personal_data_are_kept(self):
		for label, text in GOLDEN_KEPT.items():
			with self.subTest(label=label):
				sent = outbound(message_request(text)).messages[0]["content"]
				self.assertEqual(sent, text)

	def test_mixed_message_masks_every_value_and_keeps_the_rest(self):
		text = " | ".join((*GOLDEN_SENSITIVE.values(), *GOLDEN_KEPT.values()))
		sent = outbound(message_request(text)).messages[0]["content"]
		self.assertEqual(sent.count(REDACTED), len(GOLDEN_SENSITIVE))
		for raw in GOLDEN_SENSITIVE.values():
			self.assertNotIn(raw, sent)
		for kept in GOLDEN_KEPT.values():
			self.assertIn(kept, sent)

	def test_every_message_role_is_masked(self):
		raw = GOLDEN_SENSITIVE["tckn"]
		messages = [{"role": role, "content": raw} for role in ("system", "user", "assistant")]
		sent = outbound(policy.parse(messages, [], None, 32))
		self.assertEqual([sent_message["content"] for sent_message in sent.messages], [REDACTED] * 3)

	def test_tool_definitions_and_schema_are_masked(self):
		raw = GOLDEN_SENSITIVE["email"]
		tool = {
			"name": "lookup_customer",
			"description": f"Example: {raw}",
			"parameters": {"type": "object", "examples": [raw, {"note": raw}]},
		}
		schema = {"type": "object", "description": raw}
		sent = outbound(message_request("Hello", [tool], schema))
		wire = json.dumps([sent.tools, sent.schema])
		self.assertNotIn(raw, wire)
		self.assertEqual(wire.count(REDACTED), 4)

	def test_schema_examples_mask_personal_values_by_field_class(self):
		raw = "PASSPORT-FIXTURE"
		schema = {
			"type": "object",
			"properties": {"passport_number": {"type": "string", "examples": [raw]}},
			"examples": [{"passport_number": raw, "title": "sample", "properties": {"passport_number": raw}}],
		}
		sent = outbound(message_request("Classify the sample.", schema=schema)).schema
		self.assertEqual(sent["properties"]["passport_number"], {"type": "string", "examples": [REDACTED]})
		self.assertNotIn(raw, json.dumps(sent))
		self.assertEqual(sent["examples"][0]["title"], "sample")

	def test_masked_enum_members_are_unique_in_first_seen_order(self):
		first, second = "first@example.test", "second@example.test"
		schema = {
			"properties": {
				"passport_number": {"enum": [None, "SAMPLE-A", "", "SAMPLE-B"]},
				"choice": {"enum": [False, 0, first, "blue", second, {"x": first}, {"x": second}]},
				"sample": {"const": {"enum": [first, second]}},
			},
		}
		tool = {"name": "lookup", "parameters": schema}
		sent = outbound(message_request("Classify", tools=[tool], schema=schema))
		for definition in (sent.schema, sent.tools[0]["parameters"]):
			fields = definition["properties"]
			self.assertEqual(fields["passport_number"]["enum"], [None, REDACTED, ""])
			self.assertEqual(fields["choice"]["enum"], [False, 0, REDACTED, "blue", {"x": REDACTED}])
			self.assertEqual(fields["sample"]["const"]["enum"], [REDACTED, REDACTED])

	def test_property_dependencies(self):
		names = ["issuing_country", "passport_number"]
		nested = {"properties": {"passport_number": {"const": "PASSPORT-FIXTURE"}}}
		expected_nested = {"properties": {"passport_number": {"const": REDACTED}}}
		for keyword, dependency, expected in (
			("dependentRequired", names, names),
			("dependentSchemas", nested, expected_nested),
			("dependentSchemas", False, False),
			("dependencies", names, names),
			("dependencies", nested, expected_nested),
		):
			schema = {keyword: {"passport_number": dependency}}
			for request in (
				message_request("Classify", schema=schema),
				message_request("Classify", tools=[{"name": "lookup", "parameters": schema}]),
			):
				with self.subTest(keyword=keyword, tool=bool(request.tools), dependency=dependency):
					sent = outbound(request)
					actual = sent.tools[0]["parameters"] if request.tools else sent.schema
					self.assertEqual(actual, {keyword: {"passport_number": expected}})

	def test_unsupported_property_dependencies_are_refused_locally(self):
		for schema in (
			{"dependentRequired": []},
			{"dependentRequired": {"passport_number": ["label", "label"]}},
			{"dependentRequired": {"passport_number": [42]}},
			{"dependentRequired": {"passport_number": [GOLDEN_SENSITIVE["email"]]}},
			{"dependentSchemas": {"passport_number": []}},
			{"dependencies": {"label": "invalid"}},
		):
			for request in (
				message_request("Classify", schema=schema),
				message_request("Classify", tools=[{"name": "lookup", "parameters": schema}]),
			):
				with self.subTest(schema=schema, tool=bool(request.tools)), self.assertRaises(policy.Denied):
					outbound(request)

	def test_sibling_constraints_on_personal_fields_are_refused(self):
		constraint = {"const": "PASSPORT-FIXTURE"}
		for branch in (
			{"patternProperties": {"^passport": constraint}},
			{"additionalProperties": constraint},
			{"unevaluatedProperties": constraint},
		):
			schema = {"properties": {"passport_number": {"type": "string"}}, "allOf": [branch]}
			for request in (
				message_request("Classify", schema=schema),
				message_request("Classify", tools=[{"name": "lookup", "parameters": schema}]),
			):
				with self.subTest(branch=branch, tool=bool(request.tools)), self.assertRaises(policy.Denied):
					outbound(request)

	def test_nonpersonal_maps_keep_primitive_value_types(self):
		maps = (
			{"additionalProperties": {"type": "integer", "minimum": 0}},
			{"patternProperties": {"^count_[a-z]+$": {"type": "integer", "minimum": 0}}},
			{"unevaluatedProperties": {"type": "integer", "minimum": 0}},
			{"additionalProperties": {"type": "integer"}},
			{"patternProperties": {"^count_[a-z]+$": {"type": "integer"}}},
			{"unevaluatedProperties": {"type": ["integer", "null"]}},
			{"additionalProperties": False},
		)
		for branch in maps:
			for nested in (False, True):
				schema = {"type": "object", **branch}
				if nested:
					schema = {
						"type": "object",
						"properties": {"passport_number": {"type": "string"}, "counts": schema},
					}
				for request in (
					message_request("Count", schema=schema),
					message_request("Count", tools=[{"name": "lookup", "parameters": schema}]),
				):
					with self.subTest(branch=branch, nested=nested, tool=bool(request.tools)):
						sent = outbound(request)
						sent = sent.tools[0]["parameters"] if request.tools else sent.schema
						self.assertEqual(sent, schema)

	def test_map_constraints_that_can_carry_literals_are_refused(self):
		for constraint in (
			{"type": "string", "pattern": "^PASSPORT-FIXTURE$"},
			{"type": "string", "enum": ["PASSPORT-FIXTURE"]},
			{"type": "object"},
			{"type": "integer", "description": "PASSPORT-FIXTURE"},
			{"type": "text"},
			{"type": "integer", "minimum": 4840847211},
			{"type": "integer", "minimum": "PASSPORT-FIXTURE"},
		):
			for branch in (
				{"additionalProperties": constraint},
				{"patternProperties": {"^count_[a-z]+$": constraint}},
				{"unevaluatedProperties": constraint},
			):
				schema = {"type": "object", **branch}
				for request in (
					message_request("Count", schema=schema),
					message_request("Count", tools=[{"name": "lookup", "parameters": schema}]),
				):
					with (
						self.subTest(branch=branch, tool=bool(request.tools)),
						self.assertRaises(policy.Denied) as failure,
					):
						outbound(request)
					self.assertEqual(failure.exception.code, "data_policy_denied")

	def test_map_pattern_cannot_carry_a_personal_literal(self):
		schema = {"patternProperties": {"^PASSPORT-FIXTURE$": {"type": "integer"}}}
		for request in (
			message_request("Count", schema=schema),
			message_request("Count", tools=[{"name": "lookup", "parameters": schema}]),
		):
			with self.subTest(tool=bool(request.tools)), self.assertRaises(policy.Denied) as failure:
				outbound(request)
			self.assertEqual(failure.exception.code, "data_policy_denied")

	def test_reference_to_personal_constraint_is_refused(self):
		schema = {
			"properties": {"passport_number": {"anyOf": [{"$ref": "#/$defs/identifier"}]}},
			"$defs": {"identifier": {"pattern": "^PASSPORT-FIXTURE$"}},
		}
		for request in (
			message_request("Classify", schema=schema),
			message_request("Classify", tools=[{"name": "lookup", "parameters": schema}]),
		):
			with self.assertRaises(policy.Denied):
				outbound(request)

	def test_personal_data_in_a_key_or_number_is_refused(self):
		cases = {
			"dict_key": message_request("Hello", schema={GOLDEN_SENSITIVE["tckn"]: "x"}),
			"integer": message_request("Hello", schema={"value": int(GOLDEN_SENSITIVE["tckn"])}),
		}
		for label, request in cases.items():
			with self.subTest(label=label):
				with self.assertRaises(policy.Denied) as failure:
					outbound(request)
				self.assertEqual(
					(failure.exception.status, failure.exception.code), (403, "data_policy_denied")
				)

	def test_masking_does_not_change_the_caller_request(self):
		raw = GOLDEN_SENSITIVE["iban"]
		request = message_request(raw)
		outbound(request)
		self.assertEqual(request.messages[0]["content"], raw)

	def test_external_route_without_masked_policy_is_refused(self):
		route = SimpleNamespace(name="golden-route", data_policy="local_only")
		with self.assertRaises(policy.Denied) as failure:
			outbound(message_request("Hello"), route)
		self.assertEqual((failure.exception.status, failure.exception.code), (403, "data_policy_denied"))

	def test_test_call_without_route_is_still_masked(self):
		# test_api dispatches with route=None. It must not bypass masking.
		raw = GOLDEN_SENSITIVE["tckn"]
		self.assertEqual(outbound(message_request(raw), None).messages[0]["content"], REDACTED)

	def test_unknown_endpoint_is_refused_before_any_call(self):
		with endpoints({}):
			with self.assertRaises(policy.Denied) as failure:
				policy.outbound(EXTERNAL, "", masked_route(), message_request("Hello"))
		self.assertEqual((failure.exception.status, failure.exception.code), (503, "endpoint_unavailable"))

	def test_only_deployment_approved_local_endpoint_gets_raw_text(self):
		raw = GOLDEN_SENSITIVE["tckn"]
		local = "http://127.0.0.1:11434"
		setting = {local: {"kind": "local", "addresses": ["127.0.0.1"]}}
		with endpoints(setting):
			sent = policy.outbound(local, "", masked_route(), message_request(raw))
		self.assertEqual(sent.messages[0]["content"], raw)


class _RecordingHandler(BaseHTTPRequestHandler):
	def log_message(self, *args):
		pass

	def do_POST(self):
		raw = self.rfile.read(int(self.headers["Content-Length"]))
		self.server.records.append((self.path, bytes(raw)))
		body = json.dumps(
			{
				"message": {"role": "assistant", "content": "OK"},
				"done": True,
				"prompt_eval_count": 1,
				"eval_count": 1,
			}
		).encode()
		self.send_response(200)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)


@unittest.skipIf(importlib.util.find_spec("requests") is None, "The network record test needs requests")
class TestNetworkRecord(unittest.TestCase):
	"""Send the masked request through the real adapter and inspect the bytes on the wire."""

	def setUp(self):
		self.server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordingHandler)
		self.server.records = []
		self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
		self.thread.start()
		self.addCleanup(self.thread.join, 5)
		self.addCleanup(self.server.server_close)
		self.addCleanup(self.server.shutdown)

	def test_wire_payload_has_no_raw_personal_value(self):
		from platform_core.model_gateway import adapters

		text = " | ".join((*GOLDEN_SENSITIVE.values(), *GOLDEN_KEPT.values()))
		schema = {
			"type": "object",
			"properties": {
				"passport_number": {
					"type": "string",
					"title": "Passport PASSPORT-FIXTURE",
					"description": "Classify PASSPORT-FIXTURE",
					"$comment": "Sample PASSPORT-FIXTURE",
					"pattern": "^PASSPORT-FIXTURE$",
					"format": "PASSPORT-FIXTURE",
					"patternProperties": {"^PASSPORT-FIXTURE$": {}},
					"minimum": 48271,
					"anyOf": [{"pattern": "^PASSPORT-FIXTURE$"}],
				},
				"category": {"type": "string", "pattern": "^[A-Z]+$"},
			},
			"examples": [{"passport_number": "PASSPORT-FIXTURE"}],
		}
		tool = {
			"name": "lookup_customer",
			"description": f"Example: {GOLDEN_SENSITIVE['email']}",
			"parameters": schema,
		}
		sent = outbound(message_request(text, [tool], schema), masked_route())
		# The recording server stands in for the external provider. The adapter must
		# reach it over plain HTTP, so it is declared as a pinned local address here.
		adapters.complete(
			adapters.Endpoint(
				"golden-api",
				"ollama",
				f"http://127.0.0.1:{self.server.server_port}",
				kind="local",
				addresses=("127.0.0.1",),
			),
			"golden-model",
			sent.messages,
			sent.limit,
			tools=sent.tools,
			schema=sent.schema,
		)
		self.assertEqual(len(self.server.records), 1)
		path, raw = self.server.records[0]
		self.assertEqual(path, "/api/chat")
		wire = raw.decode()
		for label, sensitive in GOLDEN_SENSITIVE.items():
			with self.subTest(label=label):
				self.assertNotIn(sensitive, wire)
				self.assertNotIn(json.dumps(sensitive)[1:-1], wire)
		self.assertNotIn("PASSPORT-FIXTURE", wire)
		payload = json.loads(raw)
		for definition in (payload["format"], payload["tools"][0]["function"]["parameters"]):
			self.assertEqual(
				definition["properties"]["passport_number"],
				{"type": "string", "title": REDACTED, "description": REDACTED, "$comment": REDACTED},
			)
			self.assertEqual(definition["properties"]["category"], schema["properties"]["category"])
		self.assertEqual(wire.count(REDACTED), len(GOLDEN_SENSITIVE) + 9)
		for kept in GOLDEN_KEPT.values():
			self.assertIn(kept, wire)


if __name__ == "__main__":
	unittest.main()
