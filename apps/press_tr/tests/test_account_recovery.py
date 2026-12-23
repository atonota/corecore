"""G-163: email access alone does not recover an account; a recovery request opens a review record.

Expected behaviour comes from the G-163 gap table (AJA-354, rows 3, 5 and 11):
- a recovery request only records a review; it never changes Keycloak credentials or signs anyone in;
- the answer is the same for a known and an unknown address;
- a person other than the account owner decides, with a written note, and a decision is final.
"""

import ast
import json
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
DOCTYPE = APP / "press_identity/doctype/ptr_recovery_review/ptr_recovery_review.json"
FIXTURES = APP / "fixtures"
SETUP_STEP = "press_tr.press_identity.recovery.ensure_reviewer_role"
REVIEWER = "Recovery Reviewer"
# AJA-4336: fixtures of these DocTypes can open a role or give a permission.
ROLE_OPENING_DOCTYPES = frozenset(
	{
		"Role",
		"Has Role",
		"Role Profile",
		"Custom Role",
		"DocPerm",
		"Custom DocPerm",
		"User Permission",
		"User",
	}
)


UNREADABLE = "<unreadable>"


def _fixture_names(entries):
	"""Return the DocType names of fixture entries. A name or a "dt" or "doctype" key is read."""
	names = set()
	for entry in entries:
		name = entry if isinstance(entry, str) else None
		if isinstance(entry, dict):
			name = entry.get("dt") or entry.get("doctype")
		names.add(name if isinstance(name, str) else UNREADABLE)
	return names


def _literal(node):
	try:
		return ast.literal_eval(node)
	except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
		return UNREADABLE


def _is_fixtures(node):
	return isinstance(node, ast.Name) and node.id == "fixtures"


def _defines_fixtures(node):
	"""Tell whether a def, a class or an except clause puts another object under the name `fixtures`."""
	definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)
	return isinstance(node, definitions) and node.name == "fixtures"


def _only_fixture_list(hooks_source):
	"""Return the `fixtures` list of a hooks.py source, or None when it cannot be trusted.

	The list is trusted only when `fixtures` is named once in the whole file,
	in a plain top level assignment of a literal list. Any later change returns None.
	"""
	tree = ast.parse(hooks_source)
	uses = [node for node in ast.walk(tree) if _is_fixtures(node) or _defines_fixtures(node)]
	assignments = [
		node
		for node in tree.body
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and _is_fixtures(node.targets[0])
	]
	if len(uses) != 1 or len(assignments) != 1:
		return None
	fixture_list = _literal(assignments[0].value)
	return fixture_list if isinstance(fixture_list, list) else None


def _role_opening_fixtures(hooks_source):
	"""Return the fixture DocTypes in a hooks.py source that can open a role or give a permission.

	Every place that sets or changes `fixtures` is read: assignments (also inside if or try blocks),
	annotated and augmented assignments, and append, extend and insert calls.
	An assignment that also binds another name to the list is not read.
	A text that stands alone on its line, such as a docstring, is not a use.
	Any use that cannot be read as a literal is reported as "<unreadable>".
	"""
	entries = []
	read = set()  # ids of the `fixtures` names that were read as a literal

	def add_list(fixture_list):
		entries.extend(fixture_list if isinstance(fixture_list, (list, tuple)) else [UNREADABLE])

	tree = ast.parse(hooks_source)
	for node in ast.walk(tree):
		if isinstance(node, ast.Assign) and any(_is_fixtures(target) for target in node.targets):
			# AJA-4647: `fixtures = shared = []` puts a second name on the list. That name can
			# add a role later, so the assignment is left unread and reported below.
			if len(node.targets) == 1:
				read.add(id(node.targets[0]))
				add_list(_literal(node.value))
		elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and _is_fixtures(node.target):
			if isinstance(node, ast.AugAssign) and not isinstance(node.op, ast.Add):
				continue
			read.add(id(node.target))
			if node.value is not None:
				add_list(_literal(node.value))
		elif (
			isinstance(node, ast.Call)
			and isinstance(node.func, ast.Attribute)
			and _is_fixtures(node.func.value)
		):
			arguments = {"append": 1, "extend": 1, "insert": 2}.get(node.func.attr)
			if arguments is None or len(node.args) != arguments or node.keywords:
				continue
			fixture_entry = _literal(node.args[-1])
			read.add(id(node.func.value))
			if node.func.attr in {"append", "insert"}:
				entries.append(fixture_entry)
			else:
				add_list(fixture_entry)
	# AJA-4647: a text that stands alone on its line (a docstring) sets nothing, so it is not a use.
	alone = {
		id(node.value)
		for node in ast.walk(tree)
		if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
	}
	for node in ast.walk(tree):
		# Any other use (tuple targets, subscripts, reads, imports) cannot be checked.
		# AJA-4647: a star import, a `.fixtures` attribute or any text holding "fixtures"
		# (globals(), vars(), setattr() or exec()) can also set fixtures, so it cannot be checked.
		# A call that passes a value named `fixtures` (globals().update(fixtures=...)) is the same.
		if (
			(_is_fixtures(node) and id(node) not in read)
			or _defines_fixtures(node)
			or (isinstance(node, ast.alias) and (node.asname or node.name) in {"fixtures", "*"})
			or (isinstance(node, ast.Attribute) and node.attr == "fixtures")
			or (isinstance(node, ast.keyword) and node.arg == "fixtures")
			or (
				isinstance(node, ast.Constant)
				and isinstance(node.value, str)
				and "fixtures" in node.value
				and id(node) not in alone
			)
		):
			entries.append(UNREADABLE)
	return [name for name in _fixture_names(entries) if name == UNREADABLE or name in ROLE_OPENING_DOCTYPES]


