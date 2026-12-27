# SPDX-License-Identifier: MIT
"""CC-P272 through the real request path of a bench site. Synthetic users only."""

import json

from platform_core.tests.shell_http_fixture import ShellHTTPFixture

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"


class TestSuggestLocaleHTTP(ShellHTTPFixture):
	route = "/api/method/platform_core.api.locale.suggest_locale"

	def test_suggest_locale_guest_denied(self):
		"""A guest may only read the suggestion with GET. A write method is refused."""
		status, _headers, _body = self.request(self.route, method="POST", data={"language": "tr"})
		self.assertEqual(status, 403)

	def test_suggest_locale_foreign_data_denied(self):
		"""The reply holds no session or record data, so a signed-in cookie changes nothing."""
		headers = {"Accept-Language": "tr-TR", "User-Agent": BROWSER}
		status, guest_headers, guest_body = self.request(self.route, headers=headers)
		self.assertEqual(status, 200)
		status, _headers, member_body = self.request(self.route, self.reader_sid, headers=headers)
		self.assertEqual(status, 200)
		guest = json.loads(guest_body)["message"]
		self.assertEqual(guest, json.loads(member_body)["message"])
		self.assertEqual(set(guest), {"suggestion", "reason"})
		self.assertNotIn("Location", guest_headers)
		self.assertEqual(guest_headers.get("Cache-Control"), "private, no-store")
