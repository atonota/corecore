# SPDX-License-Identifier: MIT
"""CC-81: a link is saved only to a target record that the user can read on this site.

Expected behaviour comes from task CC-81:

- CC-81-A: the user links to a local target that the user can read. The link is saved.
- CC-81-B: the user links to a record number that the user may not read. The target's name
  does not leak. The error is the same as for a record that does not exist.

The test runs the save hook that hooks.py registers, so it needs no Frappe bench. Each case
builds its own site with its own records and users. The note and project types live only in
this test. The product gets no new data model.
"""

import ast
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

from platform_core.sdk import links

HOOK = "platform_core.sdk.links.check_links"
NOTE, PROJECT = "CC81 Note", "CC81 Project"


class LinkError(Exception):
	pass


def _field(name, fieldtype, options=""):
	return Obj(fieldname=name, fieldtype=fieldtype, options=options)


class _Doc(Obj):
	def get(self, key):
		return getattr(self, key, None)

	def get_all_children(self):
		return list(getattr(self, "rows", []))

	def get_doc_before_save(self):
		return getattr(self, "before", None)


class _Site:
	"""One site with its own database and its own read permissions."""

	def __init__(self, user):
		self.tables = {"DocType": {NOTE: {}, PROJECT: {}}, NOTE: {}, PROJECT: {}}
		self.readable = {}  # user -> set of (doctype, name)
		self.permission_calls = []
		self.metas = {
			NOTE: Obj(issingle=False, fields=[_field("title", "Data"), _field("project", "Link", PROJECT)]),
			PROJECT: Obj(issingle=False, fields=[_field("title", "Data")]),
		}

		def throw(message, exc=Exception, **kwargs):
			raise exc(message)

		def has_permission(doctype, ptype="read", doc=None, user=None, **kwargs):
			self.permission_calls.append((doctype, ptype, doc, user, self.frappe.flags.mute_messages))
			return (doctype, doc) in self.readable.get(user, set())

		self.frappe = Obj(
			flags=Obj(in_install=False, in_migrate=False, in_import=False, in_patch=False, mute_messages=False),
			session=Obj(user=user),
			get_meta=self.metas.__getitem__,
			db=Obj(exists=lambda doctype, name: name if name in self.tables.get(doctype, {}) else None),
			has_permission=has_permission,
			LinkValidationError=LinkError,
			throw=throw,
			_=lambda text: text,
		)

	def add(self, doctype, name, readers=(), **values):
		self.tables[doctype][name] = values
		for reader in readers:
			self.readable.setdefault(reader, set()).add((doctype, name))

	def save(self, doctype, name, before=None, ignore_permissions=False, **values):
		flags = Obj(ignore_links=False, ignore_permissions=ignore_permissions)
		doc = _Doc(doctype=doctype, name=name, flags=flags, before=before, **values)
		with patch.dict("sys.modules", {"frappe": self.frappe}):
			for hook in _validate_hooks():
				_resolve(hook)(doc, "validate")
		self.tables[doctype][name] = values
		return doc


def _validate_hooks():
	source = Path(links.__file__).parents[1] / "hooks.py"
	for node in ast.parse(source.read_text()).body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "doc_events" for t in node.targets):
			return ast.literal_eval(node.value)["*"]["validate"]
	raise AssertionError("doc_events is missing")


def _resolve(path):
	module, name = path.rsplit(".", 1)
	if module != "platform_core.sdk.links":
		# Other "*" hooks need a bench. This test only runs the link check.
		return lambda doc, method: None
	return getattr(links, name)


@contextmanager
def _refused(test):
	with test.assertRaises(LinkError) as caught:
		yield caught


