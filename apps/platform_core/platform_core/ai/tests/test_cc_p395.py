# SPDX-License-Identifier: MIT
"""CC-P395: the Builder assistant drafts a page, Bob stays off without the gateway, a human publishes.

The tests call `platform_core.ai.builder_assistant`, the service that the site endpoints of
`platform_core.ai.builder_assistant_api` and the request guard use. A fake model, a fake gateway
ledger and an in-memory page store stand in for the model provider, the usage log and Frappe
Builder. No request goes to a model provider. The module has no Frappe import, so the file runs
without a bench:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p395.py -v
"""

import json
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import builder_assistant as assistant


class FakeLedger:
	"""Stands in for the gateway usage log (PLT AI Usage Log)."""

	def __init__(self):
		self.rows = []

	def count(self):
		return len(self.rows)

	def record(self, messages):
		self.rows.append(messages)


class FakeGatewayModel:
	"""A fake model behind the gateway: every call leaves a row in the ledger."""

	def __init__(self, ledger, answer):
		self.ledger = ledger
		self.answer = answer
		self.calls = []

	def __call__(self, messages, schema):
		self.calls.append((messages, schema))
		self.ledger.record(messages)
		return {"text": json.dumps(self.answer)}


class FakeSwitch:
	def __init__(self, enabled=False):
		self.enabled = enabled

	def is_enabled(self):
		return self.enabled

	def set_enabled(self, enabled):
		self.enabled = enabled


class FakePages:
	"""In-memory Builder Page store. Builder serves only published pages to visitors."""

	def __init__(self):
		self.pages = {}

	def create_draft(self, route, title, language, draft_blocks):
		name = f"page-{len(self.pages) + 1}"
		self.pages[name] = {
			"route": route,
			"page_title": title,
			"language": language,
			"draft_blocks": draft_blocks,
			"blocks": "[]",
			"published": 0,
		}
		return name

	def get(self, name):
		return self.pages.get(name)

	def publish(self, name):
		page = self.pages[name]
		page["blocks"], page["published"] = page["draft_blocks"], 1
		return page["route"]

	def visitor_can_open(self, route):
		return any(page["route"] == route and page["published"] for page in self.pages.values())


TURKISH_ANSWER = {
	"title": "Kahve Dükkanı",
	"sections": [
		{"heading": "Menü", "text": "Taze çekilmiş kahve <script>alert(1)</script>"},
		{"heading": "Adres", "text": "Moda, İstanbul"},
	],
}


def make_service(enabled=True, answer=TURKISH_ANSWER):
	ledger, pages, switch = FakeLedger(), FakePages(), FakeSwitch(enabled)
	model = FakeGatewayModel(ledger, answer)
	service = assistant.BuilderAssistant(pages=pages, model=model, ledger=ledger, switch=switch)
	return service, pages, model, ledger, switch


