# SPDX-License-Identifier: MIT
"""CC-36: a saved role change of a member is written to the role history.

Expected behaviour comes from task CC-36:

- CC-36-A: the company administrator gives the read-only member the edit role. The history shows the
  right company, both accounts, the time and the old and new roles.
- CC-36-B: the administrator picks a new role and cancels without saving. The cancelled change is not
  written as a successful change.

The test company has an administrator and a read-only member. Each company has its own Frappe site; the
site setting `keycloak_organization_id` names the company. The tests call the product where Frappe calls
it: the `on_update` event of the User record (hooks.py). When Frappe is not installed, a small stand-in
module supplies the Frappe parts that the product reads. The history records then live in memory and a
save runs the same `on_update` handlers that Frappe runs. The tests need no Frappe site.

Out of scope: session keys. The history must never hold the session key of the administrator.
"""

import ast
import copy
import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
HISTORY = "PLT Role Change"
PACKAGE = Path(__file__).resolve().parents[1]
HOOK_PATH = "platform_core.access.role_history.record_role_change"

SITE = "deneme-sirketi.example.test"
COMPANY = "test-cc36-org"
ADMIN = "cc36.yonetici@example.test"
MEMBER = "cc36.uye@example.test"
VIEWER_ROLE = "CC36 Viewer"
EDITOR_ROLE = "CC36 Editor"
# Direct saves on User require System Manager. Tenant Admin uses the restricted role API.
ADMIN_ROLE = "System Manager"
ADMIN_SID = "cc36sid" + "s" * 25


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _Database:
	"""The part of `frappe.db` that the product reads, with the history records in memory."""

	def __init__(self):
		self.rows = []


class _StandInUser(_Dict):
	"""A User record. `save` runs the `on_update` handlers like Frappe; a new edit is only in memory."""

	def get_doc_before_save(self):
		return self.get("_before")


def _install_frappe_stand_in() -> None:
	frappe = sys.modules.get("frappe") or types.ModuleType("frappe")
	frappe.local = getattr(frappe, "local", None) or types.SimpleNamespace()
	frappe.local.site = SITE
	frappe.session = _Dict(user="Guest", sid="")
	frappe._dict = _Dict
	frappe.flags = getattr(frappe, "flags", None) or _Dict()
	frappe.conf = _Dict()
	frappe.db = _Database()

	class _NewRecord(_Dict):
		def insert(self, ignore_permissions=False):
			self.name = f"cc36-change-{len(frappe.db.rows)}"
			frappe.db.rows.append(dict(self))
			return self

	frappe.get_doc = lambda values: _NewRecord(values)

	frappe_utils = sys.modules.get("frappe.utils") or types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = datetime.now
	frappe.utils = frappe_utils
	sys.modules.update({"frappe": frappe, "frappe.utils": frappe_utils})


if not REAL_FRAPPE:
	_install_frappe_stand_in()

import frappe


def _user_on_update_hooks() -> list[str]:
	"""The `on_update` handlers of User in hooks.py, read from the source."""
	tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets
		):
			events = ast.literal_eval(node.value)
			handlers = events.get("User", {}).get("on_update", [])
			return [handlers] if isinstance(handlers, str) else list(handlers)
	return []


def _call(path: str, doc) -> None:
	module, function = path.rsplit(".", 1)
	getattr(importlib.import_module(module), function)(doc, "on_update")


class _Company:
	"""The test company: an administrator and a member, changed the way the administrator does it."""

	def add(self, user: str, role: str):
		if REAL_FRAPPE:
			from platform_core.identity.tests import helpers

			helpers.ensure_user(user)
			doc = frappe.get_doc("User", user)
			doc.set("roles", [])
			doc.append("roles", {"role": role})
			doc.save(ignore_permissions=True)
			return
		self.users = getattr(self, "users", {})
		self.users[user] = [role]

	def open(self, user: str):
		"""The administrator opens the member's form."""
		if REAL_FRAPPE:
			return frappe.get_doc("User", user)
		roles = [_Dict(role=role) for role in self.users[user]]
		before = _StandInUser(doctype="User", name=user, roles=copy.deepcopy(roles))
		return _StandInUser(doctype="User", name=user, roles=roles, _before=before, _saved=True)

	def pick_role(self, doc, role: str) -> None:
		"""The administrator replaces the member's role on the open form."""
		if REAL_FRAPPE:
			doc.set("roles", [])
			doc.append("roles", {"role": role})
			return
		doc.roles = [_Dict(role=role)]

	def save(self, doc) -> None:
		if REAL_FRAPPE:
			doc.save()
			return
		for path in _user_on_update_hooks():
			if path == HOOK_PATH:  # The other handlers need Redis and the shell cache.
				_call(path, doc)
		self.users[doc.name] = [row.role for row in doc.roles]

	def roles(self, user: str) -> list[str]:
		if REAL_FRAPPE:
			return sorted(frappe.get_roles(user))
		return sorted(self.users[user])


