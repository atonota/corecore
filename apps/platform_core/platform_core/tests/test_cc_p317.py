# SPDX-License-Identifier: MIT
"""CC-P317: exercise the schema and metrics endpoints on an isolated company site."""

import unittest
from collections import Counter
from unittest.mock import MagicMock, patch

from platform_core.tests import test_cc_25 as monitoring
from platform_core.tests import test_cc_159 as labels

SITE = "cc-p317.localhost"
USER = "reader@example.test"
CONTEXT = "Delivery Form"


class TestLabelFallbacks(unittest.TestCase):
	def setUp(self):
		timing, server, self.api = monitoring._load_observability_modules()
		self.bench = monitoring._MultiCompanyBench(timing, server, self.api)
		self.runtime = self.bench.fake_frappe()
		self.runtime.cache = MagicMock()
		cache = self.runtime.cache
		cache.make_key.side_effect = lambda key: f"{self.bench.local.site}:{key}"
		pipe = cache.pipeline.return_value.__enter__.return_value
		self.values = Counter()

		def increment(key, field, amount):
			self.values[key, field] += amount

		def read(key):
			return {
				field.encode(): str(n).encode()
				for (site_key, field), n in self.values.items()
				if site_key == key
			}

		pipe.hincrby.side_effect = increment
		pipe.hgetall.side_effect = lambda key: setattr(pipe.execute, "return_value", [read(key)])
		for module in (timing, self.api):
			self.enterContext(patch.object(module, "frappe", self.runtime))
		self.bind("Administrator")

	def bind(self, user, site=SITE):
		self.bench.allowed_user_reads[site, user] = True
		self.bench._bind_request_context(
			site=site,
			user=user,
			session_id="test",
			path="/api/method/platform_core.api.observability.get_label_fallbacks",
		)

	def schema(self, language="tr", catalogs=None):
		meta = labels.FakeMeta(
			CONTEXT,
			[
				{
					"fieldname": "delivery_note",
					"fieldtype": "Data",
					"label": "private.delivery_note",
					"description": "Private description",
				}
			],
		)
		sandbox = labels.LabelSandbox()
		return sandbox.labels(
			sandbox.call(
				meta,
				user=USER,
				user_language=language,
				company_language="de",
				catalogs=catalogs or {},
				cache=self.runtime.cache,
			)
		)

	def test_missing_label_counts_once_after_all_catalogs(self):
		self.assertEqual(self.schema(), {"delivery_note": "Delivery Note"})
		self.schema(catalogs={"de": {"private.delivery_note": "Lieferschein"}})
		self.schema(language="en")
		response = self.api.get_label_fallbacks()
		self.assertEqual(response.content_type, "text/plain; version=0.0.4; charset=utf-8")
		self.assertIn(
			'platform_label_fallbacks_total{language="tr",context="Delivery Form"} 1\n',
			response.get_data(as_text=True),
		)

	def test_metrics_exclude_user_record_and_other_sites(self):
		self.schema()
		body = self.api.get_label_fallbacks().get_data(as_text=True)
		for private in (USER, "private.delivery_note", "Private description", SITE, "Administrator"):
			self.assertNotIn(private, body)
		self.bind("Administrator", "other.localhost")
		self.assertNotIn(CONTEXT, self.api.get_label_fallbacks().get_data(as_text=True))

	def test_unauthorized_reader_is_forbidden_before_cache_access(self):
		self.bind(USER)
		with self.assertRaises(self.runtime.PermissionError):
			self.api.get_label_fallbacks()
		self.runtime.cache.pipeline.assert_not_called()
