# SPDX-License-Identifier: MIT
"""CC-P193: the company's response time and queue backlog in Prometheus text format.

Every request goes through the real Frappe request path: the auth hooks, the whitelisted
endpoint and the after-request hooks. Expected values come from the CC-P193 acceptance criteria
and `contracts/platform_core-observability.openapi.yaml` (D-1), not from the changed code.

- CC-P193-A: measured requests of the company appear as its p95 in Prometheus text format.
- CC-P193-B: jobs waiting in a queue appear as the job count and the age of the oldest job.
- CC-P193-C: a request without a service token gets 403. A browser session cannot open it.

Two sample companies stay apart: the second company's durations and jobs never reach the output.
"""

import re
import secrets
import sys
import time
import types
from datetime import UTC
from unittest import mock

import frappe
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils.background_jobs import execute_job, get_queue

from platform_core.identity import provider_setup
from platform_core.identity.tests import helpers as h
from platform_core.observability import prometheus, response_time

ENDPOINT = "/api/method/platform_core.api.observability.get_metrics"
METRICS_SERVICE = "platform-metrics"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
OTHER_COMPANY = "cc-p193-other-company.localhost"
SIGNED_IN_USER = "cc-p193-member@example.test"
FAILING_MODULE = "platform_core.tests.cc_p193_failing_endpoint"
FAILING_PATH = f"/api/method/{FAILING_MODULE}.fail"
QUEUE = "long"
SAMPLE_LINE = re.compile(
	r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})? (?P<value>[^ ]+)$"
)


def _fail():
	raise RuntimeError("CC-P193 sample server error")


def parse_samples(body: str) -> dict[tuple[str, str], float]:
	"""Read the Prometheus text format into {(metric name, label text): value}."""
	samples = {}
	for line in body.splitlines():
		if not line or line.startswith("#"):
			continue
		match = SAMPLE_LINE.match(line)
		if match is None:
			raise AssertionError(f"Not a Prometheus sample line: {line!r}")
		samples[(match["name"], match["labels"] or "")] = float(match["value"])
	return samples


