# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-P393: the user sees, corrects and deletes the conductor's memory.

- Memory is off until the user turns it on. It belongs to one user and one company.
- CC-P393-A: the user deletes a fact. The conductor does not use it in the next conversation.
- CC-P393-B: another user asks about the same subject. The first user's memory is not used.
- A password, a key or special category personal data is never stored.

Every test runs on its own in-memory `cc-p393` trial site with two users and a fake model behind
the gateway. The calls enter through the real `platform_core.api.ai.manage_memory` and
`platform_core.api.ai.ask_conductor` endpoints. No request goes to a model provider:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p393.py -v
"""

import datetime
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.tests import test_cc_p364 as conductor_site

FIRST = "first@cc-p393.example.test"
SECOND = "second@cc-p393.example.test"
FACT = "Send stock questions about ITEM-393 to the Izmir warehouse."
QUESTION = "Which warehouse holds ITEM-393?"


class CcP393TrialSite(conductor_site.CcP364TrialSite):
	"""The conductor trial site with two users, one company each by default and user defaults."""

	def __init__(self):
		super().__init__()
		self.site_name = "cc-p393.example.test"
		for user in (FIRST, SECOND):
			self.user_roles[user] = [conductor_site.SPECIALIST_ROLE]
		self.defaults = {(user, "Company"): "CC-P393 Company" for user in (FIRST, SECOND)}
		self.now = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)

	def __enter__(self):
		super().__enter__()
		self.frappe.defaults = SimpleNamespace(
			get_user_default=lambda key, user=None: self.defaults.get((user, key)),
			set_user_default=lambda key, stored, user=None: self.defaults.__setitem__((user, key), stored),
		)
		self.memory = sys.modules["platform_core.ai.memory"]
		self._stack.enter_context(patch.object(self.memory, "_now", lambda: self.now))
		self.sign_in(FIRST)
		return self

	def manage(self, action, **values):
		"""Call the real `manage_memory` endpoint from a human session, like `ask` does."""
		self.frappe.request = SimpleNamespace(
			method="POST", path="/api/method/platform_core.api.ai.manage_memory"
		)
		self.frappe.session.data = {("csrf" + "_token"): self._csrf_stamp}
		return self.ai_api.manage_memory(action, **values)

	def prompts(self):
		"""Every text the conductor sent to the model, in one string."""
		return json.dumps([request["messages"] for request in self.model.requests], ensure_ascii=False)


class MemoryAcceptanceTests(unittest.TestCase):
	def test_cc_p393_a_deleted_fact_is_not_used_in_the_next_conversation(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			fact_id = site.manage("save", text=FACT)["facts"][0]["id"]
			site.ask(QUESTION)
			self.assertIn(FACT, site.prompts())

			view = site.manage("delete", fact_id=fact_id)
			site.model.requests.clear()
			site.ask(QUESTION)

			self.assertEqual(view["facts"], [])
			self.assertNotIn(FACT, site.prompts())
			self.assertNotIn(FACT, json.dumps(list(site.defaults.values())))

	def test_cc_p393_b_another_user_does_not_get_the_first_users_memory(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			site.manage("save", text=FACT)

			site.sign_in(SECOND)
			site.manage("enable")
			view = site.manage("list")
			site.ask(QUESTION)

			self.assertEqual(view["facts"], [])
			self.assertNotIn(FACT, site.prompts())


class MemoryRuleTests(unittest.TestCase):
	def test_memory_is_off_by_default_and_nothing_is_stored(self):
		with CcP393TrialSite() as site:
			self.assertEqual(site.manage("list"), {"enabled": False, "retention_days": 90, "facts": []})
			with self.assertRaises(site.frappe.ValidationError):
				site.manage("save", text=FACT)
			site.ask(QUESTION)
			self.assertNotIn(FACT, site.prompts())

	def test_a_turned_off_memory_is_kept_but_not_used(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			site.manage("save", text=FACT)
			view = site.manage("disable")
			site.ask(QUESTION)
			self.assertEqual([fact["text"] for fact in view["facts"]], [FACT])
			self.assertNotIn(FACT, site.prompts())

	def test_the_user_corrects_a_fact(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			fact_id = site.manage("save", text=FACT)["facts"][0]["id"]
			corrected = "Send stock questions about ITEM-393 to the Ankara warehouse."
			view = site.manage("save", text=corrected, fact_id=fact_id)
			site.ask(QUESTION)
			self.assertEqual([(fact["id"], fact["text"]) for fact in view["facts"]], [(fact_id, corrected)])
			self.assertIn(corrected, site.prompts())
			self.assertNotIn(FACT, site.prompts())

	def test_a_fact_of_another_company_is_not_used(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			site.manage("save", text=FACT)
			site.defaults[(FIRST, "Company")] = "Other Company"
			view = site.manage("list")
			site.ask(QUESTION)
			self.assertEqual(view, {"enabled": False, "retention_days": 90, "facts": []})
			self.assertNotIn(FACT, site.prompts())

	def test_an_expired_fact_is_dropped(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			site.manage("save", text=FACT)
			site.now += datetime.timedelta(days=91)
			view = site.manage("list")
			site.ask(QUESTION)
			self.assertEqual(view["facts"], [])
			self.assertNotIn(FACT, site.prompts())

	def test_secrets_and_special_category_data_are_refused(self):
		texts = (
			"My password is Blue-Harbor-42.",
			"Benim şifrem mavi liman.",
			"API key: QmFzZTY0c2VjcmV0dmFsdWVmb3J0ZXN0aW5nMTIz",
			"Pay to TR33 0006 1005 1978 6457 8413 26.",
			"The user has diabetes, a health condition.",
			"Kullanıcının dini inancı önemli.",
		)
		with CcP393TrialSite() as site:
			site.manage("enable")
			for text in texts:
				with self.subTest(text=text), self.assertRaises(site.frappe.ValidationError):
					site.manage("save", text=text)
			self.assertEqual(site.manage("list")["facts"], [])

	def test_an_unknown_action_or_fact_is_refused(self):
		with CcP393TrialSite() as site:
			site.manage("enable")
			for action, values in (("forget_all", {}), ("delete", {"fact_id": "missing"})):
				with self.subTest(action=action), self.assertRaises(site.frappe.ValidationError):
					site.manage(action, **values)


if __name__ == "__main__":
	unittest.main()
