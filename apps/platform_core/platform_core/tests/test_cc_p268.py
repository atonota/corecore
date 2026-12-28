# SPDX-License-Identifier: MIT
"""CC-P268: one locale chain in layers, with a CLDR fallback chain.

The tests call the product entry points: `session_locale.get_locale` (the locale of the
bootstrap), `platform_core.api.meta.get_schema` (labels through `label_translator`) and
`notification_email.recipient_locale` (the language of a notification email). Only the Frappe
services (session, database, hooks, site configuration and translation catalogues) are test
doubles, so no site is needed. Each example builds its own users and catalogues.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]


def _real_frappe() -> bool:
	"""True on a bench. Another test may leave a plain stand-in module named frappe behind."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__")
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()
DEPARTMENT_HOOK = "platform_core.tests.test_cc_p268.department_language"


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench, a database driver or a third-party package."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValueError,
	)
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break"),
			get_permitted_fields=None,
		),
		"frappe.permissions": _module("frappe.permissions", has_permission=None, is_system_user=None),
		"frappe.translate": _module("frappe.translate", get_all_translations=None),
		"frappe.utils": _module("frappe.utils", get_system_timezone=None),
		"platform_core.market_gate": _module("platform_core.market_gate", open_markets=None),
		"platform_core.api": api,
		"platform_core.version_check": _module("platform_core.version_check", update_with_version=None),
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, require_session=None
		),
		"platform_core.shell.cache": _module("platform_core.shell.cache", permission_version=None),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy",
			BootstrapQuery=object,
			MetadataQuery=object,
			NumberQuery=object,
			CalculationQuery=object,
			RequiredCheckQuery=object,
			validate_query=None,
		),
	}


