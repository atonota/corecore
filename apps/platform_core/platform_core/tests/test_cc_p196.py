# SPDX-License-Identifier: MIT
"""CC-P196: the tenant site keeps the edge's request id and passes it on.

The edge writes a new `X-Request-Id` on every request (deploy/tests/test_cc_p196.py).
The tenant site must:

- keep the id from the `before_request` hook that hooks.py registers;
- add it to its log lines, to error tracking and to the "Error Log" record;
- send the same header to identity-sync and Press;
- ignore an id that has anything other than letters, digits and hyphens.

The calls go through the product functions. identity-sync and Press are a local HTTP server or
a recorded `requests.post` stand-in. No live service is called.

Run from apps/platform_core with a Python that has Frappe 16:
    python -m unittest platform_core.tests.test_cc_p196
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import logging
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
HOOKS = APP / "hooks.py"
HOOK = "platform_core.observability.request_id.remember_request_id"
ERROR_LOG_CLASS = "platform_core.observability.request_id.RequestIdErrorLog"
EDGE_ID = "6f1c2b9e-4d3a-4e5f-8a7b-0c1d2e3f4a5b"
# A made-up Press key for the recorded stand-in. It is built, so no literal looks like a secret.
PRESS_KEY = f"made-up-{EDGE_ID[:8]}"
BAD_IDS = [
	"",
	"abc def",
	"abc\r\nX-Injected: 1",
	"abc;rm",
	"abc_def",
	"istek-kimliği",
	"%s%s",
	"a" * 129,
]

HAS_FRAPPE = (
	importlib.util.find_spec("frappe") is not None and importlib.util.find_spec("werkzeug") is not None
)


def _hooks_value(name: str):
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(t, ast.Name) and t.id == name for t in node.targets
		):
			return node.value
	raise AssertionError(f"hooks.py has no {name}")


def _resolve(path: str):
	module_name, _dot, attribute = path.rpartition(".")
	return getattr(importlib.import_module(module_name), attribute)


def _call_hook(path: str, *args):
	return _resolve(path)(*args)


class _StoredErrorLog:
	"""Stands in for Frappe's "Error Log" controller: a record built from its fields."""

	def __init__(self, fields: dict):
		self.metadata = None
		self.__dict__.update(fields)

	def get(self, key):
		return self.__dict__.get(key)


def _error_log_class():
	"""The "Error Log" class as Frappe builds it: the extension from hooks.py comes first."""
	return type("ExtendedErrorLog", (_resolve(ERROR_LOG_CLASS), _StoredErrorLog), {})


class _Recorder(BaseHTTPRequestHandler):
	"""A stand-in for identity-sync and Press. It keeps the headers of each request."""

	seen: ClassVar[list[dict[str, str]]] = []
	reply = b'{"message": {"ok": 1}}'

	def do_POST(self):
		self.rfile.read(int(self.headers.get("Content-Length") or 0))
		type(self).seen.append(dict(self.headers.items()))
		self.send_response(200)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(self.reply)))
		self.end_headers()
		self.wfile.write(self.reply)

	def log_message(self, *_args):
		pass


