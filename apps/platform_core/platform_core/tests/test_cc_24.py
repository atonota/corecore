# SPDX-License-Identifier: MIT
"""CC-24: a file import that stopped half way resumes where it stopped.

`FileRowImport` gives each row of a file the key `<file key>:<row number>`. The bulk job layer
(`platform_core.idempotency.bulk`) stores the row's result together with the created record and
skips finished rows on a retry with the same `Idempotency-Key`.

- CC-24-A: the import stops after the first row and starts again. Three different items exist.
- CC-24-B: the finished file comes again with the same key. No fourth item appears.

With Frappe installed, the import runs through the real bulk job layer and creates ToDo records.
Without Frappe, a small in-memory job store stands in for the layer. It keeps the layer's rules:
one result per row key, finished rows are skipped, and a job whose lock is still held answers
"in progress".
"""

import importlib.util
import sys
import unittest
import uuid

from platform_core.idempotency.file_import import FileRowImport


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
ENDPOINT = f"{__name__}.import_notes"
ORGANIZATION = "test-cc24-org-a.example.test"
ACCOUNT = "Administrator"
FILE_KEY = "notes-2026-12.csv"


class Interrupted(BaseException):
	"""Stops the import half way, as a stopped worker would."""


class InProgressError(Exception):
	pass


class _Record:
	def __init__(self, doctype: str, name: str):
		self.doctype = doctype
		self.name = name


class _MemoryJobs:
	"""In-memory stand-in for `bulk.run_bulk_job` and `bulk.row_results`."""

	def __init__(self):
		self.jobs = {}

	def run_bulk_job(self, *, endpoint, key, rows, process_row, organization, account):
		job = self.jobs.setdefault((organization, account, endpoint, key), {"rows": {}, "locked": False})
		if job["locked"]:
			raise InProgressError
		job["locked"] = True
		try:
			for row in rows:
				if job["rows"].get(row["row_key"], {}).get("status") == "done":
					continue
				try:
					record = process_row(row)
					job["rows"][row["row_key"]] = {
						"status": "done",
						"result_doctype": record.doctype,
						"result_name": record.name,
					}
				except Exception:
					job["rows"][row["row_key"]] = {
						"status": "failed",
						"result_doctype": None,
						"result_name": None,
					}
		finally:
			# The real layer releases its lock when the run stops, so a restart may resume.
			job["locked"] = False
		results = job["rows"].values()
		return {
			"status": "partial" if any(r["status"] == "failed" for r in results) else "done",
			"total_rows": len(rows),
			"succeeded_rows": sum(r["status"] == "done" for r in results),
			"failed_rows": sum(r["status"] == "failed" for r in results),
		}

	def row_results(self, *, endpoint, key, organization, account):
		job = self.jobs[(organization, account, endpoint, key)]
		return [{"row_key": row_key, **result} for row_key, result in sorted(job["rows"].items())]