def _framework(
	user=None, link=None, open_review=False, session_user="reviewer@example.test", roles=(REVIEWER,)
):
	framework = Mock()
	framework.session = SimpleNamespace(user=session_user)
	# Administrator receives every role from frappe.get_roles, so the stand-in does the same.
	framework.get_roles.side_effect = lambda user=None: (
		[REVIEWER, "System Manager", "Administrator"] if session_user == "Administrator" else list(roles)
	)

	def get_value(doctype, filters, field):
		if doctype == "User":
			return user
		if doctype == "PTR Identity Link":
			return link if isinstance(filters, dict) else user
		raise AssertionError(doctype)

	framework.db.get_value.side_effect = get_value
	framework.db.exists.return_value = open_review
	framework.throw.side_effect = PermissionError
	# Stand-in for frappe.utils.get_datetime: both "2026-11-20 10:00:00" and "2026-11-20T10:00:00" parse.
	framework.utils.get_datetime.side_effect = lambda value: (
		value if isinstance(value, datetime) else datetime.fromisoformat(value)
	)
	return framework


class RecoveryRequestTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import recovery

		self.recovery = recovery

	def test_request_opens_review_record_and_changes_nothing_else(self):
		framework = _framework(user="customer@example.test", link="link-1")
		with patch.object(self.recovery, "frappe", framework):
			self.recovery.open_review("  Customer@Example.test ")
		framework.db.get_value.assert_any_call("User", {"email": "customer@example.test"}, "name")
		framework.get_doc.assert_called_once()
		record = framework.get_doc.call_args.args[0]
		self.assertEqual(record["doctype"], "PTR Recovery Review")
		self.assertEqual(record["identity_link"], "link-1")
		self.assertEqual(record["status"], "Open")
		framework.get_doc.return_value.insert.assert_called_once_with(ignore_permissions=True)
		framework.sendmail.assert_not_called()
		framework.db.set_value.assert_not_called()
		framework.delete_doc.assert_not_called()

	def test_recovery_module_cannot_reach_keycloak_or_sessions(self):
		tree = ast.parse((APP / "press_identity/recovery.py").read_text(encoding="utf-8"))
		imported = set()
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				imported.update(alias.name for alias in node.names)
			elif isinstance(node, ast.ImportFrom):
				imported.add(node.module or "")
		self.assertEqual(imported, {"frappe"})

	def test_unknown_or_unlinked_address_opens_nothing(self):
		for user, link, email in (
			(None, None, "nobody@example.test"),
			("customer@example.test", None, "customer@example.test"),
			(None, None, "not-an-address"),
			(None, None, ""),
		):
			with self.subTest(email=email):
				framework = _framework(user=user, link=link)
				with patch.object(self.recovery, "frappe", framework):
					self.recovery.open_review(email)
				framework.get_doc.assert_not_called()

	def test_second_request_does_not_stack_open_reviews(self):
		framework = _framework(user="customer@example.test", link="link-1", open_review=True)
		with patch.object(self.recovery, "frappe", framework):
			self.recovery.open_review("customer@example.test")
		framework.db.exists.assert_called_once_with(
			"PTR Recovery Review", {"identity_link": "link-1", "status": "Open"}
		)
		framework.get_doc.assert_not_called()


