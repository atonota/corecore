"""G-145: HTML that a user writes is cleaned on the server before it is saved (AJA-2282).

Three paths store user HTML: rich text fields, comments and email.
Frappe cleans most of it in `Document._sanitize_content`. It skips a value that parses as JSON,
so `["<img src=x onerror=alert(1)>"]` was saved as written. The rich text and email tests below
fail without `platform_core.html_sanitize`. The comment tests pass on plain Frappe too:
`Comment.validate` always cleans. They stay, so a later change cannot lose that guarantee.
Rich text tests use the ToDo description, a Text Editor field with no cleaning of its own.
Note is not used there: `Note.validate` already cleans its content.
Each test reads the saved value back from the database.
"""

import frappe
from frappe.core.doctype.communication.email import make as make_email
from frappe.desk.form.utils import add_comment, update_comment
from frappe.tests import IntegrationTestCase

from platform_core import hooks

SANITIZE_HOOK = "platform_core.html_sanitize.sanitize_rich_text"
AFTER_SUBMIT_HOOK = "platform_core.html_sanitize.sanitize_rich_text_after_submit"
# Each value carries active content. None of these words may reach the database.
HARMFUL_VALUES = (
	"<p>hello</p><script>alert(1)</script>",
	'<img src="x" onerror="alert(1)">',
	'<a href="javascript:alert(1)">link</a>',
	'["<img src=x onerror=alert(1)>"]',
	'"<script>alert(1)</script>"',
	'{"a": "<svg onload=alert(1)>"}',
	# An unclosed tag. The next ">" in the page around it would close it.
	# The text before it stays, so a required field does not become empty.
	"hello <img src=x onerror=alert(1) ",
)
FORBIDDEN = ("<script", "onerror", "onload", "javascript:")
SAFE_VALUE = "<p>Hello <strong>team</strong></p>"


def _assert_clean(test, doctype, filters, fieldname, source):
	# Read the saved value back. A missing row fails the test: no row means nothing was checked.
	row = frappe.db.get_value(doctype, filters, fieldname, as_dict=True)
	if row is None:
		test.fail(f"{source}: no {doctype} row matches {filters!r}.")
	saved_html = row[fieldname]
	text = (saved_html or "").lower()
	for word in FORBIDDEN:
		test.assertNotIn(word, text, f"{source} saved active content: {saved_html!r}")


class TestHtmlSanitizeHook(IntegrationTestCase):
	def test_hook_runs_for_every_doctype(self):
		self.assertIn(SANITIZE_HOOK, hooks.doc_events["*"]["validate"])

	def test_hook_runs_on_update_after_submit(self):
		self.assertIn(AFTER_SUBMIT_HOOK, hooks.doc_events["*"]["before_update_after_submit"])


