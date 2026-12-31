# SPDX-License-Identifier: MIT
"""CC-P399: a record-linked Suite Writer document opens in the same session, and the AI only drafts.

The tests call the site endpoints of `platform_core.ai.writer_assistant_api`. A stand-in Frappe
module replaces the site: an in-memory Writer DocType stands in for Suite, a record right table
stands in for Corecore permissions, a dictionary stands in for the site cache and a fake model
stands in for the model gateway. The Writer stand-in follows Suite commit 66a0209: the title is on
the Drive Node, an old document keeps its HTML in `html`, and a collaborative document has a log
that `suite.content` reads and writes. No model provider and no Suite site is reached:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p399.py -v
"""

import importlib.util
import json
import sys
import unittest
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import writer_assistant as assistant  # noqa: E402

WRITER = "Writer Document"
OWNER = "ayse@example.test"
OUTSIDER = "mert@example.test"
HIDDEN_TITLE = "Gizli teklif mektubu"
HIDDEN_TEXT = "<p>Teklif tutarı 125.000,00 TL</p>"
TABLE_TEXT = '<h1>Teklif</h1><table><tr><td><strong>Kalem</strong></td><td>125.000,00 TL</td></tr></table><img src="/files/logo.png">'
DRAFT_HTML = "<p>Sayın müşteri,</p><p>&lt;b&gt;Teşekkürler&lt;/b&gt;</p>"


class NotFound(LookupError):
	pass


class Denied(PermissionError):
	pass


class Invalid(ValueError):
	pass


class Stale(Invalid):
	pass


class FakeDoc(dict):
	def __init__(self, site, doctype, fields):
		super().__init__(fields)
		self.site = site
		self.doctype = doctype

	@property
	def name(self):
		return self["name"]

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key) from None

	def __setattr__(self, key, new_value):
		if key in ("site", "doctype"):
			super().__setattr__(key, new_value)
		else:
			self[key] = new_value

	@property
	def node_title(self):
		return self.site.records[("Drive Node", self["node"])]["title"]

	def has_permission(self, ptype, user=None):
		return (self.doctype, self.name, ptype) in self.site.rights.get(user, set())

	def save(self):
		if not self.has_permission("write", user=self.site.session.user):
			raise Denied("write")
		self.site.saved.append((self.doctype, self.name, self["html"]))
		self.site.records[(self.doctype, self.name)].update(html=self["html"], modified="2026-12-29 10:05:00")


class Children(list):
	def append(self, child):
		super().append(child)
		return child


class XmlElement:
	def __init__(self, tag=None):
		self.tag = tag
		self.children = Children()


class XmlText:
	def __init__(self, text):
		self.text = text


class XmlFragment(XmlElement):
	pass


class YDoc:
	def __init__(self):
		self.parts = {}

	def get(self, name, type):
		return self.parts.setdefault(name, type())


def stand_in_suite(site):
	"""suite.content of Suite 66a0209: find, html, write and NotReady, over in-memory logs."""
	content = ModuleType("suite.content")
	content.NotReady = type("NotReady", (Exception,), {})

	def find(app, node, for_update=False):
		if for_update:
			site.locks.append(("log", node))
		return site.logs.get(node)

	def html(app, node):
		if node in site.not_ready:
			raise content.NotReady()
		return site.copies[node]

	def write(app, node, change):
		ydoc = YDoc()
		change(ydoc)
		added = "".join(f"<p>{child.children[0].text}</p>" for child in ydoc.parts["default"].children)
		site.copies[node] += added
		site.logs[node].head_rev += 1
		site.saved.append(("log", node, added))

	content.find, content.html, content.write = find, html, write
	writer_content = ModuleType("suite.writer.content")
	writer_content.APP = "writer"
	files = ModuleType("suite.writer.content.files")
	files.BODY_FRAGMENT = "default"
	pycrdt = ModuleType("pycrdt")
	pycrdt.XmlElement, pycrdt.XmlText, pycrdt.XmlFragment = XmlElement, XmlText, XmlFragment
	suite = ModuleType("suite")
	suite.content = content
	return {
		"suite": suite,
		"suite.content": content,
		"suite.writer": ModuleType("suite.writer"),
		"suite.writer.content": writer_content,
		"suite.writer.content.files": files,
		"pycrdt": pycrdt,
	}


