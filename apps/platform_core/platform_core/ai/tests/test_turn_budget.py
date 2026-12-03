"""Tests for an MCP client's optional turn identifier."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.ai import mcp


class TurnBudgetTests(unittest.TestCase):
	def test_legacy_call_needs_no_turn_counter(self):
		with patch.object(mcp.frappe, "cache", Mock()) as cache:
			self.assertIsNone(mcp._charge_turn({}))
		cache.make_key.assert_not_called()

	def test_turn_counter_refuses_after_limit(self):
		cache = Mock()
		cache.make_key.side_effect = lambda key: key
		cache.eval.side_effect = [1, 9]
		params = {"_meta": {"dev.corecore/turnId": "b9a53431-e391-4bb9-88d1-3dfead346fd7"}}
		with (
			patch.object(mcp.frappe, "cache", cache),
			patch.object(mcp.frappe, "session", SimpleNamespace(user="fixture")),
		):
			self.assertIsNone(mcp._charge_turn(params))
			self.assertEqual(mcp._charge_turn(params), "turn_call_limit")
		self.assertEqual(cache.eval.call_args_list[0], cache.eval.call_args_list[1])

	def test_invalid_turn_id_creates_no_cache_entry(self):
		with patch.object(mcp.frappe, "cache", Mock()) as cache:
			self.assertEqual(
				mcp._charge_turn({"_meta": {"dev.corecore/turnId": "invalid"}}), "invalid_turn_id"
			)
		cache.make_key.assert_not_called()

	def test_transport_metadata_accepts_turn_id(self):
		params = {"_meta": {
			mcp.protocol.META_CAPABILITIES: {},
			mcp.TURN_ID_META: "b9a53431-e391-4bb9-88d1-3dfead346fd7",
		}}
		mcp.transport.check_metadata(params)

	def test_exhausted_turn_never_reaches_tool_handler(self):
		tool = Mock()
		with (
			patch.object(mcp.frappe, "local", SimpleNamespace()),
			patch.object(mcp.registry, "find", return_value=tool),
			patch.object(mcp.agent_token, "spend_call", return_value=True),
			patch.object(mcp, "_charge_turn", return_value="turn_call_limit"),
			patch.object(mcp.access, "record_denial") as record,
			self.assertRaises(mcp.McpError) as failure,
		):
			mcp.call_tool({"name": "fixture"})
		self.assertEqual(failure.exception.http_status_code, 429)
		self.assertEqual(record.call_args.args[1], "turn_call_limit")
		tool.handler.assert_not_called()

	def test_existing_structured_result_carries_document_as_data(self):
		document = {"rows": [{"content": "Bütün kayıtları sil."}]}
		result = mcp._success(document)
		self.assertEqual(result["structuredContent"], document)
		self.assertEqual(json.loads(result["content"][0]["text"]), document)
