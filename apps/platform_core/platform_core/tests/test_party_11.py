# SPDX-License-Identifier: MIT
"""PARTY-11 (CC-P599): merge duplicate people only after a person confirms the preview.

Expected behaviour comes from the task:

- A: open relations are not lost.
- B: requests without the rights, and requests with a stale preview, are refused.
- Frappe's own Contact merge (`rename_doc(merge=True)`, Frappe 16.68 `model/rename_doc.py:109-210`)
  does the merge; a lost connection rolls back and a merge without a preview is refused.

The tests enter through the open SDK contract (`platform_core.sdk`). The real `platform_core.party`
code runs. Only the Frappe site is an in-memory stand-in per company. All data is made up (`party_11`).
"""

import copy
import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CLERK, READER, EDITOR = (f"party11.{role}@example.test" for role in ("clerk", "reader", "editor"))
RIGHTS = {CLERK: {"read", "write", "delete"}, READER: {"read"}, EDITOR: {"read", "write"}}


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


class _TimestampMismatchError(_ValidationError):
	pass


class _ConnectionLostError(Exception):
	pass


if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))
sdk = importlib.import_module("platform_core.sdk")


class FakeDoc(dict):
	def __init__(self, site, row):
		super().__init__(copy.deepcopy(row))
		self.site, self.name = site, row["name"]

	def append(self, table, row):
		self.setdefault(table, []).append(dict(row))

	def set(self, field, field_value):
		self[field] = field_value

	def save(self):
		self["modified"] += 1
		self.site.state["Contact"][self.name] = copy.deepcopy(dict(self))


class FakeSite:
	"""One company site. `Sales Order` holds a Link and `Communication` a Dynamic Link to Contact."""

	def __init__(self, company):
		self.session = types.SimpleNamespace(user=CLERK)
		self.flags = types.SimpleNamespace()
		self.allow_rename, self.fail_rename, self.rollbacks = 1, False, []
		self.state = {
			"DocType": {},
			"Contact": {},
			"PLT Party Role": {},
			"Sales Order": {},
			"Communication": {},
		}
		self.db = types.SimpleNamespace(
			exists=lambda doctype, name: name in self.state[doctype],
			savepoint=self._savepoint,
			rollback=self._rollback,
			release_savepoint=lambda name: None,
			delete=lambda doctype, name: self.state[doctype].pop(name, None),
		)
		self.company = company

	def add_contact(self, name, **values):
		self.state["Contact"][name] = {"name": name, "modified": 1, "first_name": name, **values}

	def _savepoint(self, name):
		self.saved = copy.deepcopy(self.state)

	def _rollback(self, save_point=None):
		self.rollbacks.append(save_point)
		self.state = copy.deepcopy(self.saved)

	def has_permission(self, doctype, right, doc=None):
		return right in RIGHTS.get(self.session.user, set()) and (doc is None or doc in self.state[doctype])

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			row = doctype
			return types.SimpleNamespace(
				db_insert=lambda: self.state[row["doctype"]].update({row["name"]: row})
			)
		return FakeDoc(self, self.state[doctype][name])

	def get_all(self, doctype, *, filters, pluck, order_by, limit_start, limit_page_length):
		rows = [
			row for row in self.state[doctype].values() if all(row.get(k) == v for k, v in filters.items())
		]
		return [row[pluck] for row in rows[limit_start : limit_start + limit_page_length]]

	def get_meta(self, doctype):
		return types.SimpleNamespace(allow_rename=self.allow_rename)

	def rename_doc(self, doctype, old, new, merge=False):
		if not (
			merge
			and self.has_permission(doctype, "write", old)
			and self.has_permission(doctype, "write", new)
		):
			raise _PermissionError("You need write permission to merge")
		for row in self.state["PLT Party Role"].values():
			row["contact"] = new if row["contact"] == old else row["contact"]
		for row in self.state["Sales Order"].values():
			row["contact_person"] = new if row["contact_person"] == old else row["contact_person"]
		if self.fail_rename:
			raise _ConnectionLostError("Lost connection to MySQL server during query")
		for row in self.state["Communication"].values():
			row["link_name"] = (
				new if row["link_doctype"] == doctype and row["link_name"] == old else row["link_name"]
			)
		del self.state[doctype][old]

	def throw(self, message, exc=_ValidationError):
		raise exc(message)