class CC81ReadableTargetTest(unittest.TestCase):
	"""CC-81-A runs on its own site with its own user and records."""

	USER = "cc81a.okuyucu@example.test"

	def setUp(self):
		self.site = _Site(self.USER)
		self.site.add(PROJECT, "PRJ-A-1", readers=[self.USER], title="Yerel proje")

	def test_cc_81_a_readable_local_target_is_saved(self):
		self.assertIn(HOOK, _validate_hooks())
		self.site.save(NOTE, "NOT-A-1", title="Not", project="PRJ-A-1")
		self.assertEqual(self.site.tables[NOTE]["NOT-A-1"]["project"], "PRJ-A-1")
		# The permission is checked on the target, for the session user, without a message.
		self.assertEqual(self.site.permission_calls, [(PROJECT, "read", "PRJ-A-1", self.USER, True)])
		self.assertFalse(self.site.frappe.flags.mute_messages)


class CC81ForbiddenTargetTest(unittest.TestCase):
	"""CC-81-B runs on another site with another user and records."""

	USER = "cc81b.kisitli@example.test"
	OWNER = "cc81b.sahip@example.test"
	FORBIDDEN_NAME = "PRJ-GIZLI-77"

	def setUp(self):
		self.site = _Site(self.USER)
		self.site.add(PROJECT, self.FORBIDDEN_NAME, readers=[self.OWNER], title="Gizli proje")

	def test_cc_81_b_forbidden_record_number_does_not_leak_target_name(self):
		with _refused(self) as forbidden:
			self.site.save(NOTE, "NOT-B-1", title="Not", project=self.FORBIDDEN_NAME)
		with _refused(self) as missing:
			self.site.save(NOTE, "NOT-B-2", title="Not", project="PRJ-YOK-78")
		self.assertNotIn(self.FORBIDDEN_NAME, str(forbidden.exception))
		self.assertNotIn("Gizli", str(forbidden.exception))
		# A forbidden record and a missing record give the same answer.
		self.assertEqual(str(forbidden.exception), str(missing.exception))
		self.assertEqual(self.site.tables[NOTE], {})

	def test_forbidden_target_in_child_row_is_refused(self):
		self.site.metas["CC81 Row"] = Obj(issingle=False, fields=[_field("project", "Link", PROJECT)])
		row = _Doc(doctype="CC81 Row", name="row-1", project=self.FORBIDDEN_NAME)
		with _refused(self) as caught:
			self.site.save(NOTE, "NOT-B-3", rows=[row])
		self.assertNotIn(self.FORBIDDEN_NAME, str(caught.exception))

	def test_forbidden_dynamic_link_is_refused(self):
		self.site.metas[NOTE].fields += [_field("kind", "Link", "DocType"), _field("ref", "Dynamic Link", "kind")]
		self.site.tables["DocType"]["DocType"] = {PROJECT: {}}
		self.site.metas["DocType"] = Obj(issingle=False, fields=[])
		with _refused(self):
			self.site.save(NOTE, "NOT-B-4", kind=PROJECT, ref=self.FORBIDDEN_NAME)
		# The DocType field names a schema. Only the record is checked.
		self.assertEqual([call[0] for call in self.site.permission_calls], [PROJECT])

	def test_unchanged_link_is_kept(self):
		# The user already saw this value. Editing another field keeps the link.
		before = _Doc(doctype=NOTE, name="NOT-B-5", project=self.FORBIDDEN_NAME)
		self.site.save(NOTE, "NOT-B-5", before=before, title="Yeni", project=self.FORBIDDEN_NAME)
		self.assertEqual(self.site.permission_calls, [])

	def test_trusted_server_save_skips_user_permission(self):
		self.site.save(NOTE, "NOT-B-6", ignore_permissions=True, project=self.FORBIDDEN_NAME)
		self.assertEqual(self.site.permission_calls, [])

	def test_target_on_another_site_is_not_found(self):
		other = _Site(self.USER)
		with patch.dict("sys.modules", {"frappe": other.frappe}), _refused(self):
			links.check_links(_Doc(doctype=NOTE, name="NOT-B-7", flags=Obj(), project=self.FORBIDDEN_NAME))


if __name__ == "__main__":
	unittest.main()