class DescribedPageIsDraft(unittest.TestCase):
	"""CC-P395-A: a described page becomes a draft that visitors cannot see."""

	def test_described_page_becomes_hidden_draft(self):
		service, pages, model, _ledger, _switch = make_service()
		draft = service.draft_page("Bir kahve dükkanı için tanıtım sayfası", language="tr", slug="kahve")

		page = pages.get(draft["page"])
		self.assertEqual(page["published"], 0)
		self.assertEqual(page["language"], "tr")
		self.assertEqual(page["route"], "tr/kahve")
		self.assertEqual(page["blocks"], "[]")
		self.assertFalse(pages.visitor_can_open("tr/kahve"))
		self.assertEqual(draft["status"], assistant.DRAFT)
		# The model saw the description through the gateway port, with the block schema.
		self.assertEqual(len(model.calls), 1)
		self.assertIn("kahve dükkanı", model.calls[0][0][-1]["content"])
		# Only registered elements reach the page, and model text never becomes markup.
		blocks = json.loads(page["draft_blocks"])
		elements = {block["element"] for block in assistant.walk_blocks(blocks)}
		self.assertLessEqual(elements, set(assistant.ALLOWED_ELEMENTS))
		texts = " ".join(block.get("innerHTML", "") for block in assistant.walk_blocks(blocks))
		self.assertNotIn("<script", texts)
		self.assertIn("&lt;script&gt;", texts)

	def test_each_language_gets_its_own_page(self):
		service, pages, _model, _ledger, _switch = make_service()
		turkish = service.draft_page("Kahve dükkanı sayfası", language="tr", slug="kahve")
		english = service.draft_page("Coffee shop page", language="en", slug="coffee")
		self.assertNotEqual(turkish["page"], english["page"])
		self.assertEqual(pages.get(english["page"])["language"], "en")
		self.assertEqual(pages.get(english["page"])["route"], "en/coffee")

	def test_invalid_model_answer_creates_no_page(self):
		service, pages, _model, _ledger, _switch = make_service(answer={"title": "x", "sections": "no"})
		with self.assertRaises(assistant.InvalidDraftError):
			service.draft_page("Bir sayfa", language="tr", slug="bos")
		self.assertEqual(pages.pages, {})

	def test_template_code_in_the_answer_creates_no_page(self):
		for marker in ("{{ frappe.session.user }}", "{% include 'x' %}", "{# note #}"):
			for place in ("title", "heading", "text"):
				answer = {"title": "Baslik", "sections": [{"heading": "Bolum", "text": "Metin"}]}
				target = answer if place == "title" else answer["sections"][0]
				target[place] = f"Merhaba {marker}"
				with self.subTest(marker=marker, place=place), self.assertRaises(assistant.InvalidDraftError):
					assistant.draft_blocks(answer)

	def test_bob_off_waits_ai_work_and_sends_nothing(self):
		service, pages, model, _ledger, _switch = make_service(enabled=False)
		with self.assertRaises(assistant.AssistantDisabledError):
			service.draft_page("Bir sayfa", language="tr", slug="kapali")
		self.assertEqual(model.calls, [])
		self.assertEqual(pages.pages, {})

	def test_bad_language_or_slug_is_refused(self):
		service, _pages, model, _ledger, _switch = make_service()
		for language, slug in (("tr", "../admin"), ("x y", "a"), ("tr", "")):
			with self.assertRaises(assistant.InvalidDraftError):
				service.draft_page("Bir sayfa", language=language, slug=slug)
		self.assertEqual(model.calls, [])


class BobCallMustReachGateway(unittest.TestCase):
	"""CC-P395-B: Bob's model call must show in the gateway ledger, or Bob is closed."""

	def test_call_through_gateway_keeps_bob_on(self):
		service, _pages, _model, ledger, switch = make_service(enabled=False)

		def bob_through_gateway(messages):
			ledger.record(messages)
			return "ok"

		report = service.probe_bob(bob_through_gateway)
		self.assertEqual(report, {"enabled": True, "ledger_rows": 1, "reason": "gateway_recorded"})
		self.assertTrue(switch.is_enabled())

	def test_call_outside_gateway_closes_bob(self):
		service, _pages, _model, _ledger, switch = make_service(enabled=True)
		direct_calls = []

		def bob_direct_to_provider(messages):
			direct_calls.append(messages)
			return "ok"

		report = service.probe_bob(bob_direct_to_provider)
		self.assertEqual(report, {"enabled": False, "ledger_rows": 0, "reason": "not_in_gateway_ledger"})
		self.assertEqual(len(direct_calls), 1)
		self.assertFalse(switch.is_enabled())
		with self.assertRaises(assistant.AssistantDisabledError):
			service.draft_page("Bir sayfa", language="tr", slug="kapali")

	def test_failing_bob_call_closes_bob(self):
		service, _pages, _model, _ledger, switch = make_service(enabled=True)

		def broken_bob(messages):
			raise RuntimeError("no provider")

		report = service.probe_bob(broken_bob)
		self.assertEqual(report["enabled"], False)
		self.assertEqual(report["reason"], "call_failed")
		self.assertFalse(switch.is_enabled())

	def test_guard_blocks_bob_methods_only_while_closed(self):
		bob_paths = (
			("/api/method/builder.ai.api.send_message", {}),
			("/api/v2/method/builder.ai.screen.capture", {}),
			("/", {"cmd": "builder.ai.api.send_message"}),
			("/api/method/builder.plugins.bob.save_plugin", {}),
		)
		for path, form in bob_paths:
			with self.subTest(path=path, form=form):
				self.assertTrue(assistant.is_bob_request(path, form))
		# Manual editing and publishing in Builder keep working.
		for path in (
			"/api/method/builder.api.get_page_data",
			"/builder/page/x",
			"/api/method/frappe.client.save",
		):
			self.assertFalse(assistant.is_bob_request(path, {}))


