# SPDX-License-Identifier: MIT
"""Endpoint access tests for `platform_core.api.articles` (CC-P445).

The search is open to guests on purpose. These tests check that a guest gets only public articles.
"""

from __future__ import annotations

import unittest

from platform_core.tests import test_cc_p445 as search_harness


class TestArticleEndpointAccess(unittest.TestCase):
	"""Verify that the guest search never returns a team article or a draft."""

	setUp = search_harness.TestCcP445PublicArticleSearch.setUp
	search = search_harness.TestCcP445PublicArticleSearch.search

	def test_search_public_articles_guest_denied(self):
		"""A guest gets no team article, and the answer does not tell that one exists."""
		answer = self.search(query="maaşlardan")
		self.assertEqual(answer["results"], [])
		self.assertNotIn("payroll-secret", repr(answer))

	def test_search_public_articles_foreign_data_denied(self):
		"""A draft that is marked for guests stays hidden until it is published."""
		self.site.pages.append(
			search_harness.wiki_page(
				"draft-guide", "Taslak", "Yayimlanmamis zeplin", allow_guest=1, language="tr", published=0
			)
		)
		self.assertEqual(self.search(query="zeplin")["results"], [])


if __name__ == "__main__":
	unittest.main()
