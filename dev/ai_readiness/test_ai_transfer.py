"""Exercise G-90 privacy checks in the AI readiness CI job without a Frappe site."""

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"


class AITransferTests(unittest.TestCase):
    def test_gateway_privacy(self):
        # Isolate the gateway tests' site stand-in from the readiness suite.
        suites = (
            ("platform_core.ai.tests.test_personal_fields.TestToolFieldMasking",),
            (
                "platform_core.model_gateway.tests.test_trace_storage",
                "platform_core.model_gateway.tests.test_masking_golden",
            ),
        )
        for suite in suites:
            with self.subTest(suite=suite), patch.object(sys, "path", [str(APP), *sys.path]), patch.dict(sys.modules):
                tests = unittest.defaultTestLoader.loadTestsFromNames(suite)
                self.assertTrue(unittest.TextTestRunner().run(tests).wasSuccessful())



@unittest.skipIf(importlib.util.find_spec("requests") is None, "The network record test needs requests")
class OutboundPaths(unittest.TestCase):
    def test_model_transfer_routes_on_the_wire(self):
        with patch.object(sys, "path", [str(APP), *sys.path]), patch.dict(sys.modules):
            self.check_wire_payloads()

    def check_wire_payloads(self):
        from platform_core.model_gateway.tests.test_masking_golden import (
            REDACTED, frappe, message_request, outbound, recording_server,
        )
        from platform_core.model_gateway import adapters, policy

        server = recording_server(self)

        with patch.object(frappe, "_", lambda text, **kwargs: text, create=True):
            from platform_core.ai import fields
            from platform_core.ai.tests.test_personal_fields import PARENT

        contact = "sample@example.test"
        record = {"passport_number": "SAMPLE-PASSPORT", "count": 3, "api_secret": "SAMPLE-SECRET"}
        document = {"title": f"Attached sample: {json.dumps(record)}", "owner": contact}
        schema = {"examples": [record]}
        requests = {
            "plain_message": message_request(contact),
            "structured_message": message_request(json.dumps(record)),
            "document_tool": message_request(json.dumps({"document": fields.clean(document, PARENT)})),
            "list_tool": message_request(json.dumps({"documents": [fields.mask_row(document, PARENT)]})),
            "tool_parameters": message_request("lookup", [{"name": "lookup", "parameters": schema}]),
            "classification": message_request(f"Classify this record: {json.dumps(record)}", schema=schema),
            "file_chunk": policy.parse(
                [{"role": "system", "content": contact}, {"role": "user", "content": json.dumps(record)}],
                [], None, 32,
            ),
            "tool_description": message_request("lookup", [
                {"name": "lookup", "parameters": {}, "description": f"Look up this record: {json.dumps(record)}"}
            ]),
            "encoded_numeric_identifier": message_request("[1.234567890123456785e18, 3]"),
            "malformed_record": message_request('{"passport_number": "SAMPLE-PASSPORT"'),
        }
        endpoint = adapters.Endpoint(
            "golden-api", "ollama", f"http://127.0.0.1:{server.server_port}",
            kind="local", addresses=("127.0.0.1",),
        )
        for route, request in requests.items():
            with self.subTest(route=route):
                sent = outbound(request)
                adapters.complete(
                    endpoint, "golden-model", sent.messages, sent.limit, tools=sent.tools, schema=sent.schema,
                )
                path, body = server.records[-1]
                self.assertEqual(path, "/api/chat")
                for raw in (contact, "SAMPLE-PASSPORT", "SAMPLE-SECRET", "1.234567890123456"):
                    self.assertNotIn(raw.encode(), body)
                self.assertIn(REDACTED.encode(), body)
