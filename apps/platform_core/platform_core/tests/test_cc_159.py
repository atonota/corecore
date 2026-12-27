# SPDX-License-Identifier: MIT
"""CC-159: a field label without a translation still reads well.

The tests call `platform_core.api.meta.get_schema`, the product entry point. The real
`get_doctype`, `visible_schema`, `project_meta` and `session_locale` code runs. Only the Frappe
services (session, database, permission engine, translation catalog) are test doubles, so no
site is needed. Each example builds its own DocType, users and catalogs; they share no data.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

# The expected Turkish text below is test data. Ruff reads the Turkish dotless i as a typo.
# ruff: noqa: RUF001
import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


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
	names = ("platform_core.api.meta", "platform_core.shell.metadata", "platform_core.shell.session_locale")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


meta_api, metadata, session_locale = _load()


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
		return {"name": self.name, "module": "CC159 Sandbox", "fields": [dict(row) for row in self._rows]}

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return []


class LabelSandbox(unittest.TestCase):
	"""One sandbox per test: its own DocType, user, company language and catalogs."""

	def call(
		self,
		meta: FakeMeta,
		*,
		user: str,
		user_language,
		company_language,
		catalogs: dict,
		form=None,
		cache=None,
	) -> dict:
		def get_value(doctype, name, fieldname, *args, **kwargs):
			if (doctype, name, fieldname) == ("User", user, "language"):
				return user_language
			return None

		def get_single_value(doctype, fieldname, *args, **kwargs):
			if (doctype, fieldname) == ("System Settings", "language"):
				return company_language
			return None

		self.catalog_reads = []

		def get_all_translations(language):
			self.catalog_reads.append(language)
			return dict(catalogs.get(language, {}))

		fake_frappe = SimpleNamespace(
			cache=cache,
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(response_headers={}, lang="en", form_dict=dict(form or {})),
			db=SimpleNamespace(
				exists=lambda doctype, name, cache=False: name if name == meta.name else None,
				get_value=get_value,
				get_single_value=get_single_value,
			),
			get_meta=lambda name: meta,
			get_roles=lambda user: ["CC159 Reader"],
			_=lambda text, context=None: text,
			throw=self.fail,
			msgprint=lambda *args, **kwargs: None,
			PermissionError=PermissionError,
		)
		with (
			patch.object(meta_api, "frappe", fake_frappe),
			patch.object(metadata, "frappe", fake_frappe),
			patch.object(session_locale, "frappe", fake_frappe),
			patch.object(session_locale, "get_all_translations", get_all_translations),
			patch.object(meta_api, "require_session", return_value=user),
			patch.object(meta_api, "validate_query"),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
		):
			return meta_api.get_schema(doctype=meta.name)

	@staticmethod
	def labels(schema: dict) -> dict[str, str]:
		return {field["fieldname"]: field["label"] for field in schema["fields"]}


class TestCC159(LabelSandbox):
	def test_cc_159_a_turkish_field_label_is_shown(self):
		"""CC-159-A: the user's language (Turkish) wins over the company's language."""
		doctype = "CC159 Turkish Label Sample"
		meta = FakeMeta(doctype, [{"fieldname": "cc159_title", "fieldtype": "Data", "label": "CC159 Title"}])
		catalogs = {
			"tr": {f"CC159 Title:{doctype}": "CC159 Başlık"},
			"de": {f"CC159 Title:{doctype}": "CC159 Titel"},
		}

		schema = self.call(
			meta, user="cc159-a@example.test", user_language="tr", company_language="de", catalogs=catalogs
		)

		self.assertEqual(self.labels(schema), {"cc159_title": "CC159 Başlık"})
		self.assertEqual(self.catalog_reads[0], "tr")

	def test_cc_159_b_missing_translation_never_shows_the_raw_key(self):
		"""CC-159-B: a label without a translation shows its readable source title."""
		meta = FakeMeta(
			"CC159 Missing Label Sample",
			[
				{"fieldname": "delivery_note", "fieldtype": "Data", "label": "cc159.label.delivery_note"},
				{"fieldname": "plain_note", "fieldtype": "Data", "label": "CC159 Plain Note"},
			],
		)
		catalogs = {"tr": {"Some Other Label": "Başka Etiket"}, "de": {}}

		schema = self.call(
			meta, user="cc159-b@example.test", user_language="tr", company_language="de", catalogs=catalogs
		)

		labels = self.labels(schema)
		self.assertEqual(labels, {"delivery_note": "Delivery Note", "plain_note": "CC159 Plain Note"})
		self.assertNotIn("cc159.label.delivery_note", labels.values())


class TestLabelLanguageOrder(LabelSandbox):
	def test_company_language_is_used_when_the_user_has_none(self):
		meta = FakeMeta(
			"CC159 Company Sample", [{"fieldname": "amount", "fieldtype": "Data", "label": "Amount"}]
		)
		catalogs = {"tr": {"Amount": "Tutar"}}

		schema = self.call(
			meta, user="cc159-c@example.test", user_language=None, company_language="tr", catalogs=catalogs
		)

		self.assertEqual(self.labels(schema), {"amount": "Tutar"})

	def test_english_user_reads_the_source_not_the_company_language(self):
		meta = FakeMeta(
			"CC159 English Sample", [{"fieldname": "amount", "fieldtype": "Data", "label": "Amount"}]
		)
		catalogs = {"tr": {"Amount": "Tutar"}}

		schema = self.call(
			meta, user="cc159-d@example.test", user_language="en-GB", company_language="tr", catalogs=catalogs
		)

		self.assertEqual(self.labels(schema), {"amount": "Amount"})

	def test_raw_key_in_a_catalog_is_not_a_translation(self):
		meta = FakeMeta(
			"CC159 Key Catalog Sample",
			[{"fieldname": "due_date", "fieldtype": "Data", "label": "cc159.label.due_date"}],
		)
		# The fallback chain of tr-TR is tr-TR, tr, en-GB (CC-P268). The raw key in tr-TR is skipped.
		catalogs = {
			"tr-TR": {"cc159.label.due_date": "cc159.label.due_date"},
			"tr": {"cc159.label.due_date": "Vade Tarihi"},
		}

		schema = self.call(
			meta, user="cc159-e@example.test", user_language="tr-TR", company_language="de", catalogs=catalogs
		)

		self.assertEqual(self.labels(schema), {"due_date": "Vade Tarihi"})

	def test_language_named_by_the_request_comes_first(self):
		meta = FakeMeta(
			"CC159 Request Sample", [{"fieldname": "amount", "fieldtype": "Data", "label": "Amount"}]
		)
		catalogs = {"tr": {"Amount": "Tutar"}, "de": {"Amount": "Betrag"}}

		schema = self.call(
			meta,
			user="cc159-f@example.test",
			user_language="de",
			company_language="de",
			catalogs=catalogs,
			form={"_lang": "tr"},
		)

		self.assertEqual(self.labels(schema), {"amount": "Tutar"})


if __name__ == "__main__":
	unittest.main()