class RecoveryRequestQueueTest(unittest.TestCase):
	# AJA-505: the account lookup ran inside the request. An address with an account took
	# more queries than one without, so the answer time showed who has an account.
	def setUp(self):
		from press_tr.press_identity import recovery

		self.recovery = recovery

	def test_request_does_the_same_work_for_every_address(self):
		calls = []
		for user, link, email in (
			("customer@example.test", "link-1", "customer@example.test"),
			("customer@example.test", None, "customer@example.test"),
			(None, None, "nobody@example.test"),
		):
			with self.subTest(email=email, link=link):
				framework = _framework(user=user, link=link)
				with patch.object(self.recovery, "frappe", framework):
					self.recovery.request_review(f"  {email} ")
				# The request itself never looks up the account and never writes a record.
				framework.db.get_value.assert_not_called()
				framework.db.exists.assert_not_called()
				framework.get_doc.assert_not_called()
				framework.enqueue.assert_called_once()
				calls.append(framework.enqueue.call_args)
		job = calls[0]
		self.assertEqual(job.args, ("press_tr.press_identity.recovery.open_review",))
		self.assertEqual(job.kwargs["email"], "customer@example.test")
		self.assertEqual(calls[1], calls[0])
		self.assertEqual(
			{key: value for key, value in calls[2].kwargs.items() if key != "email"},
			{key: value for key, value in job.kwargs.items() if key != "email"},
		)

	def test_request_does_not_queue_an_unbounded_address(self):
		framework = _framework()
		with patch.object(self.recovery, "frappe", framework):
			self.recovery.request_review("a" * 10_000 + "@example.test")
		queued = framework.enqueue.call_args.kwargs["email"]
		# The stored job stays small, and the background job still rejects the long address.
		self.assertEqual(len(queued), self.recovery.MAX_EMAIL_LENGTH + 1)

	def test_recovery_route_queues_the_request(self):
		tree = ast.parse((APP / "api/account.py").read_text(encoding="utf-8"))
		route = next(
			node
			for node in ast.walk(tree)
			if isinstance(node, ast.FunctionDef) and node.name == "request_recovery"
		)
		called = {
			node.func.id
			for node in ast.walk(route)
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
		}
		self.assertIn("request_review", called)
		self.assertNotIn("open_review", called)


class RecoveryDecisionTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import recovery

		self.recovery = recovery

	def _doc(self, status, before=None, note="Identity confirmed by phone call."):
		previous = (
			SimpleNamespace(
				status=before, review_note="", identity_link="link-1", reviewed_by=None, reviewed_at=None
			)
			if before
			else None
		)
		return SimpleNamespace(
			status=status,
			review_note=note,
			identity_link="link-1",
			reviewed_by=None,
			reviewed_at=None,
			get_doc_before_save=lambda: previous,
		)

	def _check(self, doc, session_user="reviewer@example.test", roles=(REVIEWER,)):
		framework = _framework(user="customer@example.test", session_user=session_user, roles=roles)
		with (
			patch.object(self.recovery, "frappe", framework),
			patch.object(self.recovery, "_", lambda text, context=None: text),
		):
			self.recovery.check_decision(doc)
		return framework

	def test_new_record_must_start_open(self):
		self._check(self._doc("Open"))
		for status in ("Approved", "Rejected"):
			with self.subTest(status=status), self.assertRaises(PermissionError):
				self._check(self._doc(status))

	def test_reviewer_decides_with_note(self):
		for status in ("Approved", "Rejected"):
			with self.subTest(status=status):
				doc = self._doc(status, before="Open")
				framework = self._check(doc)
				self.assertEqual(doc.reviewed_by, "reviewer@example.test")
				self.assertIs(doc.reviewed_at, framework.utils.now_datetime.return_value)

	def test_owner_guest_or_empty_note_cannot_decide(self):
		cases = (
			(self._doc("Approved", before="Open"), "customer@example.test"),
			(self._doc("Approved", before="Open"), "Guest"),
			(self._doc("Approved", before="Open", note="  "), "reviewer@example.test"),
		)
		for doc, user in cases:
			with self.subTest(user=user, note=doc.review_note), self.assertRaises(PermissionError):
				self._check(doc, session_user=user)

	def test_system_manager_without_reviewer_role_cannot_decide(self):
		# AJA-421, acceptance 1: System Manager alone is not enough to approve a recovery request.
		for roles in (("System Manager",), ()):
			for status in ("Approved", "Rejected"):
				doc = self._doc(status, before="Open")
				with self.subTest(roles=roles, status=status), self.assertRaises(PermissionError):
					self._check(doc, session_user="manager@example.test", roles=roles)
				self.assertIsNone(doc.reviewed_by)
				self.assertIsNone(doc.reviewed_at)

	def test_reviewer_role_approves_another_persons_request(self):
		# AJA-421, acceptance 2.
		doc = self._doc("Approved", before="Open")
		framework = self._check(doc, session_user="reviewer@example.test", roles=(REVIEWER,))
		self.assertEqual(doc.reviewed_by, "reviewer@example.test")
		self.assertIs(doc.reviewed_at, framework.utils.now_datetime.return_value)
		framework.get_roles.assert_called_with("reviewer@example.test")

	def test_owner_with_reviewer_role_cannot_approve_own_request(self):
		# AJA-421, acceptance 3: the role does not lift the owner rule.
		doc = self._doc("Approved", before="Open")
		with self.assertRaises(PermissionError):
			self._check(doc, session_user="customer@example.test", roles=(REVIEWER, "System Manager"))
		self.assertIsNone(doc.reviewed_by)

	def test_administrator_cannot_decide(self):
		# Administrator holds every role and is a shared account, so the decision would have no named reviewer.
		doc = self._doc("Approved", before="Open")
		with self.assertRaises(PermissionError):
			self._check(doc, session_user="Administrator")
		self.assertIsNone(doc.reviewed_by)

	def test_reviewer_role_name_is_one_constant(self):
		self.assertEqual(self.recovery.REVIEWER_ROLE, REVIEWER)

	def test_require_reviewer_returns_the_named_reviewer(self):
		doc = self._doc("Approved", before="Open")
		framework = _framework(user="customer@example.test")
		with (
			patch.object(self.recovery, "frappe", framework),
			patch.object(self.recovery, "_", lambda text, context=None: text),
		):
			self.assertEqual(self.recovery.require_reviewer(doc), "reviewer@example.test")
		for user, roles in (
			("Guest", (REVIEWER,)),
			("Administrator", (REVIEWER,)),
			("manager@example.test", ("System Manager",)),
			("customer@example.test", (REVIEWER,)),
		):
			framework = _framework(user="customer@example.test", session_user=user, roles=roles)
			with (
				self.subTest(user=user),
				patch.object(self.recovery, "frappe", framework),
				patch.object(self.recovery, "_", lambda text, context=None: text),
				self.assertRaises(PermissionError),
			):
				self.recovery.require_reviewer(doc)

	def test_decision_is_final(self):
		for before, after in (("Approved", "Open"), ("Rejected", "Approved"), ("Approved", "Rejected")):
			with self.subTest(before=before, after=after), self.assertRaises(PermissionError):
				self._check(self._doc(after, before=before))
		for before in ("Approved", "Rejected"):
			doc = self._doc(before, before=before, note="Changed later.")
			with self.subTest(edit=before), self.assertRaises(PermissionError):
				self._check(doc)


