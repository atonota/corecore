# SPDX-License-Identifier: MIT
"""CC-P196: identity-sync writes the tenant site's request id on its own log lines.

The edge gives every request an `X-Request-Id`. The tenant site keeps it and sends it on its
calls to identity-sync. This test lets the real platform_core client call the real server of
this service over HTTP (the same setup as `test_mobile_client.py`). The tenant site's request
is a stand-in: only `frappe.local` holds the id that the site's `before_request` hook keeps.

CC-P196-C: the tenant site calls identity-sync. The identity-sync log shows the same id.
An id with other characters than letters, digits and hyphens is not written.
"""

from __future__ import annotations

import types
import unittest

from .fakes import SUBJECT
from .test_mobile_client import SID, MobileClientTest

EDGE_ID = "0b7e3c52-1f4a-4d6e-9c8b-7a6f5e4d3c2b"


class RequestIdLogTest(MobileClientTest):
    def tenant_request(self, request_id: str) -> None:
        """The tenant site is inside a request that the edge gave this id."""
        self.client.frappe.local = types.SimpleNamespace(edge_request_id=request_id)

    def test_cc_p196_c_identity_sync_log_shows_the_tenant_request_id(self) -> None:
        self.tenant_request(EDGE_ID)

        with self.assertLogs("identity_sync", level="INFO") as logs:
            failed = self.client.send_session_revocations([(SID, SUBJECT)])

        self.assertEqual(failed, ())
        for line in logs.output:
            self.assertTrue(line.endswith(f" x-request-id={EDGE_ID}"), line)
        self.assertIn(f"INFO:identity_sync:/v1/sessions/revoke 200 x-request-id={EDGE_ID}", logs.output)

    def test_an_id_with_other_characters_is_not_logged(self) -> None:
        # The site itself drops such a value, so the header is not sent at all.
        self.tenant_request("abc def")
        with self.assertLogs("identity_sync", level="INFO") as logs:
            self.client.send_session_revocations([(SID, SUBJECT)])
        self.assertFalse([line for line in logs.output if "x-request-id" in line], logs.output)

    def test_server_ignores_a_bad_header_sent_directly(self) -> None:
        for bad in ("abc def", "abc;rm", "ünlü", "a" * 129, "%s"):
            with self.subTest(value=bad), self.assertLogs("identity_sync", level="INFO") as logs:
                status, _body = self.call("GET", "/healthz", headers={"X-Request-Id": bad})
                self.assertEqual(status, 200)
            self.assertFalse([line for line in logs.output if "x-request-id" in line], logs.output)

    def test_a_line_after_the_request_has_no_id(self) -> None:
        self.tenant_request(EDGE_ID)
        self.client.send_session_revocations([(SID, SUBJECT)])
        with self.assertLogs("identity_sync", level="INFO") as logs:
            self.call("GET", "/healthz")
        self.assertEqual(logs.output, ["INFO:identity_sync:/healthz 200"])


# The parent's own tests already run from test_mobile_client.py.
del MobileClientTest

if __name__ == "__main__":
    unittest.main()