class HumanPublishesPage(unittest.TestCase):
	"""CC-P395-C: an authorized person publishes the page and visitors can open it."""

	def test_authorized_person_publishes_draft(self):
		service, pages, _model, _ledger, _switch = make_service()
		draft = service.draft_page("Kahve dükkanı sayfası", language="tr", slug="kahve")
		self.assertFalse(pages.visitor_can_open("tr/kahve"))

		published = service.publish(draft["page"], approved_by_human=True, can_publish=True)
		self.assertEqual(published["route"], "tr/kahve")
		self.assertTrue(pages.visitor_can_open("tr/kahve"))
		self.assertEqual(pages.get(draft["page"])["blocks"], pages.get(draft["page"])["draft_blocks"])

	def test_publish_needs_human_and_permission(self):
		service, pages, _model, _ledger, _switch = make_service()
		draft = service.draft_page("Kahve dükkanı sayfası", language="tr", slug="kahve")
		for human, allowed in ((False, True), (True, False)):
			with self.subTest(human=human, allowed=allowed):
				with self.assertRaises(assistant.PublishDeniedError):
					service.publish(draft["page"], approved_by_human=human, can_publish=allowed)
		self.assertFalse(pages.visitor_can_open("tr/kahve"))

	def test_publishing_one_language_leaves_the_other_draft(self):
		service, pages, _model, _ledger, _switch = make_service()
		turkish = service.draft_page("Kahve dükkanı sayfası", language="tr", slug="kahve")
		service.draft_page("Coffee shop page", language="en", slug="coffee")
		service.publish(turkish["page"], approved_by_human=True, can_publish=True)
		self.assertTrue(pages.visitor_can_open("tr/kahve"))
		self.assertFalse(pages.visitor_can_open("en/coffee"))

	def test_publish_works_while_bob_is_closed(self):
		service, pages, _model, _ledger, switch = make_service()
		draft = service.draft_page("Kahve dükkanı sayfası", language="tr", slug="kahve")
		switch.set_enabled(False)
		service.publish(draft["page"], approved_by_human=True, can_publish=True)
		self.assertTrue(pages.visitor_can_open("tr/kahve"))

	def test_unknown_page_is_refused(self):
		service, _pages, _model, _ledger, _switch = make_service()
		with self.assertRaises(assistant.PublishDeniedError):
			service.publish("missing", approved_by_human=True, can_publish=True)


class SiteWiring(unittest.TestCase):
	"""The site calls this service: the request guard runs first and the endpoints use the service."""

	def test_guard_hook_and_endpoints_use_the_service(self):
		import ast

		hooks = ast.parse((APP / "platform_core" / "hooks.py").read_text(encoding="utf-8"))
		before_request = next(
			node.value
			for node in hooks.body
			if isinstance(node, ast.Assign) and node.targets[0].id == "before_request"
		)
		self.assertIn(
			"platform_core.ai.builder_assistant_api.guard_bob_requests",
			[hook.value for hook in before_request.elts],
		)
		source = (APP / "platform_core" / "ai" / "builder_assistant_api.py").read_text(encoding="utf-8")
		tree = ast.parse(source)
		whitelisted = {
			node.name
			for node in tree.body
			if isinstance(node, ast.FunctionDef)
			and any("whitelist" in ast.unparse(decorator) for decorator in node.decorator_list)
		}
		self.assertEqual(whitelisted, {"draft_page", "probe_bob", "publish_page", "restore_page"})
		for call in (
			"assistant.is_bob_request",
			"assistant.BuilderAssistant",
			"access.require_human",
			".publish(",
		):
			self.assertIn(call, source)


if __name__ == "__main__":
	unittest.main()
