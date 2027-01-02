# SPDX-License-Identifier: MIT
"""Tests of the version history that `anonymize_user` scrubs (O-27)."""

import json
import threading

import frappe

from platform_core.identity import anonymization, anonymization_scope
from platform_core.identity.tests import anonymization_cases as cases
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.anonymization_cases import DELETED, NAMESAKE, SUBJECT


class TestAnonymizeUserHistory(cases.AnonymizationTestCase):
	def test_history_scrubs_old_and_new_redacted_values_from_another_author(self):
		old = "TEST-ONLY-OLD-VALUE"
		new = "TEST-ONLY-NEW-VALUE"
		business_change = ["priority", "Low", "High"]
		changes = {"changed": [["description", old, new], business_change]}
		self.addCleanup(frappe.db.delete, "ToDo", {"name": self.todo.name})
		another_todo = frappe.get_doc(
			{"doctype": "ToDo", "description": "TEST-ONLY-OTHER-RECORD", "allocated_to": NAMESAKE}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "ToDo", {"name": another_todo.name})
		versions = []
		for doc in (self.todo, another_todo):
			history = (
				changes
				if doc == another_todo
				else {"changed": [*changes["changed"], ["allocated_to", None, DELETED]]}
			)
			version = frappe.get_doc(
				{
					"doctype": "Version",
					"ref_doctype": "ToDo",
					"docname": doc.name,
					"data": json.dumps(history),
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value("Version", version.name, "owner", "Administrator", update_modified=False)
			self.addCleanup(frappe.db.delete, "Version", {"name": version.name})
			versions.append(version.name)
		frappe.db.commit()

		with self._with_todo_data_fields(filter_by="allocated_to", redact_fields=["description"]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		target, unrelated = [frappe.db.get_value("Version", version, "data") for version in versions]
		self.assertNotIn(old, target)
		self.assertNotIn(new, target)
		self.assertNotIn(DELETED, target)
		self.assertEqual(json.loads(target)["changed"], [business_change])
		self.assertEqual(json.loads(unrelated), changes)

	def test_history_scrubs_version_committed_after_anonymization_snapshot(self):
		old = "TEST-ONLY-LATE-OLD-VALUE"
		new = "TEST-ONLY-LATE-NEW-VALUE"
		business_change = ["priority", "Low", "High"]
		changes = {"changed": [["description", old, new], business_change]}
		name = frappe.generate_hash(length=10)
		site = frappe.local.site
		todo = self.todo.name
		self.addCleanup(frappe.db.delete, "ToDo", {"name": todo})
		self.addCleanup(frappe.db.delete, "Version", {"name": name})
		outcome = {}

		def insert_version():
			frappe.init(site=site)
			try:
				frappe.connect()
				frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 5")
				version = frappe.get_doc(
					{
						"doctype": "Version",
						"name": name,
						"ref_doctype": "ToDo",
						"docname": todo,
						"data": json.dumps(changes),
					}
				)
				version.set_user_and_timestamp()
				version.db_insert()
				frappe.db.commit()
				outcome["committed"] = True
			except Exception as error:
				outcome["error"] = error
			finally:
				frappe.destroy()

		def redact_after_snapshot(_issuer, _subject):
			if not outcome:
				frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT")
				self.assertIsNone(frappe.db.get_value("Version", name, "name"))
				worker = threading.Thread(target=insert_version)
				worker.start()
				worker.join(timeout=15)
				self.assertFalse(worker.is_alive(), "The Version writer did not finish")
				self.assertTrue(outcome.get("committed"), outcome)
				self.assertIsNone(frappe.db.get_value("Version", name, "name"))
			anonymization_scope._redact_version_fields("ToDo", todo, {"description"})

		anonymization._with_retry(redact_after_snapshot, h.ISSUER, SUBJECT)
		h.refresh()
		stored_history = frappe.db.get_value("Version", name, "data")
		self.assertNotIn(old, stored_history)
		self.assertNotIn(new, stored_history)
		self.assertIn(business_change, json.loads(stored_history)["changed"])

	def test_history_rejects_malformed_field_changes_without_overwriting_the_version(self):
		malformed = json.dumps(
			{"changed": {"description": "TEST-ONLY-MALFORMED"}, "added": [["tags", {"label": "Keep"}]]}
		)
		version = frappe.get_doc(
			{"doctype": "Version", "ref_doctype": "ToDo", "docname": self.todo.name, "data": malformed}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Version", {"name": version.name})

		with self.assertRaisesRegex(frappe.ValidationError, "Version"):
			anonymization_scope._redact_version_fields("ToDo", self.todo.name, {"description"})

		self.assertEqual(frappe.db.get_value("Version", version.name, "data"), malformed)

	def test_record_name_search_stops_only_for_a_malformed_history_with_the_whole_name(self):
		# AJA-6948: the search for "EMP-10" also finds "EMP-100". A malformed history of that other record
		# does not stop the deletion. A malformed history that holds the whole name still stops it.
		name = "TEST-ONLY-EMP-10"
		longer = (
			json.dumps({"changed": {"description": f"{name}0"}}),
			json.dumps({"changed": [["description", f"x {name} y", "z"]], "added": 1}),
			'{"changed": [["description", "TEST-ONLY-EMP-100", ',
		)
		whole = (
			json.dumps({"changed": {"description": name}}),
			'{"changed": [["description", "TEST-ONLY-EMP-10", ',
		)
		for version_text in (*longer, *whole):
			with self.subTest(version_text=version_text):
				version = frappe.get_doc(
					{
						"doctype": "Version",
						"ref_doctype": "ToDo",
						"docname": self.todo.name,
						"data": version_text,
					}
				).insert(ignore_permissions=True)
				search = anonymization_scope._histories_mentioning(("ToDo",), name, strict=True)
				try:
					if version_text in whole:
						with self.assertRaisesRegex(
							frappe.ValidationError, f"Repair Version record {version.name}"
						):
							list(search)
					else:
						self.assertEqual([row.name for row, _history in search], [])
				finally:
					frappe.db.delete("Version", {"name": version.name})

	def test_history_shape_check_tells_malformed_version_data_apart(self):
		# AJA-6786: one check decides whether Version data has Frappe's shape. It never raises.
		well_formed = (
			{},
			{"comment": "TEST-ONLY"},
			{"changed": [], "added": [], "removed": [], "row_changed": []},
			{"changed": [["description", None, 5], ["status", ["odd"], {"odd": 1}]]},
			{"added": [["tags", {"name": "row", "label": ["odd"]}], ["tags", {"label": "No name"}]]},
			{"removed": [["tags", {"name": 7}]]},
			{"row_changed": [["tags", 0, "row", [["label", None, ["odd"]]]], ["tags", "1", 7, []]]},
		)
		malformed = (
			None,
			[],
			"TEST-ONLY",
			*(
				{key: odd}
				for key in ("changed", "added", "removed", "row_changed")
				for odd in (1, "x", {}, None)
			),
			{"changed": ["x"]},
			{"changed": [["description", "x"]]},
			{"changed": [[[], "x", "y"]]},
			{"changed": [[{}, "x", "y"]]},
			{"added": ["x"]},
			{"added": [["tags"]]},
			{"added": [[[], {}]]},
			{"added": [["tags", "x"]]},
			{"added": [["tags", {"name": ["row"]}]]},
			{"removed": [["tags", ["x"]]]},
			{"removed": [["tags", {"name": {}}]]},
			{"row_changed": ["x"]},
			{"row_changed": [["tags", 0, "row"]]},
			{"row_changed": [[{}, 0, "row", []]]},
			{"row_changed": [["tags", 0, ["row"], []]]},
			{"row_changed": [["tags", 0, "row", 1]]},
			{"row_changed": [["tags", 0, "row", ["x"]]]},
			{"row_changed": [["tags", 0, "row", [["label", "x"]]]]},
			{"row_changed": [["tags", 0, "row", [[[], "x", "y"]]]]},
		)
		for history in well_formed:
			with self.subTest(history=history):
				self.assertIs(anonymization_scope._well_formed(history), True)
		for history in malformed:
			with self.subTest(history=history):
				self.assertIs(anonymization_scope._well_formed(history), False)

	def test_history_readers_take_unchecked_version_data_without_a_python_error(self):
		# AJA-6786: the readers of a history found by a name also stand alone. Malformed data names nobody.
		name = "TEST-ONLY-NAME"
		composed = anonymization_scope._Composed({}, lambda _known: False)
		malformed = (
			{"changed": 1, "added": 1, "removed": 1, "row_changed": 1},
			{"changed": [[[], name, "x"]]},
			{"changed": [[{}, name, "x"]]},
			{"added": 1},
			{"added": [[[], {"label": name}]]},
			{"added": [["tags", {"name": ["row"], "label": name}]]},
			{"removed": [["tags", [name]]]},
			{"row_changed": 1},
			{"row_changed": [[{}, 0, "row", [["label", name, "x"]]]]},
			{"row_changed": [["tags", 0, ["row"], [["label", name, "x"]]]]},
			{"row_changed": [["tags", 0, "row", [[[], name, "x"]]]]},
		)
		for history in malformed:
			with self.subTest(history=history):
				changes = history.get("changed")
				self.assertFalse(anonymization_scope._changes_link(changes, "label", name))
				self.assertFalse(
					anonymization_scope._changes_name_copy(changes, ("label",), {name}, composed)
				)
				self.assertEqual(
					anonymization_scope._rows_linked_in_history(
						history, {"tags"}, "label", name, ("label",), composed
					),
					set(),
				)
