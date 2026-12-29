# SPDX-License-Identifier: MIT
"""Machine drafts of the server translations that wait for human review (CC-P355).

The Turkish catalog `translations/tr.csv` of an app is the only reviewed server translation.
Its first column is the English source. A draft for another language lives in
`translations/drafts/<language>.csv`. Frappe reads only `translations/<language>.csv`, so a
draft never reaches users. A reviewer moves approved rows into that file.

A draft row has four columns: source, draft translation, context and review state. Every row
carries REVIEW_PENDING. A draft keeps the placeholders and markup tags of its source.
Legal texts are never machine translated (CC-P355, out of scope). Their rows stay out of the
draft and fall back to the source language.

The module has no Frappe import, so the CI gate and the tests run it without a bench.
The machine translator is passed in. GatewayTranslator sends the text through the model
gateway of the current site (platform_core.model_gateway.api.complete).
"""

import argparse
import csv
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REVIEW_PENDING = "needs_review"
SOURCE_CATALOG = Path("translations") / "tr.csv"
DRAFT_FOLDER = Path("translations") / "drafts"
DRAFT_LANGUAGES = (
	"ru",
	"en-GB",
	"en-US",
	"en-CA",
	"fr-CA",
	"de-CH",
	"fr-CH",
	"it-CH",
	"sv",
	"nb",
	"fi",
	"fr",
	"de",
	"es",
	"en-AU",
)
# A regional draft starts from the draft of its base language.
# Swiss Standard German writes "ss" for "ß".
DERIVED_LANGUAGES = {"fr-CA": "fr", "fr-CH": "fr", "de-CH": "de"}
REGIONAL_RULES = {"de-CH": (("ß", "ss"),)}

PLACEHOLDER = re.compile(r"\{[^{}]*\}|%\([A-Za-z_][A-Za-z0-9_]*\)[sdif]|%[sdif]")
TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")
CODE = re.compile(r"`[^`]*`")
# Contexts and phrases of legal texts: terms of use, privacy notice, consent and contract texts.
LEGAL_CONTEXTS = frozenset({"PLT Terms Version", "PLT Terms Acceptance"})
LEGAL_PHRASES = re.compile(
	r"terms of use|terms version|terms acceptance|privacy notice|privacy policy|contract text"
	r"|consent text|legal hold|legal reason|\bKVKK\b|\bGDPR\b",
	re.IGNORECASE,
)

# English drafts copy the source and adapt its spelling to the region.
_BRITISH = {"color": "colour", "colors": "colours", "catalog": "catalogue", "canceled": "cancelled"}
_AUSTRALIAN = {
	**_BRITISH,
	"organization": "organisation",
	"organizations": "organisations",
	"authorization": "authorisation",
	"authorized": "authorised",
	"anonymization": "anonymisation",
	"anonymize": "anonymise",
	"anonymized": "anonymised",
	"anonymizes": "anonymises",
	"customize": "customise",
	"normalized": "normalised",
	"personalization": "personalisation",
}
ENGLISH_SPELLING = {
	"en-US": {
		"cancelled": "canceled",
		"organisation": "organization",
		"organisations": "organizations",
		"colour": "color",
		"catalogue": "catalog",
	},
	"en-GB": _BRITISH,
	"en-CA": _BRITISH,
	"en-AU": _AUSTRALIAN,
}


class DraftError(ValueError):
	"""A draft cannot be written because a translation breaks its source."""


@dataclass(frozen=True)
class DraftRow:
	source: str
	translation: str
	context: str
	review: str


def protected_parts(text):
	"""Return the placeholders and tags of a text. A draft must keep the same parts."""
	return Counter(PLACEHOLDER.findall(text)), TAG.findall(text)


def parts_problem(source, translation):
	"""Describe how a translation changes the placeholders or tags of its source, or return ''."""
	source_placeholders, source_tags = protected_parts(source)
	placeholders, tags = protected_parts(translation)
	if source_placeholders != placeholders:
		missing = sorted((source_placeholders - placeholders).elements())
		extra = sorted((placeholders - source_placeholders).elements())
		return f"placeholders differ, missing {missing}, extra {extra}"
	if source_tags != tags:
		return f"tags differ, source {source_tags}, draft {tags}"
	return ""


def is_legal_text(source, context=""):
	return context in LEGAL_CONTEXTS or bool(LEGAL_PHRASES.search(source))


def source_rows(app):
	"""Return (source, context) pairs of the reviewed catalog in file order, without duplicates."""
	rows, seen = [], set()
	with (Path(app) / SOURCE_CATALOG).open(encoding="utf-8", newline="") as handle:
		for row in csv.reader(handle):
			if not row or not row[0]:
				continue
			key = (row[0], row[2] if len(row) > 2 else "")
			if key not in seen:
				seen.add(key)
				rows.append(key)
	return rows


def draft_path(app, language):
	return Path(app) / DRAFT_FOLDER / f"{language}.csv"


def read_draft(path):
	rows = []
	with Path(path).open(encoding="utf-8", newline="") as handle:
		for row in csv.reader(handle):
			if row:
				# A row with another column count has no valid review state.
				review = row[3] if len(row) == 4 else ""
				rows.append(DraftRow(*[*row, "", "", ""][:3], review))
	return rows


