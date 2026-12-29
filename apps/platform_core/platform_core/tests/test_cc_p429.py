# SPDX-License-Identifier: MIT
"""CC-P429: a critical translation is not published without a human approval.

Expected behaviour comes from task CC-P429:

- CC-P429-A: an unapproved critical row is asked to be published. The command stops and prints
  the row. Nothing is published.
- CC-P429-B: an approved row is published. The text shows in the user's language.
- CC-P429-C: the source text changes after the approval. The approval drops and the row waits
  again.
- The approval keeps the role of the reviewer and the date. It keeps no person name.
- A report shows how many critical rows wait in each language.

The tests call `platform_core.translation_review`, the module of the review command, and the
whitelisted report endpoint `platform_core.translation_review_api.critical_review_report`.
Each case builds its own "cc-p429" trial app in a temporary folder. The draft holds one approved
and one unapproved row. Frappe is a local stand-in for the endpoint test. No test approves a real
translation of the repository: only a person who knows the language approves.
"""

import csv
import importlib
import io
import json
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core import translation_drafts, translation_review  # noqa: E402

PENDING = translation_drafts.REVIEW_PENDING
SIGN_IN = "Sign-in failed. Check your e-mail and password."
SIGN_IN_CONTEXT = "platform_core.identity"
DELETE = "Delete the account {0} for good?"
LABEL = "Account Name"
SOURCE_ROWS = [
	[SIGN_IN, "Giriş başarısız. E-postanızı ve parolanızı denetleyin.", SIGN_IN_CONTEXT],
	[DELETE, "{0} hesabı kalıcı olarak silinsin mi?", "platform_core.account"],
	[LABEL, "Hesap Adı", ""],
]
GERMAN_DRAFT = [
	[SIGN_IN, "Anmeldung fehlgeschlagen. Prüfen Sie Ihre E-Mail-Adresse und Ihr Passwort.", SIGN_IN_CONTEXT, PENDING],
	[DELETE, "Konto {0} endgültig löschen?", "platform_core.account", PENDING],
	[LABEL, "Kontoname", "", PENDING],
]
ROLE = "Local Reviewer"
REVIEWED_ON = "2026-12-28"
TODAY = "2026-12-29"


def write_csv(path, rows):
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8", newline="") as handle:
		csv.writer(handle, lineterminator="\n").writerows(rows)


def trial_app(folder):
	"""The "cc-p429" trial app: a reviewed Turkish catalog and a German draft."""
	app = Path(folder) / "cc_p429" / "cc_p429"
	write_csv(app / "translations" / "tr.csv", SOURCE_ROWS)
	write_csv(app / "translations" / "drafts" / "de.csv", GERMAN_DRAFT)
	return app


def run(*argv):
	output = io.StringIO()
	with redirect_stdout(output), redirect_stderr(io.StringIO()):
		code = translation_review.main([*argv])
	return code, output.getvalue()


def approve(app, source, context, language="de"):
	return run(
		"approve", str(app), language, "--source", source, "--context", context,
		"--role", ROLE, "--date", REVIEWED_ON, "--today", TODAY,
	)


def frappe_lookup(app, language, source, context=""):
	"""Read a published file the way Frappe does: key "source:context", or the source alone."""
	path = app / "translations" / f"{language}.csv"
	if not path.is_file():
		return source
	table = {}
	with path.open(encoding="utf-8", newline="") as handle:
		for row in csv.reader(handle):
			if len(row) >= 2 and row[0]:
				table[f"{row[0]}:{row[2]}" if len(row) > 2 and row[2] else row[0]] = row[1]
	return table.get(f"{source}:{context}" if context else source, table.get(source, source))