@unittest.skipUnless(HAS_FRAPPE, "Frappe 16 is not installed in this Python")
class RequestIdTest(unittest.TestCase):
	def setUp(self):
		import frappe
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		self.frappe = frappe
		self.Request = Request
		self.EnvironBuilder = EnvironBuilder
		self.request_id = importlib.import_module("platform_core.observability.request_id")
		self.addCleanup(logging.setLogRecordFactory, logging.getLogRecordFactory())
		self.addCleanup(self._forget)
		# The error tracker is a stand-in. It keeps the processors the site registers.
		self.processors: list = []
		fake_sentry = types.ModuleType("sentry_sdk")
		fake_scope = types.ModuleType("sentry_sdk.scope")
		fake_scope.add_global_event_processor = self.processors.append
		fake_sentry.scope = fake_scope
		for patcher in (
			patch.dict(sys.modules, {"sentry_sdk": fake_sentry, "sentry_sdk.scope": fake_scope}),
			patch.object(self.request_id, "_error_tracking_installed", False),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def send_error_event(self) -> dict:
		"""The tracker sends an error event from the current thread. Return its tags."""
		event = {"tags": {"site": "alpha.example.test"}}
		for processor in self.processors:
			event = processor(event, {})
		return event["tags"]

	def _forget(self):
		if hasattr(self.frappe.local, "edge_request_id"):
			del self.frappe.local.edge_request_id

	def open_request(self, header: str | None):
		"""Frappe received a request. The hook from hooks.py runs, as Frappe runs it."""
		headers = {} if header is None else {"X-Request-Id": header}
		if "\n" in (header or ""):
			# Werkzeug refuses to build such a request, so the raw header table stands in for it.
			request = SimpleNamespace(headers=headers)
		else:
			request = self.Request(
				self.EnvironBuilder(path="/api/method/ping", headers=headers).get_environ()
			)
		with patch.object(self.frappe, "request", request, create=True):
			_call_hook(HOOK)

	def log_line(self, message: str, *args) -> str:
		"""Write one line the way a Frappe module logger does and return the text it wrote."""
		stream = io.StringIO()
		capture = logging.StreamHandler(stream)
		capture.setFormatter(logging.Formatter("%(levelname)s login_reads %(message)s"))
		logger = logging.getLogger("cc-p196-login_reads")
		logger.propagate = False
		logger.handlers = [capture]
		logger.setLevel(logging.INFO)
		logger.warning(message, *args)
		return stream.getvalue()

	# --- the hook is registered where Frappe calls it ---

	def test_hooks_register_the_request_and_error_log_hooks(self):
		before_request = ast.literal_eval(_hooks_value("before_request"))
		self.assertEqual(before_request.count(HOOK), 1)
		# The id is kept before the sign-in and session hooks, which may log or refuse.
		self.assertLess(
			before_request.index(HOOK),
			before_request.index("platform_core.identity.login_policy.before_request"),
		)
		extensions = _hooks_value("extend_doctype_class")
		classes = {
			ast.literal_eval(key): ast.literal_eval(classes_node)
			for key, classes_node in zip(extensions.keys, extensions.values, strict=True)
			if isinstance(key, ast.Constant) and key.value == "Error Log"
		}
		self.assertEqual(classes, {"Error Log": [ERROR_LOG_CLASS]})

	# --- CC-P196: the site writes the id to its log and its error records ---

	def test_edge_id_reaches_log_lines_error_tracking_and_error_log(self):
		self.open_request(EDGE_ID)

		line = self.log_line(
			"identity-sync read failed: endpoint=%s outcome=%s", "/v1/login-providers", "timeout"
		)
		self.assertIn(
			f"identity-sync read failed: endpoint=/v1/login-providers outcome=timeout x-request-id={EDGE_ID}",
			line,
		)
		self.assertEqual(self.send_error_event(), {"site": "alpha.example.test", "X-Request-Id": EDGE_ID})
		error_log = _error_log_class()(
			{"metadata": json.dumps({"type": "http_request", "path": "/api/method/ping"})}
		)
		self.assertEqual(
			json.loads(error_log.metadata),
			{"type": "http_request", "path": "/api/method/ping", "x-request-id": EDGE_ID},
		)

	def test_a_later_request_does_not_get_the_tag_of_an_earlier_one(self):
		# The tracker's scope lives as long as the worker thread. Request B must not show A's id.
		self.open_request(EDGE_ID)
		self.assertEqual(self.send_error_event()["X-Request-Id"], EDGE_ID)
		self._forget()
		# Request B fails before its own hook runs, so the site has no id for it.
		self.assertEqual(self.send_error_event(), {"site": "alpha.example.test"})
		self.open_request(None)
		self.assertEqual(self.send_error_event(), {"site": "alpha.example.test"})
		self.assertEqual(len(self.processors), 1)

	def test_error_log_written_later_by_a_job_keeps_the_request_id(self):
		# A server error stores its record in the queue and a background job inserts it later.
		self.open_request(EDGE_ID)
		built_in_request = _error_log_class()({"metadata": json.dumps({"type": "http_request"})})
		stored = {**vars(built_in_request), "creation": "2026-12-26 10:00:00"}
		self._forget()
		inserted_by_job = _error_log_class()(stored)
		self.assertEqual(
			json.loads(inserted_by_job.metadata), {"type": "http_request", "x-request-id": EDGE_ID}
		)

	def test_an_error_log_read_from_the_database_is_not_changed(self):
		self.open_request(EDGE_ID)
		old = json.dumps({"type": "background_job"})
		self.assertEqual(
			_error_log_class()({"metadata": old, "creation": "2026-12-01 09:00:00"}).metadata, old
		)

	def test_error_tracking_tag_name_matches_the_monitoring_settings(self):
		settings = json.loads((APP.parents[2] / "deploy" / "monitoring" / "error-tracking.json").read_text())
		self.assertIn(self.request_id.ERROR_TRACKING_TAG, settings["shared_tags"])

	def test_an_id_with_other_characters_is_ignored(self):
		for bad in BAD_IDS:
			with self.subTest(value=bad):
				self.open_request(bad)
				self.assertIsNone(self.request_id.current_request_id())
				self.assertEqual(self.request_id.outbound_headers(), {})
				self.assertNotIn("x-request-id", self.log_line("plain line"))
				self.assertNotIn("X-Request-Id", self.send_error_event())

	def test_a_request_without_the_header_adds_nothing(self):
		self.open_request(None)
		self.assertEqual(self.request_id.outbound_headers(), {})
		self.assertEqual(self.log_line("plain line"), "WARNING login_reads plain line\n")
		self.assertIsNone(_error_log_class()({}).metadata)
		self.assertEqual(self.send_error_event(), {"site": "alpha.example.test"})

	# --- CC-P196: the site sends the same id to identity-sync and Press ---

	def start_recorder(self) -> str:
		_Recorder.seen = []
		server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
		thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
		thread.start()
		self.addCleanup(thread.join, 5)
		self.addCleanup(server.server_close)
		self.addCleanup(server.shutdown)
		return f"http://127.0.0.1:{server.server_address[1]}"

	def test_identity_sync_calls_carry_the_edge_id(self):
		from platform_core.identity import login_accounts
		from platform_core.mobile import identity_sync_client

		base = self.start_recorder()
		self.open_request(EDGE_ID)

		# The sign-in reads and the invitation send through `login_accounts._send`.
		login_accounts._send("POST", base + "/v1/linked-accounts", {"subject": "made-up"}, "made-up-token")
		# The phone session closure has its own client.
		with (
			patch.object(identity_sync_client, "_identity_sync_origin", return_value=base),
			patch.object(identity_sync_client, "identity_sync_bearer", return_value="made-up-token"),
		):
			failed = identity_sync_client.send_session_revocations([("made-up-sid", "made-up-subject")])
		self.assertEqual(failed, ())

		self.assertEqual([seen.get("X-Request-Id") for seen in _Recorder.seen], [EDGE_ID, EDGE_ID])

	def test_press_calls_carry_the_edge_id(self):
		from platform_core import subscription
		from platform_core.api import invoices
		from platform_core.identity import support_session

		base = self.start_recorder()
		self.open_request(EDGE_ID)

		# The support session asks Press over urllib.
		with patch.object(support_session, "_press_url", return_value=base):
			self.assertEqual(
				support_session._call_press(support_session.CHECK_METHOD, {"sid": "made-up"}), {"ok": 1}
			)
		self.assertEqual(_Recorder.seen[-1].get("X-Request-Id"), EDGE_ID)

		# The plan check and the invoice download use `requests.post`. Press is a recorded stand-in.
		sent: list[dict[str, str]] = []

		def press_post(url, **kwargs):
			sent.append(kwargs.get("headers") or {})
			return SimpleNamespace(status_code=200, json=lambda: {"message": {}})

		conf = {"press_subscription_url": "https://press.example.test", "sk_made_up_app": "made-up-key"}
		self.frappe.local.site = "alpha.example.test"
		self.addCleanup(delattr, self.frappe.local, "site")
		with patch.object(self.frappe, "conf", conf, create=True):
			subscription._press_info("made_up_app", press_post)
		gateway = invoices.PressInvoiceGateway(
			conf_reader=lambda: {
				"press_subscription_url": "https://press.example.test",
				"subscription": {"secret_key": PRESS_KEY},
			},
			site_reader=lambda: "alpha.example.test",
			http_post=press_post,
		)
		gateway.find_invoice("INV-0001")

		self.assertEqual([headers.get("X-Request-Id") for headers in sent], [EDGE_ID, EDGE_ID])

	def test_outbound_calls_have_no_header_when_the_id_is_invalid(self):
		from platform_core.identity import login_accounts

		base = self.start_recorder()
		self.open_request("abc def")
		login_accounts._send("POST", base + "/v1/linked-accounts", {"subject": "made-up"}, "made-up-token")
		self.assertNotIn("X-Request-Id", _Recorder.seen[-1])


if __name__ == "__main__":
	unittest.main()