def build_draft(app, language, translate):
	"""Translate every non-legal source row. Raise DraftError when a translation is not usable."""
	if language not in DRAFT_LANGUAGES:
		raise DraftError(f"{language} is not a draft language")
	rows, problems = [], []
	for source, context in source_rows(app):
		if is_legal_text(source, context):
			continue
		translation = translate(source, context)
		problem = parts_problem(source, translation) if isinstance(translation, str) else "no text"
		if problem or not translation.strip():
			problems.append(f"{source!r}: {problem or 'empty translation'}")
			continue
		rows.append(DraftRow(source, translation, context, REVIEW_PENDING))
	if problems:
		raise DraftError(f"{language}: " + "; ".join(problems))
	return rows


def write_rows(path, rows):
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8", newline="") as handle:
		writer = csv.writer(handle, lineterminator="\n")
		writer.writerows([row.source, row.translation, row.context, row.review] for row in rows)
	return path


def write_draft(app, language, translate):
	"""Write the draft of one language. Nothing is written when a translation breaks its source."""
	return write_rows(draft_path(app, language), build_draft(app, language, translate))


def english_translator(language):
	"""Return a translator that copies the English source in the spelling of a region."""
	spelling = ENGLISH_SPELLING[language]
	word = re.compile(r"\b(" + "|".join(sorted(spelling, key=len, reverse=True)) + r")\b", re.IGNORECASE)

	def respell(match):
		found = match.group(0)
		new = spelling[found.lower()]
		return new.capitalize() if found[0].isupper() else new

	def translate(source, context):
		# Placeholders, tags and code names keep their spelling.
		kept = re.compile(f"({PLACEHOLDER.pattern}|{TAG.pattern}|{CODE.pattern})")
		pieces = kept.split(source)
		return "".join(
			piece if kept.fullmatch(piece or "x") else word.sub(respell, piece)
			for piece in pieces
			if piece is not None
		)

	return translate


def derived_translator(app, language):
	"""Return a translator that reads the draft of the base language and applies regional rules."""
	base = {
		(row.source, row.context): row.translation
		for row in read_draft(draft_path(app, DERIVED_LANGUAGES[language]))
	}
	rules = REGIONAL_RULES.get(language, ())

	def translate(source, context):
		text = base[(source, context)]
		for old, new in rules:
			text = text.replace(old, new)
		return text

	return translate


def memory_translator(memory):
	"""Return a translator that reads a {source: translation} map made by a machine translator."""
	return lambda source, context: memory.get(f"{source}␟{context}", memory.get(source))


class GatewayTranslator:
	"""Machine translation through the model gateway route of the current site.

	The gateway checks the user, the company policy and the spending limit. Only catalog text is
	sent, never record data.
	"""

	def __init__(self, route, language, complete=None):
		self.route = route
		self.language = language
		self.complete = complete

	def __call__(self, source, context):
		complete = self.complete
		if complete is None:
			from platform_core.model_gateway import api

			complete = api.complete
		instruction = (
			f"Translate the user interface text into the language with BCP 47 tag {self.language}. "
			"Keep every placeholder in braces, every percent placeholder and every markup tag unchanged. "
			"Answer with the translation only."
		)
		hint = f"\nContext: {context}" if context else ""
		answer = complete(
			self.route,
			[
				{"role": "system", "content": instruction},
				{"role": "user", "content": f"{source}{hint}"},
			],
		)
		return answer["text"].strip()


def translator_for(app, language, memory=None):
	if language in ENGLISH_SPELLING:
		return english_translator(language)
	if language in DERIVED_LANGUAGES:
		return derived_translator(app, language)
	if memory is None:
		raise DraftError(f"{language} needs a machine translator")
	return memory_translator(memory)


def check_draft(app, language):
	"""Return the problems of one draft file. An empty list means the draft passes."""
	path = draft_path(app, language)
	if not path.is_file():
		return [f"{path}: draft file is missing"]
	known = set(source_rows(app))
	problems = []
	for number, row in enumerate(read_draft(path), start=1):
		where = f"{path}:{number}"
		if row.review != REVIEW_PENDING:
			problems.append(f"{where}: review state must be {REVIEW_PENDING!r}, found {row.review!r}")
			continue
		if (row.source, row.context) not in known:
			problems.append(f"{where}: source text is not in {SOURCE_CATALOG}")
			continue
		if is_legal_text(row.source, row.context):
			problems.append(f"{where}: legal text must not be machine translated")
			continue
		if not row.translation.strip():
			problems.append(f"{where}: draft translation is empty")
			continue
		problem = parts_problem(row.source, row.translation)
		if problem:
			problems.append(f"{where}: {problem}")
	return problems


def check_app(app):
	"""Return the problems of all draft languages of one app."""
	return [problem for language in DRAFT_LANGUAGES for problem in check_draft(app, language)]


def main(argv=None):
	parser = argparse.ArgumentParser(description="Write or check machine translation drafts (CC-P355).")
	commands = parser.add_subparsers(dest="command", required=True)
	check = commands.add_parser("check", help="Check the drafts of one or more app folders.")
	check.add_argument("apps", nargs="+")
	write = commands.add_parser("write", help="Write the draft of one language.")
	write.add_argument("app")
	write.add_argument("language", choices=DRAFT_LANGUAGES)
	write.add_argument("--memory", help="JSON map of machine translations, keyed by source text.")
	options = parser.parse_args(argv)
	if options.command == "check":
		problems = [problem for app in options.apps for problem in check_app(app)]
		for problem in problems:
			print(problem)
		return int(bool(problems))
	memory = json.loads(Path(options.memory).read_text(encoding="utf-8")) if options.memory else None
	try:
		print(
			write_draft(options.app, options.language, translator_for(options.app, options.language, memory))
		)
	except DraftError as error:
		print(error)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