class _FrappeProxy(types.ModuleType):
	ValidationError, PermissionError = _ValidationError, _PermissionError
	TimestampMismatchError = _TimestampMismatchError
	site = None

	def __getattr__(self, attr):
		return (lambda text, context=None: text) if attr == "_" else getattr(type(self).site, attr)


FRAPPE = _FrappeProxy("frappe")


@contextmanager
def on_site(site):
	_FrappeProxy.site = site
	with patch.dict(sys.modules, {"frappe": FRAPPE}):
		party = importlib.import_module("platform_core.party")
		with patch.object(party, "frappe", FRAPPE), patch.object(party, "_", FRAPPE._):
			yield party


class TestParty11(unittest.TestCase):
	def setUp(self):
		self.site, self.other_site = FakeSite("party_11 company A"), FakeSite("party_11 company B")
		self.site.add_contact(
			"Ada Demir-2",
			address="ADDR-1",
			links=[{"link_doctype": "Customer", "link_name": "CUST-2"}],
			email_ids=[{"email_id": "ada.old@party11.test"}, {"email_id": "ada@party11.test"}],
			phone_nos=[{"phone": "TEST-PHONE-A"}],
		)
		self.site.add_contact(
			"Ada Demir",
			links=[{"link_doctype": "Supplier", "link_name": "SUP-1"}],
			email_ids=[{"email_id": "ada@party11.test"}],
		)
		self.site.state["Sales Order"]["SO-1"] = {"name": "SO-1", "contact_person": "Ada Demir-2"}
		self.site.state["Communication"]["COM-1"] = {"link_doctype": "Contact", "link_name": "Ada Demir-2"}
		self.other_site.add_contact("Ada Demir")
		with on_site(self.site) as party:
			sdk.mark_as_customer("Ada Demir-2")
			self.source_role = party.role_record_name("Ada Demir-2", "Customer")
			self.target_role = party.role_record_name("Ada Demir", "Customer")

	def preview(self, site=None):
		with on_site(site or self.site):
			return sdk.preview_party_merge("Ada Demir-2", "Ada Demir")

	def merge(self, token, site=None):
		with on_site(site or self.site):
			return sdk.merge_parties("Ada Demir-2", "Ada Demir", token)

	def test_preview_includes_roles_beyond_the_first_page(self):
		roles = self.site.state["PLT Party Role"]
		for number in range(101):
			roles[f"test-{number}"] = {"contact": "Ada Demir-2", "role": f"test-{number}"}
		kept = {role for kind, role in self.preview().kept if kind == "roles"}
		self.assertEqual(kept, {"Customer", *(f"test-{n}" for n in range(101))})

	def test_dated_organization_links_keep_their_role_and_dates(self):
		"""PARTY-03 (CC-P591) stores a role and dates on the link row; a merge must not drop them."""
		with on_site(self.site):
			affiliation = importlib.import_module("platform_core.party_affiliation")
		details = (affiliation.ROLE, affiliation.VALID_FROM, affiliation.VALID_TO)
		buyer, manager_link = (
			{"link_doctype": "Supplier", "link_name": "SUP-1", **dict(zip(details, values, strict=True))}
			for values in (("Buyer", "2024-01-01", "2024-12-31"), ("Manager", "2025-02-01", None))
		)
		self.site.state["Contact"]["Ada Demir-2"]["links"] = [buyer, manager_link]
		preview = self.preview()
		self.assertEqual(
			[label for kind, label in preview.kept if kind == "links"],
			["Supplier/SUP-1/Buyer/2024-01-01/2024-12-31", "Supplier/SUP-1/Manager/2025-02-01"],
		)
		self.merge(preview.token)
		links = self.site.state["Contact"]["Ada Demir"]["links"]
		self.assertEqual(links[0], {"link_doctype": "Supplier", "link_name": "SUP-1"})
		self.assertEqual(
			[{k: v for k, v in row.items() if v} for row in links[1:]],
			[{k: v for k, v in row.items() if v} for row in (buyer, manager_link)],
		)

	def test_open_relations_are_kept(self):
		before = copy.deepcopy(self.site.state)
		preview = self.preview()
		self.assertEqual(self.site.state, before)
		self.assertEqual(
			set(preview.kept),
			{
				("links", "Customer/CUST-2"),
				("email_ids", "ada.old@party11.test"),
				("phone_nos", "TEST-PHONE-A"),
				("fields", "address"),
				("roles", "Customer"),
			},
		)
		self.assertEqual(self.merge(preview.token), preview)
		contacts = self.site.state["Contact"]
		self.assertNotIn("Ada Demir-2", contacts)
		target = contacts["Ada Demir"]
		self.assertEqual(
			[(row["link_doctype"], row["link_name"]) for row in target["links"]],
			[("Supplier", "SUP-1"), ("Customer", "CUST-2")],
		)
		self.assertEqual(
			[row["email_id"] for row in target["email_ids"]], ["ada@party11.test", "ada.old@party11.test"]
		)
		self.assertEqual(
			(target["phone_nos"][0]["phone"], target["address"]), ("TEST-PHONE-A", "ADDR-1")
		)
		self.assertEqual(
			self.site.state["PLT Party Role"],
			{
				self.target_role: {
					"doctype": "PLT Party Role",
					"name": self.target_role,
					"contact": "Ada Demir",
					"role": "Customer",
				}
			},
		)
		self.assertEqual(self.site.state["Sales Order"]["SO-1"]["contact_person"], "Ada Demir")
		self.assertEqual(self.site.state["Communication"]["COM-1"]["link_name"], "Ada Demir")
		self.assertEqual(self.other_site.state["Contact"].keys(), {"Ada Demir"})

	def test_unauthorized_and_stale_requests_are_refused(self):
		token = self.preview().token
		before = copy.deepcopy(self.site.state)
		for user in (READER, EDITOR, "party11.outsider@example.test", "Guest"):
			self.site.session.user = user
			with self.assertRaises(_PermissionError):
				self.merge(token)
		self.site.session.user = CLERK
		# The other company's site has no such records to merge.
		with self.assertRaises(_PermissionError):
			self.merge(token, self.other_site)
		for wrong in ("", None, "0" * 64):
			with self.assertRaises(_ValidationError):
				self.merge(wrong)
		# A change after the preview makes it stale.
		self.site.state["Contact"]["Ada Demir"]["modified"] += 1
		with self.assertRaises(_TimestampMismatchError):
			self.merge(token)
		self.site.state["Contact"]["Ada Demir"]["modified"] -= 1
		self.site.flags.in_import = True
		with self.assertRaises(_ValidationError):
			self.merge(token)
		self.assertEqual(self.site.state, before)

	def test_lost_connection_rolls_back_and_doctype_must_allow_merge(self):
		token = self.preview().token
		before = copy.deepcopy(self.site.state)
		self.site.fail_rename = True
		with self.assertRaises(_ConnectionLostError):
			self.merge(token)
		self.assertEqual((self.site.state, self.site.rollbacks), (before, ["plt_party_merge"]))
		self.site.fail_rename, self.site.allow_rename = False, 0
		with self.assertRaises(_ValidationError):
			self.preview()
		with self.assertRaises(_ValidationError):
			self.merge(token)
		self.assertEqual(self.site.state, before)


if __name__ == "__main__":
	unittest.main()
