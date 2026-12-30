# SPDX-License-Identifier: MIT
"""CC-P372: the site's error filter keeps the Responses error object of the Flow endpoint.

The filter lives in platform_core.shell, so this check stays outside the model gateway module.
"""

import json
import unittest

import frappe
from platform_core.api import model as model_http
from platform_core.model_gateway.tests.test_cc_p372 import CONTRACT_PATH, FLOW_USER, PATH, FlowResponsesSite
from platform_core.shell.error_response import error_response_service
from werkzeug.wrappers import Response


class ResponsesErrorBodyTests(unittest.TestCase):
	def test_signed_in_flow_user_keeps_the_responses_error_type_after_the_error_filter(self):
		# The site's error filter runs after every request. It must not drop the Responses type.
		other = "/api/method/platform_core.api.model.complete"
		for path, kept in {PATH: True, CONTRACT_PATH: True, other: False}.items():
			with self.subTest(path), FlowResponsesSite():
				frappe.local.request = None
				reply = model_http._responses_error(429, "quota_exceeded")
				error_response_service().sanitize_http_response(reply, FLOW_USER, path)
				error = json.loads(reply.get_data(as_text=True))["error"]
				self.assertEqual(error["code"], "quota_exceeded")
				self.assertEqual("type" in error and "param" in error, kept)
				if kept:
					self.assertEqual(error["type"], "insufficient_quota")

	def test_framework_error_on_the_responses_path_still_loses_its_trace(self):
		error = {"message": "x", "type": "t", "code": "c", "param": None}
		body = {"exc_type": "ValidationError", "exc": "Traceback fixture", "error": error}
		reply = Response(json.dumps(body), status=417, content_type="application/json")
		with FlowResponsesSite():
			error_response_service().sanitize_http_response(reply, FLOW_USER, PATH)
		self.assertNotIn("Traceback fixture", reply.get_data(as_text=True))


if __name__ == "__main__":
	unittest.main()
