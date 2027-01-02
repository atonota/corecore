# SPDX-License-Identifier: MIT
"""CC-P370: the conductor's replies are measured with the same 50 questions in every open language.

Expected behaviour comes from task CC-P370 and `contracts/locales.json`:

- One set of 50 questions. Every question has text in every open language.
- A correct answer and a correct specialist choice are scored apart.
- The first measurement is the baseline. No language may lose a correct answer later.
- CC-P370-A: one language loses one correct answer. The check is red and names the language.
- CC-P370-B: a new specialist stays under the acceptance limit. It cannot be switched on.

Fake model replies come from `ai/tests/answer_eval_fake_replies.json`. No request goes to a model.
"""

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = APP_ROOT.parents[1]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.ai import answer_eval  # noqa: E402
from platform_core.tests.test_cc_p363 import (  # noqa: E402
	CcP363TrialSite,
	_clause_reviewer_declaration,
	_summary_helper_declaration,
)

FAKE_REPLIES = APP_ROOT / "platform_core" / "ai" / "tests" / "answer_eval_fake_replies.json"
OPEN_LANGUAGES = tuple(json.loads((REPO_ROOT / "contracts" / "locales.json").read_text())["open_languages"])


def fake_replies():
	return json.loads(FAKE_REPLIES.read_text(encoding="utf-8"))


class FileReplyModel:
	"""Fake conductor. It returns the stored reply of each question and language."""

	def __init__(self, replies):
		self.replies = {entry["id"]: entry for entry in replies["replies"]}
		self.asked = []

	def reply(self, question_id, language, text):
		self.asked.append((question_id, language, text))
		return self.replies[question_id][language]


class AnswerEvalTests(unittest.TestCase):
	def setUp(self):
		self.question_set = answer_eval.load_default(OPEN_LANGUAGES)
		self.baseline = answer_eval.Baseline.load_default()

	def test_set_has_50_questions_in_every_open_language(self):
		self.assertEqual(len(self.question_set.questions), 50)
		self.assertEqual(self.question_set.languages, OPEN_LANGUAGES)
		self.assertEqual(sorted(self.baseline.languages), sorted(OPEN_LANGUAGES))
		self.assertEqual(self.baseline.status, "draft")
		measures = {question.specialist: question.measure for question in self.question_set.questions}
		self.assertEqual(
			measures,
			{
				"knowledge": "answer",
				"data": "answer",
				"studio": "draft",
				"builder": "draft",
				"suite": "draft",
				"huf": "flow",
			},
		)
		raw = json.loads(answer_eval.DEFAULT_SET.read_text(encoding="utf-8"))
		del raw["questions"][0]["text"]["tr"]
		with self.assertRaisesRegex(answer_eval.QuestionSetError, "tr"):
			answer_eval.parse(raw, OPEN_LANGUAGES)

	def test_answer_and_specialist_are_scored_apart_and_baseline_holds(self):
		model = FileReplyModel(fake_replies())
		report = answer_eval.AnswerEvaluator(model).evaluate(self.question_set)
		self.assertEqual(len(model.asked), 50 * len(OPEN_LANGUAGES))
		for language in OPEN_LANGUAGES:
			counts = self.baseline.languages[language]
			self.assertEqual(report.correct_answers(language), counts["correct_answers"])
			self.assertEqual(report.correct_specialists(language), counts["correct_specialists"])
		# q02 in Turkish: the answer is right, the specialist is wrong. Each score counts alone.
		scored = report.reply_score("q02", "tr")
		self.assertTrue(scored.answer_correct)
		self.assertFalse(scored.specialist_correct)
		self.assertEqual(answer_eval.RegressionCheck(self.baseline).fallen_languages(report), [])

	def test_cc_p370_a_one_lost_correct_answer_turns_the_check_red_and_names_the_language(self):
		# One lost answer of each measure: a knowledge answer, a Studio draft and a HUF workflow.
		lost = (("q01", "answer", "17"), ("q30", "draft_accepted", False), ("q50", "flow_status", "failed"))
		for question_id, measure_key, wrong in lost:
			replies = fake_replies()
			entry = next(reply for reply in replies["replies"] if reply["id"] == question_id)
			entry["tr"][measure_key] = wrong
			report = answer_eval.run(self.question_set, FileReplyModel(replies))
			check = answer_eval.RegressionCheck(self.baseline)
			self.assertEqual(check.fallen_languages(report), ["tr"], question_id)
			with self.assertRaises(AssertionError) as caught:
				check.raise_on_regression(report)
			self.assertIn("tr: 49 < 50", str(caught.exception))
			self.assertNotIn("en:", str(caught.exception))

	def test_cc_p370_b_new_specialist_under_the_acceptance_limit_cannot_be_switched_on(self):
		replies = fake_replies()
		for entry in replies["replies"][:6]:
			entry["en"]["answer"] = entry["tr"]["answer"] = "unknown"
		weak = answer_eval.run(self.question_set, FileReplyModel(replies))
		strong = answer_eval.run(self.question_set, FileReplyModel(fake_replies()))
		measured = copy.deepcopy(self.baseline)
		measured.record_candidate("plt_clause_reviewer", weak)
		measured.record_candidate("plt_summary_helper", strong)
		self.assertEqual(measured.blocks("plt_clause_reviewer"), True)
		self.assertEqual(measured.blocks("plt_summary_helper"), False)

		with CcP363TrialSite() as site:
			site.register_declarations(_clause_reviewer_declaration(), _summary_helper_declaration())
			with patch("platform_core.ai.answer_eval.Baseline.load_default", return_value=measured):
				refused = site.registry.set_specialist_enabled("plt_clause_reviewer", True)
				opened = site.registry.set_specialist_enabled("plt_summary_helper", True)
				names = [entry["name"] for entry in site.registry.list_specialists()]
				mcp_names = site.mcp_tool_names()
		self.assertIs(refused["active"], False)
		self.assertEqual(refused["disabled_code"], "acceptance_not_met")
		self.assertIn("plt_clause_reviewer", refused["disabled_reason"])
		self.assertIs(opened["active"], True)
		self.assertEqual(names, ["plt_summary_helper"])
		self.assertNotIn("plt_clause_reviewer", mcp_names)


if __name__ == "__main__":
	unittest.main()
