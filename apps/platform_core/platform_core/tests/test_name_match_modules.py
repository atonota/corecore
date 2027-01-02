# SPDX-License-Identifier: MIT
"""Module layout and responsibility separation tests for `platform_core.sdk.name_match` (CC-P501).

`name_match.py` was one 1075-line file (`SIZE-CC-09`). Each module must stay within 999 lines,
leave no exception in `file_length_baseline.json`, keep one clear responsibility, and preserve
every public name and behaviour from `platform_core.sdk.name_match` and `platform_core.sdk`.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_DIR.parents[2]
SDK_DIR = PACKAGE_DIR / "sdk"
BASELINE_FILE = REPO_ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
FACADE_REL_PATH = "apps/platform_core/platform_core/sdk/name_match.py"

MAX_LINES = 999
FACADE = SDK_DIR / "name_match.py"
TRANSLITERATION_PART = SDK_DIR / "name_match_transliteration.py"
ADAPTERS_PART = SDK_DIR / "name_match_adapters.py"
PARTS = (TRANSLITERATION_PART, ADAPTERS_PART)

PUBLIC_NAMES = (
	"BUILTIN_SCRIPTS",
	"IcaoNameMatchKey",
	"MAX_NAME_LENGTH",
	"MAX_VARIATION_ENTRIES",
	"MissingTransliterationProviderError",
	"NameMatchError",
	"NameMatchKey",
	"NamePhoneticIndex",
	"NameVariationDictionary",
	"PROVIDER_SCRIPTS",
	"SCRIPT_ARABIC",
	"SCRIPT_CHINESE",
	"SCRIPT_CYRILLIC",
	"SCRIPT_GREEK",
	"SCRIPT_HEBREW",
	"SCRIPT_LATIN",
	"ScriptTransliterationProvider",
	"SiteNameVariationDictionary",
	"SiteScriptTransliterationProvider",
	"StaticNameVariationDictionary",
	"TRANSLITERATION_PROVIDER_HOOK",
	"TRANSLITERATION_PROVIDER_SETTING",
	"UnsupportedScriptError",
	"VARIATION_DICTIONARY_SETTING",
	"icao_mrz",
	"name_match_key",
	"site_name_match_key",
)

SDK_PACKAGE_EXPORTS = (
	"IcaoNameMatchKey",
	"MissingTransliterationProviderError",
	"NameMatchError",
	"NameMatchKey",
	"NamePhoneticIndex",
	"NameVariationDictionary",
	"ScriptTransliterationProvider",
	"SiteNameVariationDictionary",
	"SiteScriptTransliterationProvider",
	"StaticNameVariationDictionary",
	"UnsupportedScriptError",
	"icao_mrz",
	"name_match_key",
	"site_name_match_key",
)

SIZE_CC_09_APPROVED_PROVIDER = "size_cc_09_fake_provider.ApprovedArabicProvider"
SIZE_CC_09_UNAPPROVED_PROVIDER = "size_cc_09_fake_provider.UnapprovedArabicProvider"


def count_file_lines(path: Path) -> int:
	content = path.read_bytes()
	return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


def defined_names(path: Path) -> set[str]:
	names: set[str] = set()
	for node in ast.parse(path.read_text(encoding="utf-8")).body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
			names.add(node.name)
		elif isinstance(node, ast.Assign):
			names.update(target.id for target in node.targets if isinstance(target, ast.Name))
		elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
			names.add(node.target.id)
	return names


def bound_names(path: Path) -> set[str]:
	names = defined_names(path)
	for node in ast.parse(path.read_text(encoding="utf-8")).body:
		if isinstance(node, ast.ImportFrom):
			names.update(alias.asname or alias.name for alias in node.names)
	return names


class SizeCc09ArabicProvider:
	"""Isolated synthetic Arabic provider for the size_cc_09 trial fixture."""

	def __init__(self) -> None:
		self.calls: list[tuple[str, str]] = []
		self._entries = {("arabic", "سليمان"): "Suleiman"}

	def transliterate(self, text: str, script: str) -> str | None:
		self.calls.append((script, text))
		return self._entries.get((script, text))


def _synthetic_module(module_name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class SizeCc09TrialSite:
	"""Synthetic tenant/company site stub for size_cc_09 isolation checks."""

	def __init__(
		self,
		site_name: str,
		*,
		variations: object = None,
		provider_setting: object = None,
		allowed_hooks: tuple[str, ...] = (),
	) -> None:
		self.site_name = site_name
		self.approved_provider = SizeCc09ArabicProvider()
		self.unapproved_provider = SizeCc09ArabicProvider()
		self.conf: dict[str, object] = {}
		if variations is not None:
			self.conf["name_variation_dictionary"] = variations
		if provider_setting is not None:
			self.conf["name_transliteration_provider"] = provider_setting
		self.allowed_hooks = allowed_hooks

	def _load_attr(self, dotted_path: str):
		if dotted_path == SIZE_CC_09_APPROVED_PROVIDER:
			return self.approved_provider
		if dotted_path == SIZE_CC_09_UNAPPROVED_PROVIDER:
			return self.unapproved_provider
		raise AttributeError(dotted_path)

	def frappe_modules(self) -> dict[str, types.ModuleType]:
		frappe_stub = _synthetic_module(
			"frappe",
			conf=self.conf,
			local=types.SimpleNamespace(site=self.site_name, conf=self.conf),
			get_hooks=(
				lambda hook_name, app_name=None: list(self.allowed_hooks)
				if hook_name == "name_transliteration_providers"
				else []
			),
			get_attr=self._load_attr,
		)
		return {"frappe": frappe_stub}


class TestNameMatchModuleLayout(unittest.TestCase):
	def test_facade_and_parts_stay_within_the_line_limit_and_have_no_baseline_debt(self) -> None:
		for module_path in (FACADE, *PARTS):
			with self.subTest(path=module_path.name):
				self.assertTrue(module_path.is_file(), f"{module_path.name} is missing")
				self.assertLessEqual(count_file_lines(module_path), MAX_LINES)
		baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8")).get("files", {})
		self.assertNotIn(FACADE_REL_PATH, baseline)

	def test_responsibilities_are_separated_without_duplicate_definitions(self) -> None:
		transliteration_defs = defined_names(TRANSLITERATION_PART)
		adapter_defs = defined_names(ADAPTERS_PART)
		facade_defs = defined_names(FACADE)

		self.assertTrue(
			{
				"NameMatchError",
				"UnsupportedScriptError",
				"MissingTransliterationProviderError",
				"NameMatchKey",
				"NameVariationDictionary",
				"ScriptTransliterationProvider",
				"_transliterate_builtin_only",
				"_transliterate_tokens",
			}.issubset(transliteration_defs)
		)
		self.assertTrue(
			{
				"StaticNameVariationDictionary",
				"SiteNameVariationDictionary",
				"SiteScriptTransliterationProvider",
			}.issubset(adapter_defs)
		)
		self.assertTrue(
			{
				"IcaoNameMatchKey",
				"NamePhoneticIndex",
				"site_name_match_key",
				"icao_mrz",
				"name_match_key",
			}.issubset(facade_defs)
		)
		self.assertEqual(transliteration_defs & adapter_defs, set())
		self.assertEqual(transliteration_defs & facade_defs, set())
		self.assertEqual(adapter_defs & facade_defs, set())

	def test_facade_and_sdk_package_expose_every_public_name(self) -> None:
		missing_from_facade = sorted(set(PUBLIC_NAMES) - bound_names(FACADE))
		self.assertEqual(missing_from_facade, [])
		missing_from_sdk = sorted(set(SDK_PACKAGE_EXPORTS) - bound_names(SDK_DIR / "__init__.py"))
		self.assertEqual(missing_from_sdk, [])

	def test_size_cc_09_isolated_companies_and_unapproved_provider_from_sdk_entrypoints(self) -> None:
		if str(PACKAGE_DIR.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE_DIR.parent))
		company_alpha = SizeCc09TrialSite(
			"size-cc-09-alpha.test",
			variations={"Suleyman": ["Süleyman", "Suleiman"]},
			provider_setting=SIZE_CC_09_APPROVED_PROVIDER,
			allowed_hooks=(SIZE_CC_09_APPROVED_PROVIDER,),
		)
		company_beta = SizeCc09TrialSite(
			"size-cc-09-beta.test",
			variations={},
			provider_setting=SIZE_CC_09_UNAPPROVED_PROVIDER,
			allowed_hooks=(SIZE_CC_09_APPROVED_PROVIDER,),
		)

		with patch.dict(sys.modules, company_alpha.frappe_modules()):
			sys.modules.pop("platform_core.sdk", None)
			sys.modules.pop("platform_core.sdk.name_match", None)
			sdk = importlib.import_module("platform_core.sdk")
			name_match = importlib.import_module("platform_core.sdk.name_match")
			for export_name in SDK_PACKAGE_EXPORTS:
				self.assertIs(getattr(sdk, export_name), getattr(name_match, export_name))

			alpha_matcher = sdk.site_name_match_key()
			self.assertEqual(sdk.icao_mrz("Çağla Öztürk"), "CAGLA<OZTURK")
			self.assertEqual(alpha_matcher.mrz("Иван"), "IVAN")
			self.assertEqual(sdk.name_match_key("سليمان"), "SULEYMAN")
			self.assertTrue(alpha_matcher.matches("Süleyman", "Suleiman"))
			alpha_index = sdk.NamePhoneticIndex(alpha_matcher)
			alpha_index.add("alpha-1", "سليمان")
			self.assertEqual(alpha_index.search("Süleyman"), ("alpha-1",))

		with patch.dict(sys.modules, company_beta.frappe_modules()):
			beta_matcher = sdk.site_name_match_key()
			# Built-in ICAO scripts keep working deterministically with no model or provider call.
			self.assertEqual(beta_matcher.mrz("Çağla"), "CAGLA")
			self.assertNotEqual(sdk.name_match_key("Süleyman"), sdk.name_match_key("Suleiman"))
			# An unapproved provider path is refused without calling it or leaking the raw name.
			with self.assertRaises(sdk.MissingTransliterationProviderError) as raised:
				beta_matcher.key("سليمان")
			self.assertEqual(raised.exception.script, "arabic")
			self.assertNotIn("سليمان", str(raised.exception))
			self.assertEqual(company_beta.unapproved_provider.calls, [])


if __name__ == "__main__":
	unittest.main()
