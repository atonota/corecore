# SPDX-License-Identifier: MIT
"""Bulk jobs share the worker slots fairly: each company has its own running limit (CC-23).

The tests call the bulk job queue, as `platform_core.idempotency.bulk` does.
Two slots are open and each company may hold one slot. Each case has its own queue.
"""

import unittest

from platform_core.idempotency.company_queue import RUNNING, WAITING, CompanyJobQueue

COMPANY_A = "org-a.example.test"
COMPANY_B = "org-b.example.test"


class CompanyJobQueueTest(unittest.TestCase):
	def setUp(self):
		self.started = []
		self.queue = CompanyJobQueue(slots=2, per_company=1, start=self.record_start)

	def record_start(self, company, job_id):
		self.started.append((company, job_id))

	def test_cc_23_a_second_company_starts_in_free_slot(self):
		self.assertEqual(self.queue.submit(COMPANY_A, "a-1"), RUNNING)
		# Company A is at its limit. Company B still finds the free slot.
		self.assertEqual(self.queue.submit(COMPANY_B, "b-1"), RUNNING)
		self.assertEqual(self.started, [(COMPANY_A, "a-1"), (COMPANY_B, "b-1")])
		self.assertEqual(self.queue.running(), {"a-1": COMPANY_A, "b-1": COMPANY_B})

	def test_cc_23_b_job_over_company_limit_waits(self):
		self.queue.submit(COMPANY_A, "a-1")
		# One slot is free, but company A is at its limit, so its next job waits.
		self.assertEqual(self.queue.submit(COMPANY_A, "a-2"), WAITING)
		self.assertEqual(self.started, [(COMPANY_A, "a-1")])
		self.assertEqual(self.queue.waiting(), [("a-2", COMPANY_A)])
		# A later job of company B passes the waiting job of company A.
		self.assertEqual(self.queue.submit(COMPANY_B, "b-1"), RUNNING)
		self.assertEqual(self.queue.finish("a-1"), [(COMPANY_A, "a-2")])
		self.assertEqual(self.queue.running(), {"b-1": COMPANY_B, "a-2": COMPANY_A})
		self.assertEqual(self.queue.waiting(), [])

	def test_all_slots_busy_keeps_order(self):
		queue = CompanyJobQueue(slots=1, per_company=1, start=self.record_start)
		queue.submit(COMPANY_A, "a-1")
		self.assertEqual(queue.submit(COMPANY_B, "b-1"), WAITING)
		self.assertEqual(queue.submit(COMPANY_A, "a-2"), WAITING)
		self.assertEqual(queue.finish("a-1"), [(COMPANY_B, "b-1")])
		self.assertEqual(queue.finish("b-1"), [(COMPANY_A, "a-2")])

	def test_failed_start_frees_the_slot(self):
		def broken_start(company, job_id):
			raise RuntimeError("queue down")

		queue = CompanyJobQueue(slots=2, per_company=1, start=broken_start)
		with self.assertRaises(RuntimeError):
			queue.submit(COMPANY_A, "a-1")
		self.assertEqual(queue.running(), {})
		self.assertEqual(queue.waiting(), [])

	def test_invalid_input_is_rejected(self):
		for kwargs in (
			{"slots": 0, "per_company": 1},
			{"slots": 2, "per_company": 0},
			{"slots": "2", "per_company": 1},
		):
			with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
				CompanyJobQueue(start=self.record_start, **kwargs)
		with self.assertRaises(ValueError):
			self.queue.submit("", "a-1")
		self.queue.submit(COMPANY_A, "a-1")
		with self.assertRaises(ValueError):
			self.queue.submit(COMPANY_B, "a-1")
		with self.assertRaises(KeyError):
			self.queue.finish("missing")


if __name__ == "__main__":
	unittest.main()