class FileImportResumeTest(unittest.TestCase):
	def setUp(self):
		self.key = str(uuid.uuid4())
		self.marker = f"cc24-{uuid.uuid4()}"
		self.calls = []
		self.stop_after = None
		if REAL_FRAPPE:
			import frappe

			frappe.set_user(ACCOUNT)
			self.importer = FileRowImport()
			self.addCleanup(self.remove_real_rows)
		else:
			self.memory = _MemoryJobs()
			self.items = []
			self.importer = FileRowImport(run_job=self.memory.run_bulk_job, read_rows=self.memory.row_results)

	def remove_real_rows(self):
		import frappe

		frappe.db.rollback()
		jobs = frappe.get_all("PLT Bulk Job", filters={"endpoint": ENDPOINT}, pluck="name")
		frappe.db.delete("PLT Bulk Job Row", {"job": ("in", jobs or [""])})
		frappe.db.delete("PLT Bulk Job", {"endpoint": ENDPOINT})
		frappe.db.delete("ToDo", {"description": ("like", f"{self.marker}%")})
		frappe.db.commit()

	# Three sample rows of one file.
	def lines(self) -> list[dict]:
		return [{"text": "first"}, {"text": "second"}, {"text": "third"}]

	def make_item(self, row: dict):
		if self.stop_after is not None and len(self.calls) == self.stop_after:
			raise Interrupted
		self.calls.append(row["row_key"])
		description = f"{self.marker} {row['file_key']} {row['row_number']} {row['text']}"
		if REAL_FRAPPE:
			import frappe

			return frappe.get_doc({"doctype": "ToDo", "description": description}).insert()
		item = _Record("ToDo", f"todo-{len(self.items) + 1}")
		self.items.append((item.name, description))
		return item

	def items_made(self) -> list[str]:
		if REAL_FRAPPE:
			import frappe

			return frappe.get_all("ToDo", filters={"description": ("like", f"{self.marker}%")}, pluck="name")
		return [name for name, _description in self.items]

	def send(self):
		return self.importer.run(
			endpoint=ENDPOINT,
			key=self.key,
			file_key=FILE_KEY,
			rows=self.lines(),
			process_row=self.make_item,
			organization=ORGANIZATION,
			account=ACCOUNT,
		)

	def test_cc_24_a_interrupted_import_resumes_after_first_row(self):
		self.stop_after = 1
		with self.assertRaises(Interrupted):
			self.send()
		self.assertEqual(self.calls, [f"{FILE_KEY}:1"])
		self.assertEqual(len(self.items_made()), 1)

		self.stop_after = None
		state = self.send()

		# The restart runs only rows 2 and 3. Row 1 is not made again.
		self.assertEqual(self.calls, [f"{FILE_KEY}:1", f"{FILE_KEY}:2", f"{FILE_KEY}:3"])
		self.assertEqual(state["status"], "done")
		self.assertEqual(state["succeeded_rows"], 3)
		items = self.items_made()
		self.assertEqual(len(items), 3)
		self.assertEqual(len(set(items)), 3)
		# Each row result names its file, its row number and the record it made.
		self.assertEqual(
			[(row["file_key"], row["row_number"], row["status"]) for row in state["rows"]],
			[(FILE_KEY, 1, "done"), (FILE_KEY, 2, "done"), (FILE_KEY, 3, "done")],
		)
		self.assertEqual(sorted(row["result_name"] for row in state["rows"]), sorted(items))

	def test_cc_24_b_finished_file_sent_again_makes_no_fourth_item(self):
		first = self.send()
		self.assertEqual(first["succeeded_rows"], 3)
		self.assertEqual(len(self.items_made()), 3)

		self.calls.clear()
		second = self.send()

		self.assertEqual(self.calls, [])
		self.assertEqual(len(self.items_made()), 3)
		self.assertEqual(second["status"], "done")
		self.assertEqual(
			[row["result_name"] for row in second["rows"]], [row["result_name"] for row in first["rows"]]
		)

	def test_row_key_names_the_file_and_the_row_number(self):
		rows = FileRowImport.keyed_rows(FILE_KEY, [{"text": "a"}, {"text": "b"}])
		self.assertEqual(
			[(row["row_key"], row["file_key"], row["row_number"], row["text"]) for row in rows],
			[(f"{FILE_KEY}:1", FILE_KEY, 1, "a"), (f"{FILE_KEY}:2", FILE_KEY, 2, "b")],
		)

	def test_invalid_file_key_or_rows_are_refused(self):
		for file_key in ("", None, "x" * 129, "a\nb"):
			with self.subTest(file_key=file_key), self.assertRaises(ValueError):
				FileRowImport.keyed_rows(file_key, [{"text": "a"}])
		with self.assertRaises(ValueError):
			FileRowImport.keyed_rows(FILE_KEY, [])
		with self.assertRaises(ValueError):
			FileRowImport.keyed_rows(FILE_KEY, ["not a row"])
		with self.assertRaises(ValueError):
			FileRowImport.keyed_rows(FILE_KEY, [{"row_key": "own", "text": "a"}])


if __name__ == "__main__":
	unittest.main()