class RecoveryRecordFreezeTest(unittest.TestCase):
	"""AJA-402: a decided record must not change through any API write.

	Frappe applies `read_only` only in the desk form. `frappe.client.set_value` and
	`frappe.client.save` load the stored record, change the given field and save it,
	so the controller check is the only guard. These tests replay that path.
	"""

	STORED: ClassVar[dict[str, str]] = {
		"identity_link": "link-1",
		"status": "Approved",
		"requested_at": "2026-11-20 10:00:00",
		"review_note": "Identity confirmed by phone call.",
		"reviewed_by": "reviewer@example.test",
		"reviewed_at": "2026-11-21 09:00:00",
	}

	def setUp(self):
		from press_tr.press_identity import recovery

		self.recovery = recovery

	def _set_value_through_api(self, stored, field, value, session_user="reviewer@example.test"):
		# Same steps as frappe.client.set_value: read the stored record, change one field, save.
		previous = SimpleNamespace(**stored)
		doc = SimpleNamespace(**stored, get_doc_before_save=lambda: previous)
		setattr(doc, field, value)
		owners = {"link-1": "customer@example.test", "link-own": "attacker@example.test"}
		framework = _framework(session_user=session_user)
		framework.db.get_value.side_effect = lambda doctype, name, column: owners.get(name)
		with (
			patch.object(self.recovery, "frappe", framework),
			patch.object(self.recovery, "_", lambda text, context=None: text),
		):
			self.recovery.check_decision(doc)
		return doc

	def test_api_cannot_change_any_field_of_a_decided_record(self):
		changes = {
			"identity_link": "link-own",
			"reviewed_by": "someone-else@example.test",
			"reviewed_at": "2026-11-22 08:00:00",
			"requested_at": "2026-11-22 08:00:00",
		}
		for status in ("Approved", "Rejected"):
			for field, value in changes.items():
				with self.subTest(status=status, field=field), self.assertRaises(PermissionError):
					self._set_value_through_api(self.STORED | {"status": status}, field, value)

	def test_owner_cannot_approve_their_own_request_indirectly(self):
		# A System Manager approves another person's request, then points the
		# approved record at their own identity. The record must stay unchanged.
		with self.assertRaises(PermissionError):
			self._set_value_through_api(
				self.STORED, "identity_link", "link-own", session_user="attacker@example.test"
			)

	def test_open_record_keeps_its_identity_and_review_fields(self):
		stored = self.STORED | {"status": "Open", "review_note": "", "reviewed_by": None, "reviewed_at": None}
		for field, value in (
			("identity_link", "link-own"),
			("requested_at", "2026-11-22 08:00:00"),
			("reviewed_by", "reviewer@example.test"),
			("reviewed_at", "2026-11-22 08:00:00"),
		):
			with self.subTest(field=field), self.assertRaises(PermissionError):
				self._set_value_through_api(stored, field, value)
		doc = self._set_value_through_api(stored, "review_note", "Called the customer.")
		self.assertEqual(doc.review_note, "Called the customer.")

	def test_resaving_a_decided_record_without_changes_is_allowed(self):
		doc = self._set_value_through_api(self.STORED, "review_note", self.STORED["review_note"])
		self.assertEqual(doc.reviewed_by, "reviewer@example.test")

	def test_dates_compare_by_value_not_by_text(self):
		# The database returns a datetime. An API client may send it back in Frappe form or in ISO form
		# with "T". Both name the same moment, so the decision goes through (orchestrator test, AJA-410).
		stored = self.STORED | {
			"status": "Open",
			"review_note": "",
			"reviewed_by": None,
			"reviewed_at": None,
			"requested_at": datetime(2026, 11, 20, 10, 0, 0, 123456),
		}
		for text in ("2026-11-20 10:00:00.123456", "2026-11-20T10:00:00.123456"):
			with self.subTest(text=text):
				previous = SimpleNamespace(**stored)
				doc = SimpleNamespace(**stored, get_doc_before_save=lambda: previous)
				doc.requested_at = text
				doc.status = "Approved"
				doc.review_note = "Identity confirmed by phone call."
				framework = _framework(session_user="reviewer@example.test")
				framework.db.get_value.side_effect = lambda doctype, name, column: "customer@example.test"
				with (
					patch.object(self.recovery, "frappe", framework),
					patch.object(self.recovery, "_", lambda text, context=None: text),
				):
					self.recovery.check_decision(doc)
				self.assertEqual(doc.reviewed_by, "reviewer@example.test")

	def test_a_different_date_is_still_a_change_in_either_form(self):
		stored = self.STORED | {"requested_at": datetime(2026, 11, 20, 10, 0)}
		for text in ("2026-11-22 08:00:00", "2026-11-22T08:00:00"):
			with self.subTest(text=text), self.assertRaises(PermissionError):
				self._set_value_through_api(stored, "requested_at", text)
		open_record = stored | {"status": "Open", "review_note": "", "reviewed_by": None, "reviewed_at": None}
		for text in ("2026-11-22 08:00:00", "2026-11-22T08:00:00"):
			with self.subTest(open_text=text), self.assertRaises(PermissionError):
				self._set_value_through_api(open_record, "requested_at", text)

	def test_new_record_cannot_arrive_already_reviewed(self):
		framework = _framework()
		doc = SimpleNamespace(
			identity_link="link-1",
			status="Open",
			requested_at="2026-11-20 10:00:00",
			review_note="",
			reviewed_by="reviewer@example.test",
			reviewed_at=None,
			get_doc_before_save=lambda: None,
		)
		with (
			patch.object(self.recovery, "frappe", framework),
			patch.object(self.recovery, "_", lambda text, context=None: text),
			self.assertRaises(PermissionError),
		):
			self.recovery.check_decision(doc)


