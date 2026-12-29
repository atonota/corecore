# SPDX-License-Identifier: MIT
"""CC-P445 through the real request path of a bench site. Synthetic users only."""

import json
from urllib.parse import urlencode

from platform_core.tests.shell_http_fixture import READER, ShellHTTPFixture

# A word that no public page holds. A team page may hold it, but the answer must not tell.
TEAM_ONLY_WORD = "ccp445ekipsozcugu"


class TestSearchPublicArticlesHTTP(ShellHTTPFixture):
	route = "/api/method/platform_core.api.articles.search_public_articles"

	def search_path(self, **params):
		return f"{self.route}?{urlencode(params)}"

	def test_search_public_articles_guest_denied(self):
		"""A guest may only read with GET. A write method is refused and a team word finds nothing."""
		status, _headers, _body = self.request(self.route, method="POST", data={"query": "fatura"})
		self.assertEqual(status, 403)
		status, headers, body = self.request(self.search_path(query=TEAM_ONLY_WORD))
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(body)["message"]["results"], [])
		self.assertEqual(headers.get("Cache-Control"), "no-store")

	def test_search_public_articles_foreign_data_denied(self):
		"""A signed-in cookie adds no team page and no person data to the answer."""
		path = self.search_path(query=TEAM_ONLY_WORD, language="tr-TR")
		status, _headers, guest_body = self.request(path)
		self.assertEqual(status, 200)
		status, _headers, member_body = self.request(path, self.reader_sid)
		self.assertEqual(status, 200)
		guest = json.loads(guest_body)["message"]
		self.assertEqual(guest, json.loads(member_body)["message"])
		self.assertEqual(set(guest), {"language", "fallback_chain", "results"})
		self.assertNotIn(READER, member_body.decode())