class UnapprovedCriticalRowStops(unittest.TestCase):
	"""CC-P429-A"""

	def test_promote_of_an_unapproved_critical_row_stops_and_prints_the_row(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			self.assertEqual(approve(app, LABEL, "")[0], 0)

			code, output = run("promote", str(app), "de", "--source", SIGN_IN, "--context", SIGN_IN_CONTEXT)

			self.assertEqual(code, 1)
			self.assertIn(SIGN_IN, output)
			self.assertIn("sign_in", output)
			self.assertIn("waits for review", output)
			# The command stops before it writes. Even the approved row is not published.
			self.assertFalse((app / "translations" / "de.csv").exists())
			self.assertEqual(frappe_lookup(app, "de", SIGN_IN, SIGN_IN_CONTEXT), SIGN_IN)

	def test_promote_of_all_rows_skips_every_unapproved_row(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			approve(app, LABEL, "")

			code, output = run("promote", str(app), "de")

			self.assertEqual(code, 0, output)
			self.assertEqual(frappe_lookup(app, "de", LABEL), "Kontoname")
			self.assertEqual(frappe_lookup(app, "de", SIGN_IN, SIGN_IN_CONTEXT), SIGN_IN)
			self.assertEqual(frappe_lookup(app, "de", DELETE, "platform_core.account"), DELETE)


class ApprovedRowIsPublished(unittest.TestCase):
	"""CC-P429-B"""

	def test_approved_critical_row_shows_in_the_language_of_the_user(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			write_csv(app / "translations" / "de.csv", [["Record {0} was approved.", "Datensatz {0} wurde genehmigt.", "x"]])
			self.assertEqual(approve(app, SIGN_IN, SIGN_IN_CONTEXT)[0], 0)

			code, output = run("promote", str(app), "de", "--source", SIGN_IN, "--context", SIGN_IN_CONTEXT)

			self.assertEqual(code, 0, output)
			self.assertEqual(
				frappe_lookup(app, "de", SIGN_IN, SIGN_IN_CONTEXT),
				"Anmeldung fehlgeschlagen. Prüfen Sie Ihre E-Mail-Adresse und Ihr Passwort.",
			)
			# Rows published before stay in place.
			self.assertEqual(frappe_lookup(app, "de", "Record {0} was approved.", "x"), "Datensatz {0} wurde genehmigt.")
			# Another language of the same app still falls back to the source.
			self.assertEqual(frappe_lookup(app, "fr", SIGN_IN, SIGN_IN_CONTEXT), SIGN_IN)

	def test_approval_keeps_the_role_and_the_date_but_no_person(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			approve(app, SIGN_IN, SIGN_IN_CONTEXT)

			ledger = json.loads((app / "translations" / "reviews" / "de.json").read_text(encoding="utf-8"))

			self.assertEqual(len(ledger["approvals"]), 1)
			entry = ledger["approvals"][0]
			self.assertEqual(entry["reviewer_role"], ROLE)
			self.assertEqual(entry["reviewed_on"], REVIEWED_ON)
			self.assertEqual(
				set(entry), {"source", "context", "translation", "reviewer_role", "reviewed_on"}
			)

	def test_approval_refuses_a_free_text_role_and_a_future_date(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			base = ["approve", str(app), "de", "--source", LABEL, "--context", "", "--today", TODAY]

			self.assertEqual(run(*base, "--role", "Jane Example", "--date", REVIEWED_ON)[0], 2)
			self.assertEqual(run(*base, "--role", ROLE, "--date", "2027-01-05")[0], 1)
			self.assertFalse((app / "translations" / "reviews" / "de.json").exists())

	def test_corrected_translation_must_keep_the_placeholders(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			code, output = run(
				"approve", str(app), "de", "--source", DELETE, "--context", "platform_core.account",
				"--translation", "Konto endgültig löschen?", "--role", ROLE, "--date", REVIEWED_ON,
				"--today", TODAY,
			)

			self.assertEqual(code, 1)
			self.assertIn("placeholders differ", output)


class SourceChangeDropsTheApproval(unittest.TestCase):
	"""CC-P429-C"""

	def test_changed_source_drops_the_approval_and_the_row_waits_again(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			approve(app, SIGN_IN, SIGN_IN_CONTEXT)
			self.assertEqual(run("promote", str(app), "de")[0], 0)
			changed = "Sign-in failed. Check your e-mail address and password."
			source_rows = [list(row) for row in SOURCE_ROWS]
			source_rows[0][0] = changed
			write_csv(app / "translations" / "tr.csv", source_rows)
			draft = [list(row) for row in GERMAN_DRAFT]
			draft[0][0] = changed
			write_csv(app / "translations" / "drafts" / "de.csv", draft)

			states = {state.source: state for state in translation_review.review_states(app, "de")}
			code, output = run("promote", str(app), "de", "--source", changed, "--context", SIGN_IN_CONTEXT)

			self.assertEqual(states[changed].status, translation_review.WAITING)
			self.assertEqual(code, 1)
			self.assertIn(changed, output)
			# The old approval dropped. The text it approved no longer reaches users.
			run("promote", str(app), "de")
			self.assertEqual(frappe_lookup(app, "de", changed, SIGN_IN_CONTEXT), changed)
			self.assertEqual(frappe_lookup(app, "de", SIGN_IN, SIGN_IN_CONTEXT), SIGN_IN)
			report = translation_review.review_report([app])["languages"]["de"]
			self.assertEqual(report["approvals_dropped"], 1)
			self.assertEqual(report["critical_waiting"], 2)


class PublishedRowsNeedApproval(unittest.TestCase):
	"""The check stops a row that somebody writes straight into the published catalog."""

	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.app = trial_app(folder.name)
		self.published = self.app / "translations" / "de.csv"

	def approve_sign_in(self):
		translation_review.approve(self.app, "de", SIGN_IN, SIGN_IN_CONTEXT, ROLE, REVIEWED_ON, today=TODAY)

	def test_row_written_by_hand_fails_the_check(self):
		write_csv(self.published, [[SIGN_IN, GERMAN_DRAFT[0][1], SIGN_IN_CONTEXT], [LABEL, "Kontoname", ""]])
		code, output = run("check", str(self.app))
		self.assertEqual(code, 1)
		self.assertIn(SIGN_IN, output)
		self.assertIn("(sign_in)", output)
		self.assertIn(f"{LABEL}, has no approval", output)

	def test_promoted_row_passes_and_a_later_edit_fails(self):
		self.approve_sign_in()
		translation_review.promote(self.app, "de")
		self.assertEqual(run("check", str(self.app))[0], 0)
		write_csv(self.published, [[SIGN_IN, "Anmeldung erfolgreich.", SIGN_IN_CONTEXT]])
		self.assertEqual(run("check", str(self.app))[0], 1)

	def test_changed_source_fails_the_check_until_promote_removes_the_text(self):
		self.approve_sign_in()
		translation_review.promote(self.app, "de")
		translation_review.approve(
			self.app, "de", SIGN_IN, SIGN_IN_CONTEXT, ROLE, REVIEWED_ON, "Anmeldung nicht möglich.", TODAY
		)
		write_csv(self.app / "translations" / "tr.csv", SOURCE_ROWS[1:])
		self.assertEqual(run("check", str(self.app))[0], 1)
		self.assertEqual(translation_review.promote(self.app, "de"), (0, 1))
		self.assertEqual(run("check", str(self.app))[0], 0)

	def test_committed_catalogs_pass_the_check(self):
		apps = APP_ROOT.parent
		code, output = run("check", str(APP_ROOT / "platform_core"), str(apps / "press_tr" / "press_tr"))
		self.assertEqual(code, 0, output)


class WaitingReport(unittest.TestCase):
	def test_report_counts_the_waiting_critical_rows_of_every_language(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			approve(app, SIGN_IN, SIGN_IN_CONTEXT)

			report = translation_review.review_report([app])
			code, output = run("report", str(app), "--json")

			self.assertEqual(set(report["languages"]), set(translation_drafts.DRAFT_LANGUAGES))
			german = report["languages"]["de"]
			self.assertEqual(german["critical_waiting"], 1)
			self.assertEqual(german["critical_approved"], 1)
			self.assertEqual(german["categories"], {"deletion": 1})
			self.assertEqual(report["languages"]["fr"]["critical_waiting"], 0)
			self.assertEqual(code, 0)
			self.assertEqual(json.loads(output), report)

	def test_report_of_the_committed_drafts_lists_waiting_critical_rows(self):
		report = translation_review.review_report([APP_ROOT / "platform_core"])

		self.assertEqual(set(report["languages"]), set(translation_drafts.DRAFT_LANGUAGES))
		for language, counts in report["languages"].items():
			self.assertGreater(counts["critical_waiting"], 0, language)


def frappe_stand_in(user_roles):
	"""A local stand-in of Frappe for the "cc-p429" trial site."""

	class PermissionError(Exception):
		pass

	frappe = types.ModuleType("frappe")
	frappe.PermissionError = PermissionError
	frappe.session = SimpleNamespace(user="reviewer@example.invalid")
	frappe.get_roles = lambda user=None: list(user_roles)

	def only_for(roles):
		roles = [roles] if isinstance(roles, str) else roles
		if not set(roles) & set(user_roles):
			raise PermissionError("Not permitted")

	def whitelist(**kwargs):
		return lambda function: function

	frappe.only_for = only_for
	frappe.whitelist = whitelist
	frappe._ = lambda text, context=None: text
	return frappe


class ReportEndpoint(unittest.TestCase):
	def load(self, roles, apps):
		stand_in = frappe_stand_in(roles)
		stand_in.get_installed_apps = lambda: list(apps)
		stand_in.get_app_path = lambda app: str(apps[app])
		self.addCleanup(sys.modules.pop, "platform_core.translation_review_api", None)
		previous = sys.modules.get("frappe")
		sys.modules["frappe"] = stand_in
		self.addCleanup(lambda: sys.modules.__setitem__("frappe", previous) if previous else sys.modules.pop("frappe", None))
		sys.modules.pop("platform_core.translation_review_api", None)
		return importlib.import_module("platform_core.translation_review_api"), stand_in

	def test_system_manager_gets_the_waiting_counts(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			endpoint, stand_in = self.load(["System Manager"], {"cc_p429": app, "frappe": Path(folder) / "none"})

			reply = endpoint.critical_review_report()

			self.assertEqual(reply["languages"]["de"]["critical_waiting"], 2)

	def test_other_user_is_refused(self):
		with tempfile.TemporaryDirectory() as folder:
			app = trial_app(folder)
			endpoint, stand_in = self.load(["Translator"], {"cc_p429": app})

			with self.assertRaises(stand_in.PermissionError):
				endpoint.critical_review_report()


if __name__ == "__main__":
	unittest.main()
