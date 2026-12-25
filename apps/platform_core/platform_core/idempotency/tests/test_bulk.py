"""Bulk jobs keep one result per row, retry only failed rows and keep one attachment per file.

AJA-1752, G-125, contract `contracts/idempotency.md` (bulk action). The job key comes from the
shared idempotency layer (AJA-1750). The layer commits after each row, so these tests commit too.
Each test uses its own marker text and removes its rows afterwards.
"""

import uuid

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.idempotency import bulk
from platform_core.idempotency.core import (
	IdempotencyInProgressError,
	IdempotencyKeyMissingError,
	IdempotencyKeyReusedError,
	key_name,
)

JOB_DOCTYPE = "PLT Bulk Job"
ROW_DOCTYPE = "PLT Bulk Job Row"
ENDPOINT = f"{__name__}.import_notes"
ORGANIZATION = "org-a.example.test"
FAILING_ROWS = {"row-007", "row-042", "row-099"}


class Interrupted(BaseException):
	"""Stops a job half way, as a killed worker would."""


class BulkJobCase(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.marker = f"bulk-test-{uuid.uuid4()}"
		self.key = str(uuid.uuid4())
		self.calls = []
		self.failing = set(FAILING_ROWS)
		self.addCleanup(self.remove_rows)

	def remove_rows(self):
		frappe.db.rollback()
		jobs = frappe.get_all(JOB_DOCTYPE, filters={"endpoint": ENDPOINT}, pluck="name")
		for file_name in frappe.get_all(
			"File",
			filters={"attached_to_doctype": JOB_DOCTYPE, "attached_to_name": ("in", jobs or [""])},
			pluck="name",
		):
			frappe.delete_doc("File", file_name, ignore_permissions=True, force=True)
		frappe.db.delete(ROW_DOCTYPE, {"job": ("in", jobs or [""])})
		frappe.db.delete(JOB_DOCTYPE, {"endpoint": ENDPOINT})
		frappe.db.delete("ToDo", {"description": ("like", f"{self.marker}%")})
		frappe.db.commit()

	def rows(self, count: int = 100) -> list[dict]:
		return [{"row_key": f"row-{number:03d}", "text": f"line {number}"} for number in range(count)]

	def make_note(self, row: dict):
		"""Opens one ToDo per row. A failing row fails after its insert, so the insert must be undone."""
		self.calls.append(row["row_key"])
		note = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} {row['row_key']}"}).insert()
		if row["row_key"] in self.failing:
			raise frappe.ValidationError("Test failure after the insert.")
		return note

	def start(
		self,
		rows: list[dict] | None = None,
		organization: str = ORGANIZATION,
		key: str | None = None,
		process_row=None,
	):
		return bulk.run_bulk_job(
			endpoint=ENDPOINT,
			key=key or self.key,
			rows=self.rows() if rows is None else rows,
			process_row=process_row or self.make_note,
			organization=organization,
			account="Administrator",
		)

	def status(self, organization: str = ORGANIZATION):
		return bulk.job_status(
			endpoint=ENDPOINT, key=self.key, organization=organization, account="Administrator"
		)

	def attach(self, content: bytes, file_name: str = "list.csv"):
		return bulk.attach_file(
			endpoint=ENDPOINT,
			key=self.key,
			organization=ORGANIZATION,
			account="Administrator",
			file_name=file_name,
			content=content,
		)

	def notes(self) -> int:
		return frappe.db.count("ToDo", {"description": ("like", f"{self.marker}%")})

	def job_name(self) -> str:
		return key_name(organization=ORGANIZATION, account="Administrator", endpoint=ENDPOINT, key=self.key)

	# 1. 100 rows, 3 fail. The retry processes only the 3 rows and keeps the 97 results.
	def test_retry_processes_only_the_failed_rows(self):
		first = self.start()
		self.assertEqual((first["succeeded_rows"], first["failed_rows"]), (97, 3))
		self.assertEqual(first["status"], "partial")
		# The failed rows left nothing behind: their inserts were undone.
		self.assertEqual(self.notes(), 97)
		done_before = {
			row.row_key: (row.result_name, row.modified)
			for row in frappe.get_all(
				ROW_DOCTYPE,
				filters={"job": self.job_name(), "status": "done"},
				fields=["row_key", "result_name", "modified"],
			)
		}
		self.assertEqual(len(done_before), 97)

		self.calls.clear()
		self.failing.clear()
		second = self.start()

		self.assertEqual(sorted(self.calls), sorted(FAILING_ROWS))
		self.assertEqual((second["succeeded_rows"], second["failed_rows"]), (100, 0))
		self.assertEqual(second["status"], "done")
		self.assertEqual(self.notes(), 100)
		done_after = {
			row.row_key: (row.result_name, row.modified)
			for row in frappe.get_all(
				ROW_DOCTYPE,
				filters={"job": self.job_name(), "row_key": ("in", list(done_before))},
				fields=["row_key", "result_name", "modified"],
			)
		}
		# The retry did not write the 97 successful rows again.
		self.assertEqual(done_after, done_before)

	# 2. The same file part comes twice: one attachment.
	def test_same_file_part_twice_makes_one_attachment(self):
		self.start(rows=self.rows(2))
		first = self.attach(b"row_key,text\nrow-000,line 0\n")
		second = self.attach(b"row_key,text\nrow-000,line 0\n")
		self.assertEqual(first.name, second.name)
		self.assertEqual(
			frappe.db.count(
				"File", {"attached_to_doctype": JOB_DOCTYPE, "attached_to_name": self.job_name()}
			),
			1,
		)
		other = self.attach(b"row_key,text\nrow-001,line 1\n", file_name="list-2.csv")
		self.assertNotEqual(other.name, first.name)
		self.assertEqual(self.status()["attachments"], 2)

	# 3. The last state of the job can be queried.
	def test_last_state_can_be_queried(self):
		self.start()
		state = self.status()
		self.assertEqual(state["status"], "partial")
		self.assertEqual(state["total_rows"], 100)
		self.assertEqual(state["succeeded_rows"], 97)
		self.assertEqual(state["failed_rows"], 3)
		self.assertEqual(state["failed_row_keys"], sorted(FAILING_ROWS))
		self.assertEqual(state["attachments"], 0)
		# Another organization does not see the job.
		with self.assertRaises(frappe.DoesNotExistError):
			self.status(organization="org-b.example.test")

	def test_retry_with_other_rows_is_refused(self):
		self.start(rows=self.rows(3))
		with self.assertRaises(IdempotencyKeyReusedError):
			self.start(rows=self.rows(4))

	def test_missing_key_is_refused(self):
		with self.assertRaises(IdempotencyKeyMissingError):
			self.start(key="not-a-key")

	def test_duplicate_or_missing_row_key_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.start(rows=[{"row_key": "a"}, {"row_key": "a"}])
		with self.assertRaises(frappe.ValidationError):
			self.start(rows=[{"text": "no key"}])
		self.assertFalse(frappe.db.exists(JOB_DOCTYPE, {"endpoint": ENDPOINT}))

	def test_running_job_answers_in_progress(self):
		self.start(rows=self.rows(2))
		frappe.db.set_value(
			JOB_DOCTYPE, self.job_name(), {"status": "running", "lock_expires_at": bulk.lock_end()}
		)
		frappe.db.commit()
		with self.assertRaises(IdempotencyInProgressError):
			self.start(rows=self.rows(2))

	# ProPR finding P1 on PR #170: a row that another request finished meanwhile is not processed again.
	def test_row_finished_by_another_request_is_skipped(self):
		job = self.job_name()

		def make_note_and_finish_next(row: dict):
			note = self.make_note(row)
			if row["row_key"] == "row-000":
				other = frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} other"}).insert()
				outcome = {
					"status": "done",
					"result_doctype": "ToDo",
					"result_name": other.name,
					"error_type": None,
				}
				bulk.write_row(job, "row-001", outcome)
			return note

		state = self.start(rows=self.rows(3), process_row=make_note_and_finish_next)
		self.assertEqual(self.calls, ["row-000", "row-002"])
		self.assertEqual((state["succeeded_rows"], state["failed_rows"]), (3, 0))

	# ProPR finding P2 on PR #170: the counts of a job that stopped half way match its rows.
	def test_status_counts_rows_of_an_interrupted_job(self):
		self.failing = {"row-000"}

		def stop_at_second_row(row: dict):
			if row["row_key"] == "row-001":
				raise Interrupted
			return self.make_note(row)

		with self.assertRaises(Interrupted):
			self.start(rows=self.rows(3), process_row=stop_at_second_row)
		state = self.status()
		self.assertEqual(state["status"], "running")
		self.assertEqual((state["succeeded_rows"], state["failed_rows"]), (0, 1))
		self.assertEqual(state["failed_row_keys"], ["row-000"])

	# CC-24: a run that stopped half way frees the job, so a restart resumes at once.
	def test_interrupted_job_resumes_at_once(self):
		def stop_at_second_row(row: dict):
			if row["row_key"] == "row-001":
				raise Interrupted
			return self.make_note(row)

		self.failing = set()
		with self.assertRaises(Interrupted):
			self.start(rows=self.rows(3), process_row=stop_at_second_row)
		self.assertIsNone(frappe.db.get_value(JOB_DOCTYPE, self.job_name(), "lock_expires_at"))
		self.calls.clear()
		state = self.start(rows=self.rows(3))
		self.assertEqual(self.calls, ["row-001", "row-002"])
		self.assertEqual((state["status"], state["succeeded_rows"]), ("done", 3))
		self.assertEqual(self.notes(), 3)
		results = bulk.row_results(
			endpoint=ENDPOINT, key=self.key, organization=ORGANIZATION, account="Administrator"
		)
		self.assertEqual([row.row_key for row in results], ["row-000", "row-001", "row-002"])
		self.assertTrue(all(row.status == "done" and row.result_name for row in results))