class FakeCache:
	def __init__(self):
		self.values = {}

	def set_value(self, key, stored, expires_in_sec=None):
		self.values[key] = json.loads(json.dumps(stored))

	def get_value(self, key, use_local_cache=True):
		return self.values.get(key)

	def delete_value(self, key):
		self.values.pop(key, None)


def stand_in_site():
	site = ModuleType("frappe")
	site.whitelist = lambda **options: lambda fn: fn
	site._ = lambda text, context=None: text
	site.PermissionError = Denied
	site.ValidationError = Invalid
	site.DoesNotExistError = NotFound
	site.TimestampMismatchError = Stale
	site.session = SimpleNamespace(user=OWNER)
	site.flags = SimpleNamespace(mute_messages=False)
	site.conf = {"writer_assistant_route": "writer-route"}
	site.cache = FakeCache()
	site.rights = {}
	site.saved = []
	site.locks = []
	site.custom_fields = []
	site.logs = {"NODE-2": SimpleNamespace(head_rev=7)}
	site.copies = {"NODE-2": TABLE_TEXT}
	site.not_ready = set()
	site.records = {
		(WRITER, "DOC-1"): {
			"name": "DOC-1",
			"node": "NODE-1",
			"content": "AAA=",
			"html": HIDDEN_TEXT,
			"custom_reference_doctype": "Sales Order",
			"custom_reference_name": "SO-0001",
			"modified": "2026-12-29 10:00:00",
		},
		# A collaborative document: the row keeps no text, the log holds the body.
		(WRITER, "DOC-2"): {
			"name": "DOC-2",
			"node": "NODE-2",
			"content": "AAA=",
			"html": "",
			"custom_reference_doctype": "Sales Order",
			"custom_reference_name": "SO-0001",
			"modified": "2026-12-01 09:00:00",
		},
		("Drive Node", "NODE-1"): {"name": "NODE-1", "title": HIDDEN_TITLE},
		("Drive Node", "NODE-2"): {"name": "NODE-2", "title": "Teklif tablosu"},
		("Sales Order", "SO-0001"): {"name": "SO-0001"},
	}

	def get_doc(doctype, name, for_update=False):
		if for_update:
			site.locks.append((doctype, name))
		if doctype == WRITER and WRITER not in site.doctypes:
			# Without Suite, import_controller falls back to Core and load_doctype_module raises ImportError.
			raise ImportError(doctype)
		fields = site.records.get((doctype, name))
		if fields is None:
			raise NotFound(name)
		return FakeDoc(site, doctype, fields)

	def has_permission(doctype, ptype, doc=None, user=None):
		rights = site.rights.get(user or site.session.user, set())
		if doc is None:
			# A DocType-level check passes when the user holds the right on any document of it.
			return any(right[0] == doctype and right[2] == ptype for right in rights)
		if (doctype, doc) not in site.records:
			raise NotFound(doc)
		return (doctype, doc, ptype) in rights

	def throw(message, exc=Invalid):
		raise exc(message)

	def exists(doctype, name):
		return (doctype, name) in site.records or (doctype == "DocType" and name in site.doctypes)

	site.doctypes = {WRITER}
	site.installed_apps = ["frappe", "platform_core", "suite"]
	site.get_installed_apps = lambda: list(site.installed_apps)
	site.clear_last_message = lambda: None
	site.db = SimpleNamespace(exists=exists)
	custom_field = ModuleType("frappe.custom.doctype.custom_field.custom_field")
	custom_field.create_custom_fields = lambda fields, update=False: site.custom_fields.append((fields, update))
	site.custom_field_module = custom_field
	site.get_doc = get_doc
	site.has_permission = has_permission
	site.throw = throw
	return site