class RecoveryRouteTest(unittest.TestCase):
	def test_route_is_rate_limited_guest_post_with_the_same_answer(self):
		tree = ast.parse((APP / "api/account.py").read_text(encoding="utf-8"))
		route = next(
			node
			for node in tree.body
			if isinstance(node, ast.FunctionDef) and node.name == "request_recovery"
		)
		decorators = [ast.unparse(item) for item in route.decorator_list]
		self.assertIn("frappe.whitelist(allow_guest=True, methods=['POST'])", decorators)
		self.assertIn("rate_limit_namespace('press_tr.api.account.request_recovery')", decorators)
		self.assertTrue(any(item.startswith("rate_limit(limit=") for item in decorators))
		returns = [ast.unparse(node.value) for node in ast.walk(route) if isinstance(node, ast.Return)]
		self.assertEqual(returns, ["{'received': True}"])
		calls = {ast.unparse(node.func) for node in ast.walk(route) if isinstance(node, ast.Call)}
		self.assertIn("request_review", calls)

	def test_review_doctype_is_desk_only_with_final_states(self):
		doc = json.loads(DOCTYPE.read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in doc["fields"]}
		self.assertEqual(doc["name"], "PTR Recovery Review")
		self.assertEqual(doc["module"], "Press Identity")
		# AJA-420 adds the two key removal states after Approved. Rejected and Completed are final.
		self.assertEqual(
			fields["status"]["options"].split("\n"),
			["Open", "Approved", "Rejected", "Removal Failed", "Completed"],
		)
		self.assertEqual(fields["status"]["default"], "Open")
		self.assertEqual(fields["identity_link"]["options"], "PTR Identity Link")
		for name in ("reviewed_by", "reviewed_at", "identity_link", "requested_at"):
			self.assertTrue(fields[name].get("read_only"), name)
		self.assertTrue(fields["identity_link"].get("set_only_once"))
		self.assertTrue(all(field.get("description") for field in doc["fields"]))
		roles = {permission["role"]: permission for permission in doc["permissions"]}
		self.assertEqual(set(roles), {"System Manager", REVIEWER})
		# AJA-421: System Manager only reads. Only the reviewer role writes the decision.
		manager = roles["System Manager"]
		self.assertTrue(manager.get("read"))
		for right in ("write", "create", "delete", "submit", "cancel", "amend"):
			self.assertFalse(manager.get(right), right)
		reviewer = roles[REVIEWER]
		for right in ("read", "write", "report"):
			self.assertTrue(reviewer.get(right), right)
		for right in ("create", "delete", "submit", "cancel", "amend"):
			self.assertFalse(reviewer.get(right), right)


