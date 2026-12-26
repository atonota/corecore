# SPDX-License-Identifier: AGPL-3.0
"""Render the three trial pages (G-79): the request form, the return page and the start page."""

import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from jinja2 import DictLoader, Environment, StrictUndefined

try:
	import press
except ImportError:
	# A fast run without the Press bench. press_tr imports the Team class when it loads.
	for name in ("press", "press.api", "press.press", "press.press.doctype", "press.press.doctype.team"):
		sys.modules.setdefault(name, ModuleType(name))
	team_module = sys.modules.setdefault(
		"press.press.doctype.team.team", ModuleType("press.press.doctype.team.team")
	)
	team_module.Team = getattr(team_module, "Team", type("Team", (), {}))

PAGES = Path(__file__).resolve().parents[1] / "press_tr" / "www" / "trial"
NOTICE = "https://atonota.example.test/kvkk/aydinlatma/"


def same(text, **_options):
	return text


class TrialPageCase(unittest.TestCase):
	def render(self, name, translate=same, **context):
		environment = Environment(
			loader=DictLoader(
				{
					name: (PAGES / name).read_text(encoding="utf-8"),
					"templates/web.html": "{% block page_content %}{% endblock %}",
				}
			),
			autoescape=False,
			undefined=StrictUndefined,
		)
		return environment.get_template(name).render(_=translate, **context)


class RequestPageTest(TrialPageCase):
	PRODUCTS = (SimpleNamespace(name="erp", title="ERP"), SimpleNamespace(name="crm", title="CRM"))

	def test_form_asks_for_email_product_and_consent(self):
		output = self.render("index.html", products=self.PRODUCTS, privacy_notice_url=NOTICE)

		self.assertIn('action="/api/method/trial.request"', output)
		self.assertIn('type="email"', output)
		self.assertIn('autocomplete="email"', output)
		self.assertEqual(output.count('type="radio"'), 2)
		self.assertIn('value="erp"', output)
		self.assertIn('type="checkbox"', output)
		self.assertIn(f'href="{NOTICE}"', output)
		# The same answer for every address. The page shows it in a status region.
		self.assertIn('role="status"', output)
		self.assertIn("We sent a link to your email address.", output)
		# Native drop-down lists are not used (UI rule). Products are radio buttons.
		self.assertNotIn("<select", output)

	def test_marketing_box_is_separate_optional_and_shown_only_with_its_text(self):
		# CC-P214: the marketing consent has its own box. It is not required and not ticked.
		marketing = "https://atonota.example.test/ileti-izni/"
		output = self.render(
			"index.html", products=self.PRODUCTS, privacy_notice_url=NOTICE, marketing_consent_url=marketing
		)
		box = output.split('name="marketing_consent"', 1)[0].rsplit("<input", 1)[1]
		self.assertIn('type="checkbox"', box)
		self.assertNotIn("required", box + output.split('name="marketing_consent"', 1)[1].split(">", 1)[0])
		self.assertNotIn("checked", box)
		self.assertIn(f'href="{marketing}"', output)
		self.assertEqual(output.count('type="checkbox"'), 2)
		without = self.render("index.html", products=self.PRODUCTS, privacy_notice_url=NOTICE)
		self.assertNotIn("marketing_consent", without)

	def test_single_product_is_preselected(self):
		output = self.render("index.html", products=self.PRODUCTS[:1], privacy_notice_url=NOTICE)
		self.assertIn("checked", output)

	def test_without_notice_or_products_the_form_is_closed(self):
		for context in (
			{"products": self.PRODUCTS, "privacy_notice_url": ""},
			{"products": [], "privacy_notice_url": NOTICE},
			{},
		):
			with self.subTest(context=context):
				output = self.render("index.html", **context)
				self.assertNotIn("<form", output)
				self.assertIn("Trial sign-up is not open yet.", output)

	def test_texts_and_values_are_escaped(self):
		def translate(_text, *, context):
			self.assertEqual(context, "press_tr")
			return "<em>x</em>"

		output = self.render(
			"index.html",
			translate,
			products=[SimpleNamespace(name='erp"><b>', title="<i>t</i>")],
			privacy_notice_url='https://x.example.test/"><script>',
		)
		self.assertNotIn("<em>", output)
		self.assertNotIn("<i>t</i>", output)
		self.assertNotIn('"><script>', output)
		self.assertNotIn('"><b>', output)


