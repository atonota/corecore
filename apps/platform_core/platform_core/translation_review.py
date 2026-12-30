# SPDX-License-Identifier: MIT
"""Human review of the machine translation drafts before publication (CC-P429).

A draft row (`translation_drafts`, CC-P355) never reaches users. A person who knows the language
reviews it and records an approval. Only an approved row moves into `translations/<language>.csv`,
the file Frappe reads.

An approval lives in `translations/reviews/<language>.json`. It keeps the source text, the
context, the approved translation, the role of the reviewer and the review date. It keeps no
person name: the role is one of REVIEWER_ROLES.

An approval holds only while its source text is still in the reviewed catalog. When the source
changes, the approval drops, the row waits again and `promote` removes the text it had published.

Critical texts are reviewed first: sign-in, payment, deletion, security and legal messages, and
every backend message of `contracts/critical_messages.json`. `report` counts the critical rows
that wait in each language. Legal texts are never machine translated (CC-P355), so they never
enter a draft.

The module has no Frappe import, so the command and the tests run without a bench. The report
endpoint is `platform_core.translation_review_api.critical_review_report`.
"""

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path

from platform_core import translation_drafts as drafts

REVIEW_FOLDER = Path("translations") / "reviews"
REVIEWER_ROLES = ("Local Reviewer", "Language Reviewer")
APPROVED, WAITING = "approved", "waiting"
CRITICAL_CONTRACT = "critical_messages.json"
# (app, language, source, context, translation) of the row published before the review rule.
PUBLISHED_BEFORE_REVIEW = frozenset(
	{
		(
			"platform_core",
			"de",
			"Record {0} was approved.",
			"platform_core.activity",
			"Datensatz {0} wurde genehmigt.",
		)
	}
)
# Contract keys name their area before the dot.
CONTRACT_CATEGORIES = {"auth": "sign_in", "account": "sign_in", "billing": "payment"}
CRITICAL_PATTERNS = (
	("legal", drafts.LEGAL_PHRASES),
	(
		"deletion",
		re.compile(r"\b(delete[sd]?|deletion|erase[sd]?|erasure|permanently|anonymi[sz](e|ed|es|ation))\b", re.I),
	),
	(
		"payment",
		re.compile(r"\b(payments?|pay|paid|refunds?|refunded|charged?|card|billing|invoices?)\b", re.I),
	),
	(
		"security",
		re.compile(
			r"\b(security|two[- ]factor|2fa|tokens?|api keys?|secrets?|not permitted|access denied"
			r"|forbidden|suspicious|unauthori[sz]ed|locked)\b",
			re.I,
		),
	),
	(
		"sign_in",
		re.compile(r"\b(sign[- ]?in|sign[- ]?out|log[- ]?in|log[- ]?out|passwords?|passkeys?|session)\b", re.I),
	),
)


class ReviewError(ValueError):
	"""An approval or a publication breaks the review rule."""


@dataclass(frozen=True)
class RowState:
	source: str
	context: str
	translation: str
	category: str
	status: str
	approval: dict | None


def _contract_path():
	here = Path(__file__).resolve()
	# In the image the contracts sit in the app folder. In the repository they sit at the root.
	for root in (here.parents[1], here.parents[3]):
		candidate = root / "contracts" / CRITICAL_CONTRACT
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(CRITICAL_CONTRACT)


@cache
def contract_sources():
	"""Map each backend source text of the critical message contract to its category."""
	contract = json.loads(_contract_path().read_text(encoding="utf-8"))
	sources = {}
	for message in contract["messages"]:
		category = CONTRACT_CATEGORIES.get(message["key"].split(".")[0], "critical_message")
		for place in message.get("used_in", []):
			if place.get("surface") == "backend" and isinstance(place.get("source"), str):
				sources[place["source"].strip()] = category
	return sources


def critical_category(source, context=""):
	"""Return the critical category of a source text, or '' for an ordinary text."""
	if drafts.is_legal_text(source, context):
		return "legal"
	if source.strip() in contract_sources():
		return contract_sources()[source.strip()]
	for category, pattern in CRITICAL_PATTERNS:
		if pattern.search(source):
			return category
	return ""


def ledger_path(app, language):
	return Path(app) / REVIEW_FOLDER / f"{language}.json"


def published_path(app, language):
	return Path(app) / "translations" / f"{language}.csv"


def read_approvals(app, language):
	path = ledger_path(app, language)
	if not path.is_file():
		return []
	return json.loads(path.read_text(encoding="utf-8")).get("approvals", [])


def _write_approvals(app, language, approvals):
	path = ledger_path(app, language)
	path.parent.mkdir(parents=True, exist_ok=True)
	ordered = sorted(approvals, key=lambda entry: (entry["source"], entry["context"]))
	content = {"version": 1, "language": language, "approvals": ordered}
	path.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
	return path