class WriterSiteCase(unittest.TestCase):
	"""Stand-in site shared by the CC-P399 tests and the endpoint authorization tests."""

	def setUp(self):
		self.site = stand_in_site()
		self.site.rights = {
			OWNER: {
				("Sales Order", "SO-0001", "read"),
				(WRITER, "DOC-1", "read"),
				(WRITER, "DOC-1", "write"),
				(WRITER, "DOC-2", "read"),
				(WRITER, "DOC-2", "write"),
			},
			# The outsider may read the Writer DocType but not the linked Corecore record.
			OUTSIDER: {(WRITER, "DOC-1", "read"), (WRITER, "DOC-1", "write")},
		}
		self.model = Mock(return_value={"text": json.dumps({"paragraphs": ["Sayın müşteri,", "<b>Teşekkürler</b>"]})})
		self.agent_running = False
		access = ModuleType("platform_core.ai.access")
		access.HUMAN = "human_session"
		access.principal = lambda: "guest" if self.site.session.user == "Guest" else "human_session"

		def require_human(stage, **options):
			# Like the real check: a guest or a running agent has no human session.
			if self.site.session.user == "Guest" or self.agent_running:
				raise Denied("not_human_session")

		access.require_human = require_human
		errors = ModuleType("platform_core.ai.errors")
		errors.CONTEXT = "platform_core.ai"
		gateway_api = ModuleType("platform_core.model_gateway.api")
		gateway_api.complete = lambda route, messages, schema=None, limit=None: self.model(messages, schema)

		class GatewayDenied(Exception):
			def __init__(self, status, code):
				super().__init__(code)
				self.status, self.code = status, code

		gateway_api.Denied = GatewayDenied
		self.gateway_denied = GatewayDenied
		gateway = ModuleType("platform_core.model_gateway")
		gateway.api = gateway_api
		self.modules = {
			**stand_in_suite(self.site),
			"frappe.custom.doctype.custom_field.custom_field": self.site.custom_field_module,
			# Internal model_gateway.policy stays closed across the module boundary.
			"platform_core.model_gateway.policy": None,
			"frappe": self.site,
			"platform_core.ai.access": access,
			"platform_core.ai.errors": errors,
			"platform_core.model_gateway": gateway,
			"platform_core.model_gateway.api": gateway_api,
		}

	def call(self, endpoint, *args, user=OWNER):
		self.site.session.user = user
		with patch.dict(sys.modules, self.modules):
			sys.modules.pop("platform_core.ai.writer_assistant_api", None)
			# import_module loads a fresh copy bound to this test's stand-in site.
			writer_assistant_api = import_module("platform_core.ai.writer_assistant_api")
			try:
				return getattr(writer_assistant_api, endpoint)(*args)
			finally:
				sys.modules.pop("platform_core.ai.writer_assistant_api", None)