class ReviewerRoleSetupTest(unittest.TestCase):
	"""AJA-421, AJA-857: a setup step opens the role, not a fixture.

	Frappe rewrites every fixture record on each migrate. The setup step opens the role
	only when it is missing and leaves an existing role alone.
	"""

	def setUp(self):
		from press_tr.press_identity import recovery

		self.recovery = recovery

	def _hooks(self):
		tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		return {
			node.targets[0].id: node.value
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}

	def _ensure(self, existing):
		framework = Mock()
		framework.db.exists.return_value = existing
		with patch.object(self.recovery, "frappe", framework):
			self.recovery.ensure_reviewer_role()
		return framework

	def test_no_fixture_opens_the_role(self):
		self.assertFalse((FIXTURES / "role.json").exists())
		if FIXTURES.exists():
			for path in FIXTURES.glob("*.json"):
				records = json.loads(path.read_text(encoding="utf-8"))
				self.assertNotIn(REVIEWER, {record.get("name") for record in records}, path.name)
		self.assertEqual([], _role_opening_fixtures((APP / "hooks.py").read_text(encoding="utf-8")))

	def test_fixture_check_catches_role_and_permission_fixtures(self):
		# AJA-4336: a fixture of any role or permission DocType must still fail the check above.
		for doctype in ("Role", "Custom DocPerm", "Has Role", "DocPerm", "Role Profile", "User Permission"):
			for entry in (repr(doctype), f"{{'dt': {doctype!r}}}", f"{{'doctype': {doctype!r}}}"):
				with self.subTest(entry=entry):
					source = f"fixtures = [{{'dt': 'Site Config Key'}}, {entry}]\n"
					self.assertEqual([doctype], _role_opening_fixtures(source))

	def test_fixture_check_allows_site_config_key(self):
		# AJA-1673 ships Site Config Key records. They describe config keys and open no role.
		source = "fixtures = [{'dt': 'Site Config Key', 'filters': [['key', 'in', ['plan_limit']]]}]\n"
		self.assertEqual([], _role_opening_fixtures(source))
		self.assertEqual([], _role_opening_fixtures("app_name = 'press_tr'\n"))

	def test_fixture_check_catches_roles_added_later(self):
		# AJA-4634: a role fixture added after the first assignment must still fail the check.
		cases = {
			"second assignment": "fixtures = [{'dt': 'Site Config Key'}]\nfixtures = [{'dt': 'Role'}]\n",
			"augmented assignment": "fixtures = []\nfixtures += [{'dt': 'Role'}]\n",
			"append": "fixtures = []\nfixtures.append('Role')\n",
			"extend": "fixtures = []\nfixtures.extend(['Has Role'])\n",
			"insert": "fixtures = []\nfixtures.insert(0, {'doctype': 'Custom DocPerm'})\n",
			"inside if": "fixtures = []\nif True:\n\tfixtures = ['Role']\n",
			"annotated assignment": "fixtures: list = ['Role']\n",
		}
		for name, source in cases.items():
			with self.subTest(case=name):
				self.assertTrue(_role_opening_fixtures(source), name)

	def test_fixture_check_refuses_every_use_it_cannot_read(self):
		cases = (
			"fixtures = []\nfixtures.append(make())\n",
			"fixtures = []\nfixtures += more()\n",
			"fixtures = []\nfixtures.sort()\n",
			"fixtures = []\nfixtures[0] = 'Role'\n",
			"fixtures = []\nfixtures = fixtures + extra\n",
			"from elsewhere import fixtures\n",
			"fixtures, other = [], []\n",
		)
		for source in cases:
			with self.subTest(source=source):
				self.assertIn("<unreadable>", _role_opening_fixtures(source))

	def test_fixture_check_refuses_dynamic_and_star_imports(self):
		# AJA-4647: these uses set fixtures without naming it, so the check cannot read them.
		cases = (
			"globals()['fixtures'] = ['Role']\n",
			"from baska_dosya import *\n",
			"vars()['fixtures'] = ['Role']\n",
			"exec(\"fixtures = ['Role']\")\n",
			"import sys\nsetattr(sys.modules[__name__], 'fixtures', ['Role'])\n",
			"import sys\nsys.modules[__name__].fixtures = ['Role']\n",
		)
		for source in cases:
			with self.subTest(source=source):
				self.assertIn("<unreadable>", _role_opening_fixtures(source))

	def test_fixture_check_fails_on_real_hooks_with_dynamic_additions(self):
		# AJA-4647: the real hooks.py with an unreadable addition at the end must fail the check.
		hooks_source = (APP / "hooks.py").read_text(encoding="utf-8")
		for addition in ("globals()['fixtures'] = ['Role']\n", "from press_tr.baska_dosya import *\n"):
			with self.subTest(addition=addition):
				self.assertIn("<unreadable>", _role_opening_fixtures(hooks_source + "\n" + addition))

	def test_fixture_check_keeps_harmless_additions(self):
		source = "fixtures = []\nfixtures.append('Country')\nfixtures += [{'doctype': 'Country'}]\n"
		self.assertEqual([], _role_opening_fixtures(source))

	def test_fixture_check_refuses_a_list_shared_with_another_name(self):
		# AJA-4647: a second name on the same list can add a role that the check never sees.
		for source in (
			"fixtures = shared = []\nshared.append('Role')\n",
			"shared = fixtures = []\nshared.append('Role')\n",
			"fixtures = shared = [{'dt': 'Site Config Key'}]\n",
		):
			with self.subTest(source=source):
				self.assertIn("<unreadable>", _role_opening_fixtures(source))

	def test_fixture_check_reads_one_entry_from_insert(self):
		# AJA-4647: insert adds one entry, as append does. A harmless entry must not fail the check.
		self.assertEqual([], _role_opening_fixtures("fixtures = []\nfixtures.insert(0, 'Country')\n"))
		self.assertEqual(
			[], _role_opening_fixtures("fixtures = []\nfixtures.insert(0, {'doctype': 'Country'})\n")
		)
		self.assertEqual(["Role"], _role_opening_fixtures("fixtures = []\nfixtures.insert(0, 'Role')\n"))
		self.assertEqual(
			["<unreadable>"], _role_opening_fixtures("fixtures = []\nfixtures.insert(0, make())\n")
		)

	def test_fixture_check_allows_a_text_that_stands_alone(self):
		# AJA-4647: a docstring is a text on its own line. It sets nothing, so it is not refused.
		hooks_source = (APP / "hooks.py").read_text(encoding="utf-8")
		for source in (
			'"""App fixtures."""\n' + hooks_source,
			hooks_source + '\n"""App fixtures."""\n',
			'"""App fixtures."""\nfixtures = [{"dt": "Site Config Key"}]\n',
			"def helper():\n\t'''Explain fixtures.'''\n",
		):
			with self.subTest(source=source[-60:]):
				self.assertEqual([], _role_opening_fixtures(source))
		with_role = '"""App fixtures."""\nfixtures = ["Role"]\n'
		self.assertEqual(["Role"], _role_opening_fixtures(with_role))
		with_globals = '"""App fixtures."""\nglobals()["fixtures"] = ["Role"]\n'
		self.assertEqual(["<unreadable>"], _role_opening_fixtures(with_globals))

	def test_fixture_check_refuses_a_call_that_names_fixtures(self):
		# AJA-4647: `globals().update(fixtures=[...])` sets fixtures through a named value.
		hooks_source = (APP / "hooks.py").read_text(encoding="utf-8")
		for source in (
			"globals().update(fixtures=['Role'])\n",
			"vars().update(fixtures=['Role'])\n",
			"globals().update(dict(fixtures=['Role']))\n",
			hooks_source + "\nglobals().update(fixtures=['Role'])\n",
		):
			with self.subTest(source=source[-60:]):
				self.assertIn("<unreadable>", _role_opening_fixtures(source))

	def test_fixture_checks_refuse_a_definition_named_fixtures(self):
		# AJA-4647: `def fixtures(): pass` puts a function in place of the list without an assignment.
		hooks_source = (APP / "hooks.py").read_text(encoding="utf-8")
		for addition in (
			"def fixtures():\n\tpass\n",
			"async def fixtures():\n\tpass\n",
			"class fixtures:\n\tpass\n",
			"try:\n\tpass\nexcept Exception as fixtures:\n\tpass\n",
		):
			with self.subTest(addition=addition):
				changed = hooks_source + "\n" + addition
				self.assertIn("<unreadable>", _role_opening_fixtures(changed))
				self.assertIsNone(_only_fixture_list(changed))

	def test_fixture_check_refuses_fixtures_it_cannot_read(self):
		# A computed list cannot be checked, so the check treats it as a role fixture.
		self.assertEqual(["<unreadable>"], _role_opening_fixtures("fixtures = build_fixtures()\n"))
		self.assertEqual(["<unreadable>"], _role_opening_fixtures("fixtures = [{'filters': []}]\n"))

	def test_site_config_key_fixture_is_kept(self):
		fixtures = _only_fixture_list((APP / "hooks.py").read_text(encoding="utf-8"))
		self.assertIsNotNone(fixtures, "hooks.py must set fixtures once, as a plain list")
		self.assertIn("Site Config Key", _fixture_names(fixtures))

	def test_site_config_key_check_refuses_a_later_change(self):
		# AJA-4647: a later change can drop the fixture, so the list is read only when it is set once.
		hooks_source = (APP / "hooks.py").read_text(encoding="utf-8")
		for addition in (
			"if True:\n\tfixtures = []\n",
			"fixtures = []\n",
			"fixtures.clear()\n",
			"fixtures.pop()\n",
			"del fixtures\n",
		):
			with self.subTest(addition=addition):
				self.assertIsNone(_only_fixture_list(hooks_source + "\n" + addition))
		self.assertIsNone(_only_fixture_list("if True:\n\tfixtures = [{'dt': 'Site Config Key'}]\n"))
		self.assertIsNone(_only_fixture_list("fixtures = build_fixtures()\n"))
		self.assertEqual(["Country"], _only_fixture_list("fixtures = ['Country']\n"))

	def test_fixture_names_read_plain_and_doctype_entries(self):
		# AJA-4634: a harmless fixture in any accepted form must not break this check.
		fixtures = ["Country", {"doctype": "Language"}, {"dt": "Site Config Key"}]
		self.assertEqual({"Country", "Language", "Site Config Key"}, _fixture_names(fixtures))

	def test_setup_step_runs_after_install_and_migrate(self):
		hooks = self._hooks()
		for name in ("after_install", "after_migrate"):
			with self.subTest(hook=name):
				self.assertIn(SETUP_STEP, ast.literal_eval(hooks[name]))

	def test_missing_role_is_opened(self):
		framework = self._ensure(existing=None)
		framework.db.exists.assert_called_once_with("Role", REVIEWER)
		framework.get_doc.assert_called_once_with(
			doctype="Role", role_name=REVIEWER, desk_access=1, is_custom=1
		)
		framework.get_doc.return_value.insert.assert_called_once_with(ignore_permissions=True)

	def test_existing_role_is_left_alone(self):
		# A second install or migrate finds the role and changes nothing, so it raises no error.
		for _attempt in range(2):
			framework = self._ensure(existing=REVIEWER)
			framework.get_doc.assert_not_called()
			framework.db.set_value.assert_not_called()

	def test_user_validate_hook_guards_the_role(self):
		hooks = ast.literal_eval(
			next(
				node.value
				for node in ast.parse((APP / "hooks.py").read_text(encoding="utf-8")).body
				if isinstance(node, ast.Assign) and node.targets[0].id == "doc_events"
			)
		)
		self.assertEqual(
			hooks["User"],
			{
				"on_update": "press_tr.press_identity.accounts.revoke_disabled_user_keys",
				"validate": "press_tr.press_identity.accounts.guard_reviewer_role",
			},
		)