def _history(member: str) -> list[dict]:
	if REAL_FRAPPE:
		return frappe.get_all(
			HISTORY,
			filters={"member": member},
			fields=[
				"organization",
				"site",
				"member",
				"changed_by",
				"changed_at",
				"old_roles",
				"new_roles",
				"added_roles",
				"removed_roles",
			],
			order_by="creation asc",
		)
	return [row for row in frappe.db.rows if row.get("member") == member]


class TestCC36RoleChangeHistory(unittest.TestCase):
	def setUp(self):
		self.company = _Company()
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			for role in (VIEWER_ROLE, EDITOR_ROLE):
				if not frappe.db.exists("Role", role):
					frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 0}).insert()
			self.addCleanup(frappe.db.rollback)
		else:
			frappe.db.rows.clear()
		saved_conf = frappe.conf.get("keycloak_organization_id")
		frappe.conf["keycloak_organization_id"] = COMPANY
		self.addCleanup(frappe.conf.__setitem__, "keycloak_organization_id", saved_conf)
		self.company.add(ADMIN, ADMIN_ROLE)
		self.company.add(MEMBER, VIEWER_ROLE)
		if REAL_FRAPPE:
			frappe.db.delete(HISTORY, {"member": MEMBER})
			frappe.set_user(ADMIN)
		else:
			frappe.session = _Dict(user=ADMIN, sid=ADMIN_SID)

	def test_direct_creation_is_denied(self):
		from platform_core.access.role_history import may_record

		forged = types.SimpleNamespace(changed_by=frappe.session.user, is_new=lambda: True)
		self.assertFalse(may_record(forged))

	def test_role_history_is_read_only(self):
		path = PACKAGE / "access/doctype/plt_role_change/plt_role_change.json"
		permissions = json.loads(path.read_text(encoding="utf-8"))["permissions"]
		self.assertTrue(permissions)
		for row in permissions:
			for action in ("write", "create", "delete"):
				self.assertEqual(row[action], 0)

	def test_role_history_runs_on_user_update(self):
		self.assertIn(HOOK_PATH, _user_on_update_hooks())

	def test_cc_36_a_edit_role_shows_company_accounts_time_and_roles(self):
		from frappe.utils import now_datetime

		started = now_datetime() - timedelta(seconds=1)
		doc = self.company.open(MEMBER)
		self.company.pick_role(doc, EDITOR_ROLE)
		self.company.save(doc)

		self.assertEqual(self.company.roles(MEMBER).count(EDITOR_ROLE), 1)
		history = _history(MEMBER)
		self.assertEqual(len(history), 1)
		change = history[0]
		self.assertEqual(change["organization"], COMPANY)
		self.assertEqual(change["site"], frappe.local.site)
		self.assertEqual(change["member"], MEMBER)
		self.assertEqual(change["changed_by"], ADMIN)
		changed_at = change["changed_at"]
		if isinstance(changed_at, str):
			changed_at = datetime.fromisoformat(changed_at)
		self.assertGreaterEqual(changed_at, started)
		self.assertLessEqual(changed_at, now_datetime() + timedelta(seconds=1))
		self.assertEqual(change["old_roles"], VIEWER_ROLE)
		self.assertEqual(change["new_roles"], EDITOR_ROLE)
		self.assertEqual(change["added_roles"], EDITOR_ROLE)
		self.assertEqual(change["removed_roles"], VIEWER_ROLE)
		# Out of scope: the administrator's session key is never stored.
		self.assertNotIn(ADMIN_SID, repr(change))
		self.assertFalse({"sid", "session", "session_key"} & set(change))

	def test_cc_36_b_cancelled_role_pick_is_not_recorded(self):
		doc = self.company.open(MEMBER)
		self.company.pick_role(doc, EDITOR_ROLE)
		# The administrator cancels: the form is closed without saving.
		del doc

		self.assertEqual(_history(MEMBER), [])
		self.assertEqual(self.company.roles(MEMBER).count(EDITOR_ROLE), 0)
		self.assertIn(VIEWER_ROLE, self.company.roles(MEMBER))

		# Saving the form again with the same role is no role change either.
		same = self.company.open(MEMBER)
		self.company.save(same)
		self.assertEqual(_history(MEMBER), [])


if __name__ == "__main__":
	unittest.main()