class WriterEndpointTests(WriterSiteCase):
	def test_cc_p399_a_linked_document_opens_in_the_same_session(self):
		opened = self.call("open_document", "DOC-1")

		self.assertEqual(opened["document"], "DOC-1")
		self.assertEqual(opened["title"], HIDDEN_TITLE)
		self.assertEqual(opened["content"], HIDDEN_TEXT)
		self.assertEqual(opened["record"], {"doctype": "Sales Order", "name": "SO-0001"})
		# Same session: the signed-in user, a path on the same site and no token or second sign-in.
		self.assertEqual(opened["user"], OWNER)
		self.assertEqual(opened["path"], "/writer/DOC-1")
		self.assertFalse(opened["path"].startswith("//"))
		self.assertNotIn("token", json.dumps(opened).lower())
		self.assertNotIn("sid", opened)
		self.assertEqual(self.site.cache.values, {})
		self.model.assert_not_called()

	def test_cc_p399_b_hidden_record_shows_neither_title_nor_content(self):
		with self.assertRaises(NotFound) as hidden:
			self.call("open_document", "DOC-1", user=OUTSIDER)
		with self.assertRaises(NotFound) as missing:
			self.call("open_document", "DOC-404", user=OUTSIDER)

		# The hidden document answers like a missing one and leaks nothing.
		self.assertEqual(str(hidden.exception), str(missing.exception))
		self.assertNotIn(HIDDEN_TITLE, str(hidden.exception))
		self.assertNotIn("Teklif", str(hidden.exception))
		self.assertFalse(self.site.flags.mute_messages)
		# The AI cannot reach it either: no model call and no draft.
		with self.assertRaises(NotFound):
			self.call("draft_document", "DOC-1", "Kısalt", user=OUTSIDER)
		self.model.assert_not_called()
		self.assertEqual(self.site.cache.values, {})

	def test_user_without_writer_access_gets_the_same_answer(self):
		self.site.rights["deniz@example.test"] = {("Sales Order", "SO-0001", "read")}
		with self.assertRaises(NotFound) as denied:
			self.call("open_document", "DOC-1", user="deniz@example.test")
		with self.assertRaises(NotFound) as missing:
			self.call("open_document", "DOC-404", user=OUTSIDER)
		self.assertEqual(str(denied.exception), str(missing.exception))

	def test_guest_cannot_open_a_document(self):
		with self.assertRaises(Denied):
			self.call("open_document", "DOC-1", user="Guest")

	def test_document_without_a_record_is_not_available(self):
		self.site.records[(WRITER, "DOC-1")]["custom_reference_name"] = None
		with self.assertRaises(NotFound):
			self.call("open_document", "DOC-1")

	def test_draft_waits_for_approval_and_document_stays(self):
		draft = self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")

		self.assertEqual(draft["status"], assistant.DRAFT)
		self.assertEqual(draft["paragraphs"], ["Sayın müşteri,", "<b>Teşekkürler</b>"])
		self.assertEqual(self.site.saved, [])
		self.assertEqual(self.site.records[(WRITER, "DOC-1")]["html"], HIDDEN_TEXT)
		messages, schema = self.model.call_args.args
		self.assertEqual(schema, assistant.DRAFT_SCHEMA)
		self.assertIn("Teşekkür mektubu yaz", messages[-1]["content"])

		applied = self.call("apply_draft", draft["draft"])
		self.assertEqual(applied, {"document": "DOC-1", "status": assistant.APPLIED})
		# Model text is escaped, never becomes markup and comes after the existing text.
		self.assertEqual(self.site.saved, [(WRITER, "DOC-1", HIDDEN_TEXT + DRAFT_HTML)])
		# A draft is used once.
		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"])

	def test_edit_after_the_draft_stops_the_apply_and_keeps_the_person_text(self):
		draft = self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		# The person types more text after the draft was made.
		later_text = HIDDEN_TEXT + "<p>Ayşe sonradan bu paragrafı yazdı.</p>"
		self.site.records[(WRITER, "DOC-1")].update(html=later_text, modified="2026-12-29 10:02:00")

		with self.assertRaises(Stale) as stale:
			self.call("apply_draft", draft["draft"])
		# The person is told that the document changed and what to do next.
		self.assertIn("changed after the draft", str(stale.exception))
		self.assertEqual(self.site.saved, [])
		self.assertEqual(self.site.records[(WRITER, "DOC-1")]["html"], later_text)
		# The version is compared under the row lock that the save uses.
		self.assertIn((WRITER, "DOC-1"), self.site.locks)
		# The stale draft is dropped, so a retry cannot overwrite the text either.
		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"])
		self.assertEqual(self.site.records[(WRITER, "DOC-1")]["html"], later_text)

	def test_revoked_right_saves_no_draft(self):
		draft = self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.site.rights[OWNER].discard(("Sales Order", "SO-0001", "read"))

		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"])
		self.assertEqual(self.site.saved, [])
		# The draft is dropped, so a later grant does not save it either.
		self.site.rights[OWNER].add(("Sales Order", "SO-0001", "read"))
		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"])
		self.assertEqual(self.site.saved, [])

	def test_another_user_cannot_apply_the_draft(self):
		draft = self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.site.rights[OUTSIDER].add(("Sales Order", "SO-0001", "read"))
		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"], user=OUTSIDER)
		self.assertEqual(self.site.saved, [])

	def test_running_agent_only_drafts(self):
		self.agent_running = True
		draft = self.call("draft", "DOC-1", "Teşekkür mektubu yaz")
		self.assertEqual(draft["status"], assistant.DRAFT)
		with self.assertRaises(Denied):
			self.call("apply_draft", draft["draft"])
		self.assertEqual(self.site.saved, [])

	def test_without_a_model_only_the_ai_step_waits(self):
		self.site.conf = {}
		with self.assertRaises(Denied):
			self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.model.assert_not_called()
		self.assertEqual(self.call("open_document", "DOC-1")["document"], "DOC-1")

	def test_reader_without_write_right_gets_no_draft(self):
		self.site.rights[OWNER].discard((WRITER, "DOC-1", "write"))
		with self.assertRaises(Denied):
			self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.model.assert_not_called()

	def test_model_answer_outside_the_schema_keeps_nothing(self):
		for answer in ({"paragraphs": []}, {"paragraphs": ["a"], "html": "<b>"}, {"paragraphs": [""]}):
			self.model.return_value = {"text": json.dumps(answer)}
			with self.assertRaises(Invalid):
				self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.model.return_value = {"text": "not json"}
		with self.assertRaises(Invalid):
			self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.assertEqual(self.site.cache.values, {})

	def test_long_document_is_refused_and_never_cut(self):
		long_text = "<p>" + "a" * assistant.MAX_DOCUMENT_TEXT + "</p><p>Son bölüm</p>"
		self.site.records[(WRITER, "DOC-1")]["html"] = long_text

		with self.assertRaises(Invalid) as refused:
			self.call("draft_document", "DOC-1", "Özetle")
		self.assertIn("too long", str(refused.exception))
		# Nothing went to the model, no draft was kept and the last part is still there.
		self.model.assert_not_called()
		self.assertEqual(self.site.cache.values, {})
		self.assertEqual(self.site.records[(WRITER, "DOC-1")]["html"], long_text)

	def test_draft_is_added_after_a_table_and_a_picture(self):
		draft = self.call("draft_document", "DOC-2", "Teşekkür mektubu yaz")
		self.assertIn("<table>", self.model.call_args.args[0][-1]["content"])

		self.call("apply_draft", draft["draft"])
		# The draft goes into the Suite log, after the body. The table, picture and marks stay.
		self.assertEqual(self.site.copies["NODE-2"], TABLE_TEXT + "<p>Sayın müşteri,</p><p><b>Teşekkürler</b></p>")
		self.assertEqual(self.site.saved, [("log", "NODE-2", "<p>Sayın müşteri,</p><p><b>Teşekkürler</b></p>")])
		self.assertIn(("log", "NODE-2"), self.site.locks)

	def test_live_edit_after_the_draft_stops_the_apply(self):
		draft = self.call("draft_document", "DOC-2", "Teşekkür mektubu yaz")
		# A tab saved a new edit into the log; the row's modified does not move for that.
		self.site.copies["NODE-2"] += "<p>Ayşe sonradan yazdı.</p>"
		self.site.logs["NODE-2"].head_rev += 1

		with self.assertRaises(Stale):
			self.call("apply_draft", draft["draft"])
		self.assertEqual(self.site.saved, [])
		self.assertTrue(self.site.copies["NODE-2"].endswith("<p>Ayşe sonradan yazdı.</p>"))

	def test_unfinished_readable_copy_sends_nothing(self):
		self.site.not_ready.add("NODE-2")
		with self.assertRaises(Invalid):
			self.call("draft_document", "DOC-2", "Özetle")
		self.model.assert_not_called()

	def test_gateway_refusal_becomes_a_frappe_error(self):
		self.model.side_effect = self.gateway_denied(429, "rate_limited")
		with self.assertRaises(Denied) as refused:
			self.call("draft_document", "DOC-1", "Özetle")
		self.assertIn("model gateway refused", str(refused.exception))
		self.assertEqual(self.site.cache.values, {})

	def ensure_record_fields(self, *args):
		with patch.dict(sys.modules, self.modules):
			from platform_core.setup import writer_fields

			writer_fields.ensure_record_fields(*args)

	def test_record_fields_are_added_only_with_suite(self):
		self.ensure_record_fields("helpdesk")
		self.assertEqual(self.site.custom_fields, [])
		self.ensure_record_fields("suite")
		(fields, update), = self.site.custom_fields
		names = [field["fieldname"] for field in fields[WRITER]]
		self.assertEqual(names, ["custom_reference_doctype", "custom_reference_name"])
		self.assertTrue(update)
		self.assertTrue(all(field["description"] for field in fields[WRITER]))
		self.site.doctypes.clear()
		self.ensure_record_fields()
		self.assertEqual(len(self.site.custom_fields), 1)

	def declare_ai_tools(self):
		pydantic_stand_in = ModuleType("pydantic")
		pydantic_stand_in.BaseModel = object
		pydantic_stand_in.ConfigDict = dict
		pydantic_stand_in.Field = lambda **kwargs: dict(kwargs)
		extra = {} if importlib.util.find_spec("pydantic") is not None else {"pydantic": pydantic_stand_in}
		with patch.dict(sys.modules, {**self.modules, **extra}):
			sys.modules.pop("platform_core.ai.writer_ai_tools", None)
			try:
				return import_module("platform_core.ai.writer_ai_tools").declare()
			finally:
				sys.modules.pop("platform_core.ai.writer_ai_tools", None)

	def test_ai_tool_is_hidden_when_suite_is_not_installed(self):
		self.site.installed_apps = ["frappe", "platform_core"]
		self.assertEqual(self.declare_ai_tools(), [])
		self.site.installed_apps.append("suite")
		(declared_tool,) = self.declare_ai_tools()
		self.assertEqual(declared_tool["name"], "writer_draft_document")

	def test_missing_suite_import_error_is_treated_as_unavailable(self):
		self.site.doctypes.clear()
		with self.assertRaises(NotFound) as unavailable:
			self.call("draft", "DOC-1", "Özetle")
		self.assertEqual(str(unavailable.exception), "The document is not available.")
		self.model.assert_not_called()

	def check_frappe_record_permission(self, document_row, ptype="read", user=OWNER):
		with patch.dict(sys.modules, self.modules):
			from platform_core import hooks
			from platform_core.setup import writer_fields

			self.assertEqual(
				hooks.has_permission.get(WRITER),
				"platform_core.setup.writer_fields.has_permission",
			)
			return writer_fields.has_permission(document_row, ptype, user=user)

	def test_revoked_record_right_blocks_frappe_writer_read_and_matches_field_description(self):
		writer_row = FakeDoc(self.site, WRITER, self.site.records[(WRITER, "DOC-1")])
		self.assertTrue(self.check_frappe_record_permission(writer_row, "read", user=OWNER))
		self.site.rights[OWNER].discard(("Sales Order", "SO-0001", "read"))
		self.assertFalse(self.check_frappe_record_permission(writer_row, "read", user=OWNER))
		self.assertFalse(self.check_frappe_record_permission(writer_row, "write", user=OWNER))
		# A broken or self-pointing link also closes the document without recursion.
		self_linked = FakeDoc(
			self.site,
			WRITER,
			{**self.site.records[(WRITER, "DOC-1")], "custom_reference_doctype": WRITER, "custom_reference_name": "DOC-1"},
		)
		self.assertFalse(self.check_frappe_record_permission(self_linked, "read", user=OWNER))
		from platform_core.setup import writer_fields

		record_type_description = writer_fields.RECORD_FIELDS[0]["description"]
		self.assertIn("Corecore Writer endpoints", record_type_description)
		self.assertIn("Frappe document permissions", record_type_description)


	def writer_list_condition(self, user, column_present=True):
		self.site.db.has_column = lambda doctype, column: column_present and (doctype, column) == (
			WRITER,
			"custom_reference_doctype",
		)
		with patch.dict(sys.modules, self.modules):
			from platform_core import hooks
			from platform_core.setup import writer_fields

			self.assertEqual(hooks.permission_query_conditions["*"], "platform_core.access.hooks.query_conditions")
			self.assertEqual(
				hooks.permission_query_conditions.get(WRITER), "platform_core.setup.writer_fields.query_conditions"
			)
			return writer_fields.query_conditions(user, doctype=WRITER)

	def test_record_linked_documents_stay_out_of_the_writer_list(self):
		# Frappe get_list never calls has_permission, so a Drive share alone must not list a linked row.
		self.assertEqual(
			self.writer_list_condition(OUTSIDER),
			"coalesce(`tabWriter Document`.`custom_reference_doctype`, '') = ''",
		)
		self.assertEqual(self.writer_list_condition("Administrator"), "")
		self.assertEqual(self.writer_list_condition(OUTSIDER, column_present=False), "")

	def test_panel_account_drafts_and_applies_through_the_website_user_list(self):
		with patch.dict(sys.modules, self.modules):
			from platform_core import hooks

			allowed = set(hooks.website_user_allowed_methods)
		endpoints = [f"platform_core.ai.writer_assistant_api.{name}" for name in ("open_document", "draft_document", "apply_draft")]
		self.assertEqual([name for name in endpoints if name not in allowed], [])
		# A panel account is a Website User; the endpoints still check its own rights.
		opened = self.call("open_document", "DOC-1")
		self.assertEqual(opened["user"], OWNER)
		draft = self.call("draft_document", "DOC-1", "Teşekkür mektubu yaz")
		self.assertEqual(self.call("apply_draft", draft["draft"])["status"], assistant.APPLIED)
		with self.assertRaises(NotFound):
			self.call("open_document", "DOC-1", user=OUTSIDER)

	def close_suite_model_calls(self, *args, enabled=1):
		self.site.singles = {("Sheets AI Settings", "enabled"): enabled}
		self.site.db.get_single_value = lambda doctype, field: self.site.singles.get((doctype, field))
		self.site.db.set_single_value = lambda doctype, field, setting: self.site.singles.__setitem__((doctype, field), setting)
		self.site.doctypes.add("Sheets AI Settings")
		with patch.dict(sys.modules, self.modules):
			from platform_core import hooks
			from platform_core.setup import suite_model

			for hook in (hooks.after_app_install, hooks.after_migrate):
				self.assertIn("platform_core.setup.suite_model.close_model_calls", hook)
			self.assertIn(
				"platform_core.setup.suite_model.keep_model_calls_closed",
				hooks.doc_events["Sheets AI Settings"]["validate"],
			)
			suite_model.close_model_calls(*args)
			return suite_model

	def test_suite_sheets_model_calls_stay_off_like_raven(self):
		# suite.sheets.api.ai_assist sends cells with the key of Sheets AI Settings around the gateway.
		self.close_suite_model_calls("helpdesk")
		self.assertEqual(self.site.singles[("Sheets AI Settings", "enabled")], 1)
		self.close_suite_model_calls("suite")
		self.assertEqual(self.site.singles[("Sheets AI Settings", "enabled")], 0)
		self.close_suite_model_calls()
		self.assertEqual(self.site.singles[("Sheets AI Settings", "enabled")], 0)
		self.site.installed_apps.remove("suite")
		self.close_suite_model_calls()
		self.assertEqual(self.site.singles[("Sheets AI Settings", "enabled")], 1)
		# A System Manager save through suite.sheets.api.save_ai_settings cannot switch it back on.
		settings = SimpleNamespace(enabled=1)
		self.close_suite_model_calls("helpdesk").keep_model_calls_closed(settings, "validate")
		self.assertEqual(settings.enabled, 0)


if __name__ == "__main__":
	unittest.main()
