# SPDX-License-Identifier: MIT
"""CC-P397: FlowAgent stays out of the specialist registry and the trial note records its examples.

The isolated `cc-p397` trial site reuses the CC-P363 site stand-in, which runs the real
`registry` and `specialists` modules. No FlowAgent service and no model provider is reached:

	(cd apps/platform_core && python3 -B -m unittest platform_core.ai.tests.test_cc_p397 -v)
"""

from __future__ import annotations

import importlib
import re
import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = APP_ROOT.parents[1]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

TRIAL_SITE = "cc-p397.example.test"
NOTE = REPO_ROOT / "docs" / "decisions" / "0057-flowagent-trial.md"
FLOWAGENT_SOURCE = "https://github.com/MirzaAreebBaig/Frappe-FlowAgent"
FLOWAGENT_NAME = "plt_flowagent_workflow"


def _flowagent_declaration(identity_propagation: str) -> dict[str, object]:
	declarations = importlib.import_module("platform_core.tests._cc_p363_declarations")
	return declarations._clause_reviewer_declaration(
		name="flowagent_workflow",
		description="Run a FlowAgent workflow on the separate cc-p397 trial site.",
		connection_type="http",
		identity_propagation=identity_propagation,
		license="MIT",
		version="0.5.8",
		data_destination="https://flowagent.cc-p397.example.test/api/method/flowagent.api.webhook.receive",
		fallback_specialist=None,
	)


class FlowAgentRegistrationTests(unittest.TestCase):
	def test_cc_p397_a_flowagent_running_as_administrator_is_refused(self) -> None:
		trial = importlib.import_module("platform_core.tests.test_cc_p363")
		declarations = importlib.import_module("platform_core.tests._cc_p363_declarations")
		# FlowAgent 0.5.8 queues webhook and scheduled runs with user="Administrator".
		for admin_mode in ("administrator", "Administrator", "run_as_admin"):
			with self.subTest(identity_propagation=admin_mode), trial.CcP363TrialSite(TRIAL_SITE) as site:
				site.register_declarations(
					_flowagent_declaration(admin_mode), declarations._summary_helper_declaration()
				)
				orchestrator = site.build_orchestrator()

				self.assertIsNone(orchestrator.get_specialist(FLOWAGENT_NAME))
				self.assertIsNotNone(orchestrator.get_specialist("plt_summary_helper"))
				reasons = " ".join(message for _title, message in site.logged_errors)
				self.assertIn("administrator rights", reasons)

		# The same declaration carrying the user's own token is stored, so only the identity is refused.
		with trial.CcP363TrialSite(TRIAL_SITE) as site:
			site.register_declarations(_flowagent_declaration("agent_token"))
			self.assertIsNotNone(site.build_orchestrator().get_specialist(FLOWAGENT_NAME))
			self.assertEqual(site.logged_errors, [])


class FlowAgentTrialNoteTests(unittest.TestCase):
	def test_cc_p397_b_note_gives_three_examples_with_decision_and_reason(self) -> None:
		note_text = NOTE.read_text(encoding="utf-8")
		examples = re.split(r"^### ", note_text, flags=re.MULTILINE)[1:]

		self.assertGreaterEqual(len(examples), 3)
		for example in examples:
			with self.subTest(example=example.splitlines()[0]):
				self.assertRegex(example, r"(?m)^- Karar: (Kullanılır|Kullanılmaz)\.")
				self.assertRegex(example, r"(?m)^- Gerekçe: \S")
				self.assertRegex(example, r"(?m)^- Kaynak: https://github\.com/\S+/flowagent/")
		self.assertIn(FLOWAGENT_SOURCE, note_text)
		self.assertIn("MIT", note_text)
		self.assertIn('user="Administrator"', note_text)
		self.assertIn("huf_trial", note_text)
		useful = [example for example in examples if "- Karar: Kullanılır." in example]
		self.assertTrue(useful, "The note must name at least one example that is useful.")


if __name__ == "__main__":
	unittest.main()