def _load():
	names = (
		"platform_core.api.meta",
		"platform_core.shell.metadata",
		"platform_core.shell.session_locale",
		"platform_core.notification_email",
		"platform_core.locale_chain",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


meta_api, metadata, session_locale, notification_email, locale_chain = _load()

# The department layer of the running example. An app would return the department's language.
DEPARTMENT_LANGUAGES: dict[str, str] = {}


def department_language(user: str) -> str | None:
	return DEPARTMENT_LANGUAGES.get(user)


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""The parts of a Frappe Meta that the shell metadata reads. Every field is readable."""

	def __init__(self, name: str, fields: list[dict]):
		self.name = name
		self.istable = 0
		self._rows = fields
		self.fields = [Field(permlevel=0, **row) for row in fields]

	def as_dict(self) -> dict:
		return {"name": self.name, "module": "CCP268 Sandbox", "fields": [dict(row) for row in self._rows]}

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return []


class LocaleSandbox(unittest.TestCase):
	"""One sandbox per test: its own user, layers and catalogues."""

	def setUp(self):
		DEPARTMENT_LANGUAGES.clear()
		self.addCleanup(DEPARTMENT_LANGUAGES.clear)
		self.catalog_reads = []

	def fake_frappe(
		self,
		*,
		user: str,
		user_language=None,
		department_language=None,
		tenant_language=None,
		system_language=None,
		form=None,
		meta: FakeMeta | None = None,
		hooks=(DEPARTMENT_HOOK,),
	):
		if department_language is not None:
			DEPARTMENT_LANGUAGES[user] = department_language

		def get_value(doctype, name, fieldname, *args, **kwargs):
			if (doctype, name, fieldname) == ("User", user, "language"):
				return user_language
			return None

		def get_single_value(doctype, fieldname, *args, **kwargs):
			if (doctype, fieldname) == ("System Settings", "language"):
				return tenant_language
			return None

		def get_hooks(name, *args, **kwargs):
			return list(hooks) if name == "locale_layer_resolvers" else []

		def get_attr(path):
			module, _dot, attribute = path.rpartition(".")
			return getattr(importlib.import_module(module), attribute)

		return SimpleNamespace(
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(response_headers={}, lang="en", form_dict=dict(form or {})),
			conf={"default_language": system_language} if system_language else {},
			db=SimpleNamespace(
				exists=lambda doctype, name, cache=False: name if meta and name == meta.name else None,
				get_value=get_value,
				get_single_value=get_single_value,
				get_default=lambda key, parent=None: None,
			),
			get_hooks=get_hooks,
			get_attr=get_attr,
			get_meta=lambda name: meta,
			get_roles=lambda user: ["CCP268 Reader"],
			_=lambda text, context=None: text,
			throw=self.fail,
			msgprint=lambda *args, **kwargs: None,
			PermissionError=PermissionError,
		)

	def locale(self, **layers) -> dict:
		fake = self.fake_frappe(**layers)
		with (
			patch.object(session_locale, "frappe", fake),
			patch.object(session_locale, "open_markets", return_value=["TR"]),
			patch.object(session_locale, "_time_zone", return_value="Europe/Istanbul"),
		):
			return session_locale.get_locale(layers["user"])

	def email_locale(self, **layers) -> str:
		fake = self.fake_frappe(**layers)
		with patch.object(notification_email, "frappe", fake):
			return notification_email.recipient_locale(layers["user"])

	def labels(self, meta: FakeMeta, catalogs: dict, **layers) -> dict[str, str]:
		fake = self.fake_frappe(meta=meta, **layers)

		def get_all_translations(language):
			self.catalog_reads.append(language)
			return dict(catalogs.get(language, {}))

		with (
			patch.object(meta_api, "frappe", fake),
			patch.object(metadata, "frappe", fake),
			patch.object(session_locale, "frappe", fake),
			patch.object(session_locale, "get_all_translations", get_all_translations),
			patch.object(meta_api, "require_session", return_value=layers["user"]),
			patch.object(meta_api, "validate_query"),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
		):
			schema = meta_api.get_schema(doctype=meta.name)
		return {field["fieldname"]: field["label"] for field in schema["fields"]}


class TestCCP268(LocaleSandbox):
	def open_german(self):
		"""German is closed for users. These examples open it to show the region and language steps."""
		opened = patch.object(locale_chain, "OPEN_LANGUAGES", ("en", "tr", "de"))
		opened.start()
		self.addCleanup(opened.stop)

	def test_cc_p268_a_department_layer_gives_de_at_when_the_user_has_no_language(self):
		"""CC-P268-A: the user's language is empty and the department layer gives de-AT."""
		self.open_german()
		locale = self.locale(
			user="ccp268-a@example.test",
			user_language=None,
			department_language="de-AT",
			tenant_language="tr",
		)

		self.assertEqual(locale["language_tag"], "de-AT")
		self.assertEqual(locale["language"], "de")
		self.assertEqual(locale["region"], "AT")
		self.assertEqual(locale["fallback_chain"], ["de-AT", "de", "en-GB"])

	def test_cc_p268_b_label_without_de_at_translation_falls_back_to_de(self):
		"""CC-P268-B: a label without a de-AT translation shows the de translation."""
		self.open_german()
		doctype = "CCP268 Fallback Sample"
		meta = FakeMeta(
			doctype,
			[
				{"fieldname": "ccp268_amount", "fieldtype": "Data", "label": "CCP268 Amount"},
				{"fieldname": "ccp268_title", "fieldtype": "Data", "label": "CCP268 Title"},
			],
		)
		catalogs = {
			"de-AT": {"CCP268 Title": "CCP268 Titel (AT)"},
			"de": {"CCP268 Amount": "CCP268 Betrag", "CCP268 Title": "CCP268 Titel"},
		}

		labels = self.labels(
			meta, catalogs, user="ccp268-b@example.test", user_language=None, department_language="de-AT"
		)

		self.assertEqual(labels, {"ccp268_amount": "CCP268 Betrag", "ccp268_title": "CCP268 Titel (AT)"})
		self.assertEqual(self.catalog_reads[:2], ["de-AT", "de"])

	def test_cc_p268_c_closed_session_language_is_skipped(self):
		"""CC-P268-C: the session asks for a closed language. The next layer is used."""
		locale = self.locale(
			user="ccp268-c@example.test",
			user_language="tr-TR",
			tenant_language="en-GB",
			form={"_lang": "pl-PL"},
		)

		self.assertEqual(locale["language_tag"], "tr-TR")
		self.assertEqual(locale["fallback_chain"], ["tr-TR", "tr", "en-GB"])


class TestLayerOrder(LocaleSandbox):
	def test_open_session_language_comes_first(self):
		locale = self.locale(user="ccp268-d@example.test", user_language="de-AT", form={"_lang": "tr"})

		self.assertEqual(locale["language_tag"], "tr")
		self.assertEqual(locale["fallback_chain"], ["tr", "en-GB"])

	def test_user_comes_before_department(self):
		locale = self.locale(user="ccp268-e@example.test", user_language="tr", department_language="de-AT")

		self.assertEqual(locale["language_tag"], "tr")

	def test_tenant_then_system_then_en_gb(self):
		self.assertEqual(
			self.locale(user="ccp268-f@example.test", tenant_language="tr", system_language="de")[
				"language_tag"
			],
			"tr",
		)
		self.assertEqual(
			self.locale(user="ccp268-g@example.test", system_language="en-AU")["language_tag"], "en-AU"
		)
		empty = self.locale(user="ccp268-h@example.test")
		self.assertEqual(empty["language_tag"], "en-GB")
		self.assertEqual(empty["fallback_chain"], ["en-GB", "en-001", "en"])

	def test_core_leaves_the_department_layer_empty(self):
		locale = self.locale(user="ccp268-i@example.test", tenant_language="tr", hooks=())

		self.assertEqual(locale["language_tag"], "tr")

	def test_department_resolver_that_gives_no_language_is_skipped(self):
		locale = self.locale(
			user="ccp268-j@example.test", department_language="not a tag", tenant_language="tr"
		)

		self.assertEqual(locale["language_tag"], "tr")


class TestFallbackChain(unittest.TestCase):
	def test_cldr_parent_locales(self):
		chain = locale_chain.fallback_chain
		self.assertEqual(chain("de-AT"), ["de-AT", "de", "en-GB"])
		self.assertEqual(chain("es-AR"), ["es-AR", "es-419", "es", "en-GB"])
		self.assertEqual(chain("pt-AO"), ["pt-AO", "pt-PT", "pt", "en-GB"])
		self.assertEqual(chain("en-AT"), ["en-AT", "en-150", "en-001", "en", "en-GB"])
		self.assertEqual(chain("zh-Hant-HK"), ["zh-Hant-HK", "zh-Hant", "en-GB"])
		self.assertEqual(chain("sr-Latn"), ["sr-Latn", "en-GB"])


class TestSharedChain(LocaleSandbox):
	def test_email_uses_the_same_chain_without_the_session_layer(self):
		self.assertEqual(
			self.email_locale(
				user="ccp268-k@example.test", department_language="tr-TR", tenant_language="en-GB"
			),
			"tr-TR",
		)
		# The sender's request names Turkish. The recipient's email stays in the tenant language.
		self.assertEqual(
			self.email_locale(user="ccp268-l@example.test", tenant_language="en-GB", form={"_lang": "tr"}),
			"en-GB",
		)

	def test_email_skips_a_closed_language_in_every_layer(self):
		self.assertEqual(
			self.email_locale(user="ccp268-m@example.test", user_language="pl", department_language="pl-PL"),
			"en-GB",
		)

	def test_labels_and_bootstrap_read_one_chain(self):
		meta = FakeMeta(
			"CCP268 Shared Sample", [{"fieldname": "amount", "fieldtype": "Data", "label": "Amount"}]
		)
		layers = {"user": "ccp268-n@example.test", "user_language": None, "department_language": "tr-TR"}

		labels = self.labels(meta, {"tr": {"Amount": "Tutar"}}, **layers)
		self.assertEqual(labels, {"amount": "Tutar"})
		self.assertEqual(self.catalog_reads, self.locale(**layers)["fallback_chain"][:2])


if __name__ == "__main__":
	unittest.main()
