# SPDX-License-Identifier: MIT
"""Measure the conductor's replies with the same 50 questions in every open language (CC-P370).

`answer_eval_set.json` holds one question set. Every question has text in every open language of
`contracts/locales.json`. `AnswerEvaluator` takes the conductor through its constructor and scores
two things apart: a correct answer and a correct specialist choice. What counts as a correct answer
depends on the specialist: knowledge and data must give the expected answer, Studio, Builder and
Suite need a draft that a person accepted, and HUF must finish its workflow without an error.

`answer_eval_baseline.json` keeps the first measurement and the acceptance limit. It is a draft
until the product owner approves the questions and the limit. A later version must not lose a
correct answer in any language (`RegressionCheck`). A new specialist under the limit stays closed
(`Baseline.blocks`, used by `SpecialistRegistry`). This module names no model, needs no Frappe
site and sends nothing to a model.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

DEFAULT_SET = Path(__file__).with_name("answer_eval_set.json")
DEFAULT_BASELINE = Path(__file__).with_name("answer_eval_baseline.json")
QUESTION_COUNT = 50
MEASURE_ANSWER = "answer"  # The reply must equal the expected answer.
MEASURE_DRAFT = "draft"  # A person must accept the draft.
MEASURE_FLOW = "flow"  # The workflow must finish without an error.
MEASURES = {
	"knowledge": MEASURE_ANSWER,
	"data": MEASURE_ANSWER,
	"studio": MEASURE_DRAFT,
	"builder": MEASURE_DRAFT,
	"suite": MEASURE_DRAFT,
	"huf": MEASURE_FLOW,
}
FLOW_COMPLETED = "completed"


class QuestionSetError(ValueError):
	"""The question set or the baseline file is not valid."""


class ReplySource(Protocol):
	"""The conductor, or a fake of it, that answers one question in one language."""

	def reply(self, question_id: str, language: str, text: str) -> Mapping: ...


@dataclass(frozen=True)
class Question:
	id: str
	specialist: str
	text: Mapping[str, str]
	expected: Mapping[str, str]

	@property
	def measure(self) -> str:
		return MEASURES[self.specialist]


@dataclass(frozen=True)
class QuestionSet:
	languages: tuple[str, ...]
	questions: tuple[Question, ...]


@dataclass(frozen=True)
class ScoredReply:
	id: str
	language: str
	answer_correct: bool
	specialist_correct: bool


def _normal(text: object) -> str:
	return " ".join(str(text or "").split()).casefold()


def answer_is_correct(question: Question, language: str, reply: Mapping) -> bool:
	if question.measure == MEASURE_DRAFT:
		return reply.get("draft_accepted") is True
	if question.measure == MEASURE_FLOW:
		return reply.get("flow_status") == FLOW_COMPLETED and not reply.get("error")
	return _normal(reply.get("answer")) == _normal(question.expected[language])


class Report:
	"""Scores of one measurement, per language."""

	def __init__(self, results: Sequence[ScoredReply]) -> None:
		self.results = tuple(results)

	def reply_score(self, question_id: str, language: str) -> ScoredReply:
		return next(entry for entry in self.results if (entry.id, entry.language) == (question_id, language))

	def correct_answers(self, language: str) -> int:
		return sum(entry.answer_correct for entry in self.results if entry.language == language)

	def correct_specialists(self, language: str) -> int:
		return sum(entry.specialist_correct for entry in self.results if entry.language == language)


class AnswerEvaluator:
	"""Ask every question in every language and score the answer and the specialist apart."""

	def __init__(self, conductor: ReplySource) -> None:
		self._conductor = conductor

	def evaluate(self, question_set: QuestionSet) -> Report:
		results = []
		for question in question_set.questions:
			for language in question_set.languages:
				reply = self._conductor.reply(question.id, language, question.text[language])
				results.append(
					ScoredReply(
						id=question.id,
						language=language,
						answer_correct=answer_is_correct(question, language, reply),
						specialist_correct=reply.get("specialist") == question.specialist,
					)
				)
		return Report(results)


def run(question_set: QuestionSet, conductor: ReplySource) -> Report:
	return AnswerEvaluator(conductor).evaluate(question_set)


class Baseline:
	"""The first measurement, the acceptance limit and the measured candidate specialists."""

	def __init__(self, raw: Mapping) -> None:
		self.status = raw.get("status")
		self.languages = {code: dict(counts) for code, counts in (raw.get("languages") or {}).items()}
		self.min_correct_answers = int(raw["min_correct_answers"])
		self.candidates = {name: dict(counts) for name, counts in (raw.get("candidates") or {}).items()}
		if not self.languages:
			raise QuestionSetError("The baseline needs at least one language")

	@classmethod
	def load_default(cls) -> Baseline:
		return cls(json.loads(DEFAULT_BASELINE.read_text(encoding="utf-8")))

	def record_candidate(self, specialist_name: str, report: Report) -> None:
		"""Keep the correct answers a new specialist reached in every language."""
		self.candidates[specialist_name] = {code: report.correct_answers(code) for code in self.languages}

	def blocks(self, specialist_name: str) -> bool:
		"""True when a measured new specialist is under the limit in one language."""
		counts = self.candidates.get(specialist_name)
		if counts is None:
			return False
		return any(int(counts.get(code, 0)) < self.min_correct_answers for code in self.languages)


class RegressionCheck:
	"""Red when a language has fewer correct answers than the baseline."""

	def __init__(self, baseline: Baseline) -> None:
		self._baseline = baseline

	def fallen_languages(self, report: Report) -> list[str]:
		return [
			code
			for code, counts in sorted(self._baseline.languages.items())
			if report.correct_answers(code) < int(counts["correct_answers"])
		]

	def raise_on_regression(self, report: Report) -> None:
		fallen = self.fallen_languages(report)
		if fallen:
			lines = [
				f"{code}: {report.correct_answers(code)} < {self._baseline.languages[code]['correct_answers']}"
				for code in fallen
			]
			raise AssertionError("Correct answers fell\n" + "\n".join(lines))


def load_default(languages: Sequence[str]) -> QuestionSet:
	return parse(json.loads(DEFAULT_SET.read_text(encoding="utf-8")), languages)


def parse(raw_set: Mapping, languages: Sequence[str]) -> QuestionSet:
	"""Check the set: 50 unique questions, a known specialist and text in every language."""
	questions = []
	seen = set()
	for entry in raw_set.get("questions") or ():
		question = Question(
			id=entry["id"],
			specialist=entry["specialist"],
			text=dict(entry.get("text") or {}),
			expected=dict(entry.get("expected") or {}),
		)
		if question.id in seen:
			raise QuestionSetError(f"{question.id}: question id repeats")
		if question.specialist not in MEASURES:
			raise QuestionSetError(f"{question.id}: unknown specialist {question.specialist}")
		for code in languages:
			if not str(question.text.get(code, "")).strip():
				raise QuestionSetError(f"{question.id}: no question text in {code}")
			if question.measure == MEASURE_ANSWER and not str(question.expected.get(code, "")).strip():
				raise QuestionSetError(f"{question.id}: no expected answer in {code}")
		seen.add(question.id)
		questions.append(question)
	if len(questions) != QUESTION_COUNT:
		raise QuestionSetError(f"The set needs {QUESTION_COUNT} questions, not {len(questions)}")
	return QuestionSet(languages=tuple(languages), questions=tuple(questions))