def _language(language):
	if language not in drafts.DRAFT_LANGUAGES:
		raise ReviewError(f"{language} is not a draft language")
	return language


def _draft_rows(app, language):
	path = drafts.draft_path(app, language)
	return drafts.read_draft(path) if path.is_file() else []


def approve(app, language, source, context, role, reviewed_on, translation=None, today=None):
	"""Record the approval of one draft row by a reviewer role. Return the ledger path.

	The approved text is the draft translation, or the corrected `translation` of the reviewer.
	"""
	_language(language)
	if role not in REVIEWER_ROLES:
		raise ReviewError(f"role must be one of {list(REVIEWER_ROLES)}")
	try:
		day = date.fromisoformat(reviewed_on)
	except (TypeError, ValueError):
		raise ReviewError("review date must be YYYY-MM-DD") from None
	if day > (date.fromisoformat(today) if today else date.today()):
		raise ReviewError("review date is in the future")
	if (source, context) not in set(drafts.source_rows(app)):
		raise ReviewError(f"{source!r} ({context!r}) is not in {drafts.SOURCE_CATALOG}")
	if drafts.is_legal_text(source, context):
		raise ReviewError("legal text is never machine translated")
	row = next((row for row in _draft_rows(app, language) if (row.source, row.context) == (source, context)), None)
	if row is None:
		raise ReviewError(f"{source!r} ({context!r}) has no draft row in {language}")
	text = row.translation if translation is None else translation
	problem = drafts.parts_problem(source, text) if text.strip() else "translation is empty"
	if problem:
		raise ReviewError(f"{source!r}: {problem}")
	approvals = [entry for entry in read_approvals(app, language) if (entry["source"], entry["context"]) != (source, context)]
	approvals.append(
		{"source": source, "context": context, "translation": text, "reviewer_role": role, "reviewed_on": reviewed_on}
	)
	return _write_approvals(app, language, approvals)


def _valid(entry, known):
	return (entry["source"], entry["context"]) in known and not drafts.parts_problem(entry["source"], entry["translation"])


def review_states(app, language):
	"""Return the review state of every draft row of one language."""
	_language(language)
	known = set(drafts.source_rows(app))
	approvals = {(entry["source"], entry["context"]): entry for entry in read_approvals(app, language)}
	states = []
	for row in _draft_rows(app, language):
		entry = approvals.get((row.source, row.context))
		approved = entry is not None and _valid(entry, known)
		states.append(
			RowState(
				row.source,
				row.context,
				entry["translation"] if approved else row.translation,
				critical_category(row.source, row.context),
				APPROVED if approved else WAITING,
				entry if approved else None,
			)
		)
	return states


def dropped_approvals(app, language):
	"""Return the approvals whose source text left the catalog. Their rows wait again."""
	known = set(drafts.source_rows(app))
	return [entry for entry in read_approvals(app, language) if not _valid(entry, known)]


def _read_published(path):
	if not path.is_file():
		return []
	with path.open(encoding="utf-8", newline="") as handle:
		return [row for row in csv.reader(handle) if row]


def _published_key(row):
	"""A published row is (source, translation, context). Return (source, context, translation)."""
	source, translation, context = [*row, "", ""][:3]
	return source, context, translation


def promote(app, language, selection=None):
	"""Move approved rows into the file Frappe reads. Return (published, removed) row counts.

	`selection` is a list of (source, context) pairs. Without it every approved row moves.
	A selected row that waits for review stops the command before anything is written.
	"""
	states = review_states(app, language)
	by_key = {(state.source, state.context): state for state in states}
	if selection:
		waiting = [pair for pair in selection if getattr(by_key.get(pair), "status", WAITING) != APPROVED]
		if waiting:
			lines = []
			for source, context in waiting:
				category = critical_category(source, context) or "ordinary"
				lines.append(f"{language},{source},{context} waits for review (critical: {category})")
			raise ReviewError("\n".join(lines))
		chosen = [by_key[pair] for pair in selection]
	else:
		chosen = [state for state in states if state.status == APPROVED]
	stale = {(entry["source"], entry["context"]) for entry in dropped_approvals(app, language)}
	path = published_path(app, language)
	rows = _read_published(path)
	kept = [row for row in rows if _published_key(row)[:2] not in stale]
	removed = len(rows) - len(kept)
	index = {(row[0], row[2] if len(row) > 2 else ""): number for number, row in enumerate(kept)}
	for state in chosen:
		new = [state.source, state.translation, state.context]
		number = index.get((state.source, state.context))
		if number is None:
			index[(state.source, state.context)] = len(kept)
			kept.append(new)
		else:
			kept[number] = new
	if chosen or removed:
		path.parent.mkdir(parents=True, exist_ok=True)
		with path.open("w", encoding="utf-8", newline="") as handle:
			csv.writer(handle, lineterminator="\n").writerows(kept)
	return len(chosen), removed


