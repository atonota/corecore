# SPDX-License-Identifier: MIT
"""CC-P621 (PUBLIC-04): a public page address stays unique within its language and company site.

- Acceptance A: saving a published Web Page or Builder Page whose route is already published in the
  same language on the same company site is refused, also for route spellings such as `/about/`.
- Acceptance B: another language, another company site or another organization may use the same route.

The test resolves the `validate` hook from `platform_core.hooks.doc_events`, the place Frappe calls it.
Only Frappe services are test doubles. Every site, record and account is a synthetic `public_04` fixture.
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

ALPHA_SITE = "alpha.public-04.example.test"
BETA_SITE = "beta.public-04.example.test"
HOOKED_DOCTYPES = ("Web Page", "Builder Page")


class TrialValidationError(ValueError):
	"""Stands in for `frappe.ValidationError` (HTTP 417)."""


class TrialSites:
	"""Two isolated company site databases; each site only sees its own page records."""

	def __init__(self) -> None:
		self.records = {ALPHA_SITE: [], BETA_SITE: []}
		self.active = ALPHA_SITE

	def get_all(self, doctype, filters=None, fields=None, limit=None):
		wanted = set((filters or {}).get("route", ["in", []])[1])
		rows = [row for row in self.records[self.active] if row["doctype"] == doctype and row["route"] in wanted]
		return [dict(row) for row in rows][:limit]

	def get_doc(self, doctype, name):
		row = next(row for row in self.records[self.active] if row["doctype"] == doctype and row["name"] == name)
		return SimpleNamespace(as_dict=lambda: dict(row))

	def exists(self, doctype, name=None):
		return doctype == "DocType" and name in HOOKED_DOCTYPES


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins(sites: TrialSites) -> dict[str, types.ModuleType]:
	def throw(message, exc=TrialValidationError):
		raise exc(message)

	frappe = _module(
		"frappe",
		_=lambda text, context=None: text,
		throw=throw,
		ValidationError=TrialValidationError,
		PermissionError=PermissionError,
		DoesNotExistError=LookupError,
		get_all=sites.get_all,
		get_doc=sites.get_doc,
		conf={},
		db=SimpleNamespace(exists=sites.exists, get_single_value=lambda *_args: None),
	)
	frappe.local = SimpleNamespace(site=ALPHA_SITE)
	public_html = _module(
		"platform_core.shell.public_html",
		**{name: (lambda *_args, **_kwargs: None) for name in (
			"holds_template_code", "is_safe_named_value", "plain_public_text", "sanitize_public_html",
			"sanitize_public_text", "sanitize_public_url", "snake_name",
		)},
	)
	return {
		"frappe": frappe,
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.public_html": public_html,
	}


def _page(doctype: str, name: str, route: str, language: str | None = None, **extra) -> dict[str, object]:
	return {"doctype": doctype, "name": name, "route": route, "language": language, "published": 1, "docstatus": 0, **extra}


class PublicRouteUniquenessTest(unittest.TestCase):
	"""Acceptance A/B through the `doc_events` validate hook on two isolated company sites."""

	def setUp(self) -> None:
		self.sites = TrialSites()
		self._patch = patch.dict(sys.modules, _stand_ins(self.sites))
		self._patch.start()
		self.addCleanup(self._patch.stop)
		for name in ("platform_core.shell.public_page", "platform_core.shell.public_route", "platform_core.hooks"):
			sys.modules.pop(name, None)
		hooks = importlib.import_module("platform_core.hooks")
		self.validators = {}
		for doctype in HOOKED_DOCTYPES:
			dotted = hooks.doc_events[doctype]["validate"]
			module_path, _dot, attr = dotted.rpartition(".")
			self.validators[doctype] = getattr(importlib.import_module(module_path), attr)

	def _save(self, site: str, record: dict[str, object]) -> None:
		self.sites.active = site
		sys.modules["frappe"].local.site = site
		self.validators[record["doctype"]](SimpleNamespace(**record, get=record.get), "validate")
		self.sites.records[site].append(record)

	def test_same_language_route_conflict_is_refused(self) -> None:
		for doctype in HOOKED_DOCTYPES:
			self.sites.records = {ALPHA_SITE: [], BETA_SITE: []}
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-about-tr", "about", "tr"))
			for name, route, language in (("dup", "about", "tr"), ("slash", "/about/", "tr-u-nu-latn"), ("case", "about", "TR")):
				with self.subTest(doctype=doctype, route=route, language=language):
					with self.assertRaises(TrialValidationError) as refused:
						self._save(ALPHA_SITE, _page(doctype, f"{doctype}-{name}", route, language))
					self.assertIn("already published in this language", str(refused.exception))
					self.assertNotIn(f"{doctype}-about-tr", str(refused.exception))
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-home", "/"))
			with self.assertRaises(TrialValidationError):
				self._save(ALPHA_SITE, _page(doctype, f"{doctype}-home-en", "index", "en-GB"))

	def test_other_language_site_or_organization_may_reuse_the_route(self) -> None:
		for doctype in HOOKED_DOCTYPES:
			self.sites.records = {ALPHA_SITE: [], BETA_SITE: []}
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-about-tr", "about", "tr", organization="org-a"))
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-about-en", "/about", "en"))
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-about-tr-b", "about/", "tr", organization="org-b"))
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-draft", "about", "tr", organization="org-a", published=0))
			self._save(ALPHA_SITE, _page(doctype, f"{doctype}-cancelled", "about", "tr", organization="org-a", docstatus=2))
			self._save(BETA_SITE, _page(doctype, f"{doctype}-about-tr", "about", "tr", organization="org-a"))
			with self.assertRaises(TrialValidationError):
				self._save(ALPHA_SITE, _page(doctype, f"{doctype}-no-org", "about", "tr"))
		resaved = _page("Builder Page", "Builder Page-about-tr", "about", "tr", organization="org-a")
		self._save(ALPHA_SITE, resaved)


if __name__ == "__main__":
	unittest.main()