class ReturnPageTest(TrialPageCase):
	def test_return_page_offers_the_sign_in(self):
		output = self.render("devam.html")
		self.assertIn('id="trial-sign-in"', output)
		self.assertIn('action="/api/method/press_tr.api.auth.get_login_url"', output)
		self.assertIn("Your email address is verified.", output)


class StartPageTest(TrialPageCase):
	def test_start_page_shows_the_product_and_the_button(self):
		output = self.render("baslat.html", product="erp", product_title="ERP", start_csrf_token='t"><x')
		self.assertIn('action="/api/method/trial.start"', output)
		self.assertIn('name="product" value="erp"', output)
		self.assertIn("ERP", output)
		self.assertIn("Start the trial", output)
		self.assertIn("t&#34;&gt;&lt;x", output)

	def test_without_a_pending_trial_the_page_shows_a_note(self):
		# Review finding 2: /dashboard is closed outside Tailscale (O-55). The page links nowhere closed.
		for context in ({}, {"product": None, "start_csrf_token": "t"}):
			with self.subTest(context=context):
				output = self.render("baslat.html", **context)
				self.assertNotIn("<form", output)
				self.assertNotIn("/dashboard", output)
				self.assertIn("You have no open trial request.", output)
		started = self.render("baslat.html", product="erp", start_csrf_token="t")
		self.assertNotIn("/dashboard", started)
		self.assertIn("Your trial is being prepared.", started)


class PageContextTest(unittest.TestCase):
	def test_request_page_lists_only_published_products(self):
		from press_tr.www.trial import index

		facade = Mock()
		facade.conf = SimpleNamespace(press_trial_privacy_notice_url=NOTICE, press_privacy_notice_version="2026-12-03")
		facade.get_all.return_value = [SimpleNamespace(name="erp", title="ERP")]
		context = SimpleNamespace()
		with (
			patch.object(index, "frappe", facade),
			patch("press_tr.terms.frappe", facade),
			patch.object(index, "_", side_effect=same),
		):
			index.get_context(context)
		facade.get_all.assert_called_once_with(
			"Product Trial", filters={"published": 1}, fields=["name", "title"], order_by="title asc"
		)
		self.assertEqual(context.privacy_notice_url, NOTICE)
		# CC-P214: no marketing text in the site config, so no marketing box.
		self.assertEqual(context.marketing_consent_url, "")
		self.assertEqual(context.no_cache, 1)

	def test_request_page_closes_without_the_privacy_notice_version(self):
		# CC-P214: the consent needs the version. Without it the form is closed like the endpoint.
		from press_tr.www.trial import index

		facade = Mock()
		facade.conf = SimpleNamespace(press_trial_privacy_notice_url=NOTICE)
		facade.get_all.return_value = []
		context = SimpleNamespace()
		with (
			patch.object(index, "frappe", facade),
			patch("press_tr.terms.frappe", facade),
			patch.object(index, "_", side_effect=same),
		):
			index.get_context(context)
		self.assertEqual(context.privacy_notice_url, "")

	def test_start_page_reads_the_pending_trial_of_the_session(self):
		from press_tr.www.trial import baslat

		facade = Mock()
		facade.session = SimpleNamespace(user="kisi@example.test")
		facade.db.get_value.return_value = "ERP"
		context = SimpleNamespace()
		with (
			patch.object(baslat, "frappe", facade),
			patch.object(baslat, "_", side_effect=same),
			patch.object(baslat, "human_identity"),
			patch.object(baslat, "pending_product", return_value="erp") as pending,
			patch.object(baslat, "get_csrf_token", return_value="csrf"),
		):
			baslat.get_context(context)
		pending.assert_called_once_with("kisi@example.test")
		self.assertEqual(
			(context.product, context.product_title, context.start_csrf_token), ("erp", "ERP", "csrf")
		)


if __name__ == "__main__":
	unittest.main()
