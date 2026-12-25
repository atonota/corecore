# SPDX-License-Identifier: MIT
"""File imports that resume where they stopped (CC-24).

Contract `contracts/idempotency.md`, section 11. Each row of a file gets the key
`<file key>:<row number>`. Row numbers start at 1 and follow the order of the rows in the file.
The bulk job layer (`platform_core.idempotency.bulk`) stores each row's result together with the
record it made. A retry with the same `Idempotency-Key` skips every finished row, so an import that
stopped half way makes only the missing records, and a finished file sent again makes none.

The caller has already read the file into rows. This module adds no file format.
"""

from collections.abc import Callable

FILE_KEY_LENGTH = 128
SEPARATOR = ":"

__all__ = ["FileRowImport"]


class FileRowImport:
	"""Runs the rows of one file as a bulk job, keyed by file and row number."""

	def __init__(self, run_job: Callable | None = None, read_rows: Callable | None = None):
		if run_job is None or read_rows is None:
			from platform_core.idempotency import bulk

			run_job = run_job or bulk.run_bulk_job
			read_rows = read_rows or bulk.row_results
		self.run_job = run_job
		self.read_rows = read_rows

	@staticmethod
	def keyed_rows(file_key: str, rows: list[dict]) -> list[dict]:
		"""Copies of the rows with `row_key`, `file_key` and `row_number` added."""
		if (
			not isinstance(file_key, str)
			or not 0 < len(file_key) <= FILE_KEY_LENGTH
			or not file_key.isprintable()
		):
			raise ValueError("The file key must be printable text of 1 to 128 characters.")
		if not isinstance(rows, list) or not rows:
			raise ValueError("The file has no rows.")
		keyed = []
		for row_number, row in enumerate(rows, start=1):
			if not isinstance(row, dict):
				raise ValueError("Each row must be a mapping of column names to values.")
			if {"row_key", "file_key", "row_number"} & row.keys():
				raise ValueError("The row key comes from the file key and the row number.")
			keyed.append(
				{
					**row,
					"row_key": f"{file_key}{SEPARATOR}{row_number}",
					"file_key": file_key,
					"row_number": row_number,
				}
			)
		return keyed

	def run(
		self,
		*,
		endpoint: str,
		key: str | None,
		file_key: str,
		rows: list[dict],
		process_row: Callable[[dict], object],
		organization: str,
		account: str,
	) -> dict:
		"""Process each row of the file once and return the job state with one result per row.

		`process_row` receives the row with its `file_key` and `row_number` and returns the record it
		made. A run that stops half way keeps its finished rows. The next run with the same key and
		the same rows processes only the rest.
		"""
		keyed = self.keyed_rows(file_key, rows)
		scope = {"endpoint": endpoint, "key": key, "organization": organization, "account": account}
		state = self.run_job(rows=keyed, process_row=process_row, **scope)
		numbers = {row["row_key"]: row["row_number"] for row in keyed}
		results = [
			{
				"file_key": file_key,
				"row_number": numbers[stored["row_key"]],
				"status": stored["status"],
				"result_doctype": stored["result_doctype"],
				"result_name": stored["result_name"],
			}
			for stored in self.read_rows(**scope)
			if stored["row_key"] in numbers
		]
		results.sort(key=lambda row_result: row_result["row_number"])
		return {**state, "rows": results}