def unreviewed_rows(apps):
	"""Return a line for each published row of a draft language without a matching valid approval.

	The approval must carry the same source, context and translation. The rule covers ordinary rows
	too, so a critical text that no pattern recognises cannot pass. Legal text cannot be approved
	here, so it cannot be published in a draft language.
	"""
	problems = []
	for app in apps:
		known = set(drafts.source_rows(app))
		for language in drafts.DRAFT_LANGUAGES:
			approved = {
				(entry["source"], entry["context"], entry["translation"])
				for entry in read_approvals(app, language)
				if _valid(entry, known) and not drafts.is_legal_text(entry["source"], entry["context"])
			}
			for row in _read_published(published_path(app, language)):
				key = _published_key(row)
				if key in approved or (Path(app).resolve().name, language, *key) in PUBLISHED_BEFORE_REVIEW:
					continue
				category = critical_category(key[0], key[1]) or "ordinary"
				problems.append(f"{app}: {language},{key[0]},{key[1]} has no approval for this text ({category})")
	return problems


def review_report(apps):
	"""Count the critical rows that wait and the approvals that dropped, per draft language."""
	languages = {}
	for language in drafts.DRAFT_LANGUAGES:
		counts = {"critical_waiting": 0, "critical_approved": 0, "approvals_dropped": 0, "categories": {}}
		for app in apps:
			for state in review_states(app, language):
				if not state.category:
					continue
				if state.status == APPROVED:
					counts["critical_approved"] += 1
				else:
					counts["critical_waiting"] += 1
					counts["categories"][state.category] = counts["categories"].get(state.category, 0) + 1
			counts["approvals_dropped"] += len(dropped_approvals(app, language))
		languages[language] = counts
	total = sum(counts["critical_waiting"] for counts in languages.values())
	return {"languages": languages, "critical_waiting": total}


def main(argv=None):
	parser = argparse.ArgumentParser(description="Review and publish machine translation drafts (CC-P429).")
	commands = parser.add_subparsers(dest="command", required=True)
	approve_command = commands.add_parser("approve", help="Record the approval of one draft row.")
	approve_command.add_argument("app")
	approve_command.add_argument("language", choices=drafts.DRAFT_LANGUAGES)
	approve_command.add_argument("--source", required=True)
	approve_command.add_argument("--context", default="")
	approve_command.add_argument("--translation", help="Corrected translation. Default: the draft text.")
	approve_command.add_argument("--role", required=True, choices=REVIEWER_ROLES)
	approve_command.add_argument("--date", required=True, help="Review date, YYYY-MM-DD.")
	approve_command.add_argument("--today", help=argparse.SUPPRESS)
	promote_command = commands.add_parser("promote", help="Publish approved rows of one language.")
	promote_command.add_argument("app")
	promote_command.add_argument("language", choices=drafts.DRAFT_LANGUAGES)
	promote_command.add_argument("--source", help="Publish only this row. Default: every approved row.")
	promote_command.add_argument("--context", default="")
	report_command = commands.add_parser("report", help="Count waiting critical rows per language.")
	report_command.add_argument("apps", nargs="+")
	report_command.add_argument("--json", action="store_true")
	check_command = commands.add_parser("check", help="Fail when a published row has no matching approval.")
	check_command.add_argument("apps", nargs="+")
	try:
		options = parser.parse_args(argv)
	except SystemExit as exit_:
		return exit_.code
	try:
		if options.command == "approve":
			print(
				approve(
					options.app, options.language, options.source, options.context, options.role,
					options.date, options.translation, options.today,
				)
			)
		elif options.command == "promote":
			selection = [(options.source, options.context)] if options.source is not None else None
			published, removed = promote(options.app, options.language, selection)
			print(f"{options.language}: {published} rows published, {removed} rows removed after a dropped approval")
		elif options.command == "check":
			problems = unreviewed_rows(options.apps)
			print("\n".join(problems) or "Every published row of the draft languages is approved.")
			return 1 if problems else 0
		else:
			report = review_report(options.apps)
			if options.json:
				print(json.dumps(report, ensure_ascii=False, indent=1))
			else:
				for language, counts in report["languages"].items():
					print(
						f"{language}: {counts['critical_waiting']} critical rows wait, "
						f"{counts['critical_approved']} approved, {counts['approvals_dropped']} approvals dropped"
					)
	except ReviewError as error:
		print(error)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