class MetricsEndpointTestCase(FrappeAPITestCase):
	"""Shared setup: a fake Keycloak key, the metrics service client and a signed-in member."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.settings = h.SiteSettings({"identity_service_azp": ["identity-sync", METRICS_SERVICE]}).__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		cls.key = h.key()
		cls.jwks = h.jwks_patch(cls.key)
		cls.jwks.start()
		cls.addClassCleanup(cls.jwks.stop)
		cls.password = secrets.token_urlsafe(30)
		h.ensure_system_manager(SIGNED_IN_USER, cls.password)
		frappe.db.commit()
		# A test-only guest endpoint that always fails, so a real 5xx response passes the hooks.
		module = types.ModuleType(FAILING_MODULE)
		module.fail = _fail
		sys.modules[FAILING_MODULE] = module
		frappe.whitelisted.add(_fail)
		frappe.guest_methods.add(_fail)
		frappe.allowed_http_methods_for_whitelisted_func[_fail] = ["GET"]
		cls.addClassCleanup(cls._remove_failing_endpoint)

	@staticmethod
	def _remove_failing_endpoint():
		frappe.whitelisted.discard(_fail)
		frappe.guest_methods.discard(_fail)
		frappe.allowed_http_methods_for_whitelisted_func.pop(_fail, None)
		sys.modules.pop(FAILING_MODULE, None)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		h.reset_rate_limits()
		self.company = response_time.default_tracker().current_company()
		self.assertTrue(self.company)
		for company in (self.company, OTHER_COMPANY):
			response_time.default_tracker().clear(company)
		self.jobs = []
		self.addCleanup(self._delete_jobs)

	def _delete_jobs(self):
		for job in self.jobs:
			job.delete()

	def metrics_token(self, azp: str = METRICS_SERVICE) -> str:
		return self.key.sign(h.access_payload(azp=azp, sub=f"service-account-{azp}"))

	def scrape(self, token: str | None = None, client=None, **query):
		headers = {"Authorization": f"Bearer {token}"} if token else {}
		client = client or h.new_client()
		return h.request(client.get, ENDPOINT, headers=headers, query_string=query)

	def scrape_samples(self) -> tuple[str, dict]:
		# The queue scan of the bench is cached for a few seconds; each check needs a fresh scan.
		frappe.cache.delete_value(prometheus.SNAPSHOT_CACHE_KEY, shared=True)
		response = self.scrape(self.metrics_token())
		self.assertEqual(response.status_code, 200, response.data[:500])
		self.assertEqual(response.headers["Content-Type"], CONTENT_TYPE)
		body = response.get_data(as_text=True)
		return body, parse_samples(body)

	def enqueue_waiting_job(self, site: str):
		"""Put one job in the queue the way `frappe.enqueue` does. No worker runs in the test."""
		job = get_queue(QUEUE).enqueue_call(
			execute_job,
			kwargs={
				"site": site,
				"user": "Administrator",
				"method": "frappe.ping",
				"event": None,
				"job_name": "frappe.ping",
				"is_async": True,
				"kwargs": {},
			},
			timeout=60,
		)
		self.jobs.append(job)
		return job



class TestCCP193PrometheusMetrics(MetricsEndpointTestCase):
	def test_cc_p193_a_company_p95_is_returned_in_prometheus_format(self):
		member = h.new_client()
		login = h.request(member.post, "/api/method/login", json={"usr": SIGNED_IN_USER, "pwd": self.password})
		self.assertEqual(login.status_code, 200, login.data[:300])
		page = h.request(member.get, "/api/method/frappe.auth.get_logged_user")
		self.assertEqual(page.status_code, 200, page.data[:300])
		failed = h.request(h.new_client().get, FAILING_PATH)
		self.assertEqual(failed.status_code, 500, failed.data[:300])

		body, samples = self.scrape_samples()
		self.assertIn("# TYPE platform_response_time_p95_seconds gauge", body)
		self.assertIn("# TYPE platform_http_server_errors_total counter", body)
		# The signed-in request was measured. Sign-in, guests and the scrape itself are not.
		self.assertEqual(samples[("platform_response_time_measured_requests_total", "")], 1)
		measured = response_time.default_tracker().summarize_company(self.company).p95_ms
		self.assertAlmostEqual(samples[("platform_response_time_p95_seconds", "")], measured / 1000, places=4)
		# Sign-in, the signed-in request and the failing request; the scrape counts only itself later.
		self.assertEqual(samples[("platform_http_responses_total", "")], 3)
		self.assertEqual(samples[("platform_http_server_errors_total", "")], 1)

		# Twenty measured requests from 100 to 2000 ms: the nearest-rank p95 is 1900 ms.
		response_time.default_tracker().clear(self.company)
		for step in range(1, 21):
			response_time.default_tracker().record_duration(self.company, step * 100.0)
		# The other company's slow requests never reach this company's output.
		for _slow_request in range(50):
			response_time.default_tracker().record_duration(OTHER_COMPANY, 90_000.0)
		body, samples = self.scrape_samples()
		self.assertEqual(samples[("platform_response_time_p95_seconds", "")], 1.9)
		self.assertEqual(samples[("platform_response_time_measured_requests_total", "")], 20)
		self.assertNotIn(self.company, body)
		self.assertNotIn(OTHER_COMPANY, body)
		self.assertNotIn(SIGNED_IN_USER, body)
		self.assertNotIn("@", body)

	def test_cc_p193_b_queue_job_count_and_oldest_job_age(self):
		_body, before = self.scrape_samples()
		label = f'queue="{QUEUE}"'
		jobs_before = before[("platform_queue_jobs", label)]
		first = self.enqueue_waiting_job(frappe.local.site)
		self.enqueue_waiting_job(frappe.local.site)
		# The other company's job waits in the same Redis queue but belongs to another site.
		self.enqueue_waiting_job(OTHER_COMPANY)

		enqueued_at = first.enqueued_at
		if enqueued_at.tzinfo is None:
			enqueued_at = enqueued_at.replace(tzinfo=UTC)
		enqueued = enqueued_at.timestamp()
		later = max(time.time(), enqueued) + 600
		with mock.patch("platform_core.observability.prometheus.wall_clock", return_value=later):
			body, after = self.scrape_samples()
		self.assertIn("# TYPE platform_queue_jobs gauge", body)
		self.assertIn("# TYPE platform_queue_oldest_job_age_seconds gauge", body)
		self.assertEqual(after[("platform_queue_jobs", label)], jobs_before + 2)
		self.assertGreaterEqual(after[("platform_queue_oldest_job_age_seconds", label)], 600)
		for queue in ("default", "short", "long"):
			self.assertIn(("platform_queue_jobs", f'queue="{queue}"'), after)
		self.assertNotIn(OTHER_COMPANY, body)
		self.assertNotIn("frappe.ping", body)

	def test_long_queue_scan_is_bounded_and_reported_as_truncated(self):
		self.enqueue_waiting_job(frappe.local.site)
		self.enqueue_waiting_job(frappe.local.site)
		frappe.cache.delete_value(prometheus.SNAPSHOT_CACHE_KEY, shared=True)
		reader = prometheus.RQQueueReader(max_scanned_jobs=1)
		entry = next(queue_entry for queue_entry in reader.backlog(frappe.local.site) if queue_entry.queue == QUEUE)
		self.assertTrue(entry.truncated)
		self.assertLessEqual(entry.jobs, 1)
		frappe.cache.delete_value(prometheus.SNAPSHOT_CACHE_KEY, shared=True)
		_body, samples = self.scrape_samples()
		self.assertEqual(samples[("platform_queue_scan_truncated", f'queue="{QUEUE}"')], 0)

	def test_cc_p193_c_request_without_service_token_gets_403(self):
		response = self.scrape()
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn(b"platform_response_time_p95_seconds", response.data)

	def test_browser_session_cannot_open_the_endpoint(self):
		browser = h.new_client()
		login = h.request(browser.post, "/api/method/login", json={"usr": SIGNED_IN_USER, "pwd": self.password})
		self.assertEqual(login.status_code, 200, login.data[:300])
		response = self.scrape(client=browser)
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn(b"platform_response_time_p95_seconds", response.data)
		# A session cookie together with a token is refused too.
		mixed = self.scrape(self.metrics_token(), client=browser)
		self.assertIn(mixed.status_code, (401, 403), mixed.data[:300])
		self.assertNotIn(b"platform_response_time_p95_seconds", mixed.data)

	def test_another_service_token_is_refused(self):
		response = self.scrape(self.metrics_token(azp="identity-sync"))
		self.assertEqual(response.status_code, 403, response.data[:300])

	def test_query_parameters_are_refused(self):
		response = self.scrape(self.metrics_token(), site=OTHER_COMPANY)
		self.assertEqual(response.status_code, 417, response.data[:300])