class ReviewerRoleGrantTest(unittest.TestCase):
	"""AJA-421: only Administrator gives or takes the reviewer role.

	A System Manager can edit users in Desk. Without this check a taken over
	System Manager account could give itself the role and approve requests.
	"""

	def setUp(self):
		from press_tr.press_identity import accounts

		self.accounts = accounts

	def _user(self, before, after):
		previous = (
			None if before is None else SimpleNamespace(roles=[SimpleNamespace(role=r) for r in before])
		)
		return SimpleNamespace(
			name="operator@example.test",
			roles=[SimpleNamespace(role=role) for role in after],
			get_doc_before_save=lambda: previous,
		)

	def _validate(self, doc, session_user):
		framework = Mock()
		framework.session = SimpleNamespace(user=session_user)
		framework.throw.side_effect = PermissionError
		with (
			patch.object(self.accounts, "frappe", framework),
			patch.object(self.accounts, "_", lambda text, context=None: text),
		):
			self.accounts.guard_reviewer_role(doc, "validate")
		return framework

	def test_system_manager_cannot_give_or_take_the_role(self):
		for before, after in (
			(["System Manager"], ["System Manager", REVIEWER]),
			(["System Manager", REVIEWER], ["System Manager"]),
			(None, ["System Manager", REVIEWER]),
		):
			with self.subTest(before=before, after=after), self.assertRaises(PermissionError):
				self._validate(self._user(before, after), "manager@example.test")

	def test_administrator_gives_and_takes_the_role(self):
		for before, after in (
			(["System Manager"], ["System Manager", REVIEWER]),
			(["System Manager", REVIEWER], ["System Manager"]),
			(None, [REVIEWER]),
		):
			with self.subTest(before=before, after=after):
				framework = self._validate(self._user(before, after), "Administrator")
				framework.throw.assert_not_called()

	def test_other_role_changes_are_not_blocked(self):
		for before, after in (
			(["System Manager"], ["System Manager", "Press Admin"]),
			([REVIEWER], [REVIEWER, "Press Admin"]),
			(None, ["Press User"]),
		):
			with self.subTest(before=before, after=after):
				framework = self._validate(self._user(before, after), "manager@example.test")
				framework.throw.assert_not_called()


if __name__ == "__main__":
	unittest.main()