class TestRichText(IntegrationTestCase):
	def test_new_todo_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				todo = frappe.get_doc({"doctype": "ToDo", "description": harmful_html}).insert(
					ignore_permissions=True
				)
				_assert_clean(self, "ToDo", todo.name, "description", "ToDo")

	def test_edited_todo_is_cleaned(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": SAFE_VALUE}).insert(ignore_permissions=True)
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				todo.reload()
				todo.description = harmful_html
				todo.save(ignore_permissions=True)
				_assert_clean(self, "ToDo", todo.name, "description", "ToDo")

	def test_client_insert_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				saved = frappe.client.insert({"doctype": "ToDo", "description": harmful_html})
				_assert_clean(self, "ToDo", saved["name"], "description", "frappe.client.insert")

	def test_safe_html_is_kept(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": SAFE_VALUE}).insert(ignore_permissions=True)
		saved = frappe.db.get_value("ToDo", todo.name, "description")
		self.assertIn("<strong>team</strong>", saved)

	def test_json_in_plain_text_field_is_kept(self):
		# A plain text field may hold JSON on purpose. Only rich text fields are cleaned.
		json_title = '{"a": "x<y"}'
		note = frappe.get_doc({"doctype": "Note", "title": json_title, "content": SAFE_VALUE})
		note.insert(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Note", note.name, "title"), json_title)


class TestComment(IntegrationTestCase):
	def setUp(self):
		self.note = frappe.get_doc({"doctype": "Note", "title": "G-145 comments", "content": SAFE_VALUE})
		self.note.insert(ignore_permissions=True)

	def test_added_comment_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				comment = add_comment("Note", self.note.name, harmful_html, "Administrator", "Administrator")
				_assert_clean(self, "Comment", comment.name, "content", "add_comment")

	def test_edited_comment_is_cleaned(self):
		comment = add_comment("Note", self.note.name, SAFE_VALUE, "Administrator", "Administrator")
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				update_comment(comment.name, harmful_html)
				_assert_clean(self, "Comment", comment.name, "content", "update_comment")


class TestEmail(IntegrationTestCase):
	def setUp(self):
		self.note = frappe.get_doc({"doctype": "Note", "title": "G-145 email", "content": SAFE_VALUE})
		self.note.insert(ignore_permissions=True)

	def test_email_body_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				email = make_email(
					doctype="Note",
					name=self.note.name,
					content=harmful_html,
					subject="G-145",
					recipients="g145@example.test",
					send_email=False,
				)
				_assert_clean(self, "Communication", email["name"], "content", "Communication")


SUBMIT_ROW_DOCTYPE = "Sanitize Submit Row"
SUBMIT_DOCTYPE = "Sanitize Submit Document"
# Text without an HTML tag. The hook must save it as written.
PLAIN_VALUES = ("a > b", "1 < 2 & 3 > 2", "Tom & Jerry")
MARKDOWN_VALUE = "> a quoted line\n\n**bold** and 1 < 2"
# Frappe marks a Markdown value with this comment. A comment alone runs no script.
MARKED_MARKDOWN_VALUE = "<!-- markdown -->\n> a quoted line"
# A comment that hides a real tag. The tag after it must still be cleaned.
COMMENT_HIDING_TAG = "<!--><img src=x onerror=alert(1)>"


def _create_doctype(doctype_name, fields, **options):
	"""Create a test DocType. Return False and change nothing when the name already exists."""
	if frappe.db.exists("DocType", doctype_name):
		return False
	frappe.get_doc(
		{
			"doctype": "DocType",
			"name": doctype_name,
			"module": "Custom",
			"custom": 1,
			"fields": fields,
			"permissions": [{"role": "System Manager", "read": 1, "write": 1, "create": 1, "submit": 1}],
			**options,
		}
	).insert(ignore_permissions=True)
	return True


def _delete_created_doctypes(created):
	# Delete only the DocTypes this test created, the parent before its row table.
	for doctype_name in reversed(created):
		frappe.delete_doc("DocType", doctype_name, force=True, ignore_missing=True)
	if created:
		frappe.db.commit()


class TestSubmittedDocument(IntegrationTestCase):
	"""The submit path: `validate` hooks run while docstatus is already 1."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		created = []
		cls.addClassCleanup(_delete_created_doctypes, created)
		if _create_doctype(
			SUBMIT_ROW_DOCTYPE,
			[{"fieldname": "row_body", "label": "Row Body", "fieldtype": "Text Editor"}],
			istable=1,
		):
			created.append(SUBMIT_ROW_DOCTYPE)
		if _create_doctype(
			SUBMIT_DOCTYPE,
			[
				{"fieldname": "body", "label": "Body", "fieldtype": "Text Editor"},
				{"fieldname": "markdown_body", "label": "Markdown Body", "fieldtype": "Markdown Editor"},
				{
					"fieldname": "later_note",
					"label": "Later Note",
					"fieldtype": "Text Editor",
					"allow_on_submit": 1,
				},
				{
					"fieldname": "rows",
					"label": "Rows",
					"fieldtype": "Table",
					"options": SUBMIT_ROW_DOCTYPE,
				},
				{
					"fieldname": "later_rows",
					"label": "Later Rows",
					"fieldtype": "Table",
					"options": SUBMIT_ROW_DOCTYPE,
					"allow_on_submit": 1,
				},
			],
			is_submittable=1,
		):
			created.append(SUBMIT_DOCTYPE)

	def _insert_draft(self, **values):
		return frappe.get_doc({"doctype": SUBMIT_DOCTYPE, "body": SAFE_VALUE, **values}).insert(
			ignore_permissions=True
		)

	def test_value_sent_with_submit_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				draft = self._insert_draft()
				frappe.client.submit({**draft.as_dict(), "body": harmful_html})
				self.assertEqual(frappe.db.get_value(SUBMIT_DOCTYPE, draft.name, "docstatus"), 1)
				_assert_clean(self, SUBMIT_DOCTYPE, draft.name, "body", "frappe.client.submit")

	def test_document_inserted_as_submitted_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				submitted = frappe.get_doc(
					{"doctype": SUBMIT_DOCTYPE, "docstatus": 1, "body": harmful_html}
				).insert(ignore_permissions=True)
				_assert_clean(self, SUBMIT_DOCTYPE, submitted.name, "body", "submitted insert")

	def test_child_row_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				draft = self._insert_draft(rows=[{"row_body": harmful_html}])
				row_filters = {"parent": draft.name, "parentfield": "rows"}
				_assert_clean(self, SUBMIT_ROW_DOCTYPE, row_filters, "row_body", "child row")

	def test_markdown_field_is_cleaned(self):
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				draft = self._insert_draft(markdown_body=harmful_html)
				_assert_clean(self, SUBMIT_DOCTYPE, draft.name, "markdown_body", "Markdown Editor")

	def test_markdown_without_html_tag_is_kept(self):
		draft = self._insert_draft(markdown_body=MARKDOWN_VALUE)
		saved = frappe.db.get_value(SUBMIT_DOCTYPE, draft.name, "markdown_body")
		self.assertEqual(saved, MARKDOWN_VALUE)

	def test_field_edited_after_submit_is_cleaned(self):
		submitted = self._insert_draft()
		submitted.submit()
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				submitted.reload()
				submitted.later_note = harmful_html
				submitted.save(ignore_permissions=True)
				_assert_clean(self, SUBMIT_DOCTYPE, submitted.name, "later_note", "update after submit")

	def test_row_added_after_submit_is_cleaned(self):
		# The table may change after submit. Its new row brings every field, not only
		# "Allow on Submit" fields. Frappe does not clean that row.
		submitted = self._insert_draft()
		submitted.submit()
		for harmful_html in HARMFUL_VALUES:
			with self.subTest(harmful_html=harmful_html):
				submitted.reload()
				row = submitted.append("later_rows", {"row_body": harmful_html})
				submitted.save(ignore_permissions=True)
				_assert_clean(self, SUBMIT_ROW_DOCTYPE, row.name, "row_body", "row added after submit")

	def test_marked_markdown_without_html_tag_is_kept(self):
		draft = self._insert_draft(markdown_body=MARKED_MARKDOWN_VALUE)
		saved = frappe.db.get_value(SUBMIT_DOCTYPE, draft.name, "markdown_body")
		self.assertEqual(saved, MARKED_MARKDOWN_VALUE)

	def test_comment_hiding_a_tag_is_cleaned(self):
		draft = self._insert_draft(markdown_body=COMMENT_HIDING_TAG)
		_assert_clean(self, SUBMIT_DOCTYPE, draft.name, "markdown_body", "comment before a tag")


class TestHelpers(IntegrationTestCase):
	"""The helpers above must not hide a missing row or delete a DocType they did not make."""

	def test_missing_row_fails(self):
		with self.assertRaises(AssertionError):
			_assert_clean(self, "ToDo", "g145-no-such-todo", "description", "missing row")

	def test_existing_doctype_is_not_claimed(self):
		# ToDo exists before the test. The cleanup deletes only DocTypes the test created.
		self.assertIs(_create_doctype("ToDo", []), False)
		self.assertTrue(frappe.db.exists("DocType", "ToDo"))


class TestPlainText(IntegrationTestCase):
	def test_text_without_html_tag_is_kept(self):
		for plain_text in PLAIN_VALUES:
			with self.subTest(plain_text=plain_text):
				todo = frappe.get_doc({"doctype": "ToDo", "description": plain_text}).insert(
					ignore_permissions=True
				)
				self.assertEqual(frappe.db.get_value("ToDo", todo.name, "description"), plain_text)
