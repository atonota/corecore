# SPDX-License-Identifier: MIT
"""CC-P283: cross-script name matching search key, variation dictionary and ICAO Doc 9303 MRZ.

Expected behaviour comes from task CC-P283:

- CC-P283-A: Turkish Latin text is transliterated to ICAO Doc 9303 MRZ format ("CAGLA").
- CC-P283-B: Cyrillic "Ivan" is transliterated to ICAO Doc 9303 MRZ format ("IVAN").
- CC-P283-C: "Mohammed" and "Muhammad" are equivalent in the tenant's name variation
  dictionary, so both names produce the same search key.
- Built-in transliteration covers Latin, Cyrillic and Greek scripts per ICAO Doc 9303.
- The tenant's name variation dictionary is read from the active site configuration.
- Arabic, Hebrew and Chinese transliteration stands behind a provider interface.

Each test opens an isolated "cc-p283" trial site with synthetic site configuration and a fake
provider for Arabic and Chinese. No sanctions list or outside KYC service is called.
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
FAKE_PROVIDER_PATH = "cc_p283_fake_provider.FakeArabicChineseProvider"
FAKE_HEBREW_PROVIDER_PATH = "cc_p283_fake_provider.FakeHebrewProvider"
PRODUCT_MODULES = (
	"platform_core.sdk",
	"platform_core.sdk.name_match",
)


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


class FakeArabicChineseProvider:
	"""Fake transliteration provider for the cc-p283 trial site covering Arabic and Chinese only."""

	def __init__(self, custom_entries: dict[tuple[str, str], str] | None = None) -> None:
		self.calls: list[tuple[str, str]] = []
		self._entries: dict[tuple[str, str], str] = {
			("arabic", "محمد"): "Mohammed",
			("arabic", "علي"): "Ali",
			("arabic", "طارق"): "Tariq",
			("chinese", "张伟"): "Zhang Wei",
			("chinese", "李娜"): "Li Na",
			("chinese", "王芳"): "Wáng Fāng",
		}
		if custom_entries:
			self._entries.update(custom_entries)

	def transliterate(self, text: str, script: str) -> str | None:
		self.calls.append((script, text))
		return self._entries.get((script, text))


class FakeHebrewProvider:
	"""Fake transliteration provider covering Hebrew for provider boundary verification."""

	def __init__(self) -> None:
		self.calls: list[tuple[str, str]] = []
		self._entries = {
			("hebrew", "דוד"): "David",
			("hebrew", "כהן"): "Cohen",
			("hebrew", "ג׳ורג׳"): "George",
		}

	def transliterate(self, text: str, script: str) -> str | None:
		self.calls.append((script, text))
		return self._entries.get((script, text))


class CCP283TrialSite:
	"""Isolated synthetic Frappe site for CC-P283 tests."""

	def __init__(
		self,
		site_name: str = "cc-p283.test",
		*,
		variations: object = None,
		provider: object = None,
		provider_setting: object = FAKE_PROVIDER_PATH,
		allowed_hooks: list[str] | None = None,
	) -> None:
		self.site_name = site_name
		self.provider = FakeArabicChineseProvider() if provider is None else provider
		self.hebrew_provider = FakeHebrewProvider()
		self.conf: dict[str, object] = {}
		if variations is not None:
			self.conf["name_variation_dictionary"] = variations
		if provider_setting is not None:
			self.conf["name_transliteration_provider"] = provider_setting
		self.hooks: dict[str, list[str]] = {
			"name_transliteration_providers": (
				[FAKE_PROVIDER_PATH, FAKE_HEBREW_PROVIDER_PATH]
				if allowed_hooks is None
				else list(allowed_hooks)
			)
		}

	def _load_attr(self, dotted_path: str):
		if dotted_path == FAKE_PROVIDER_PATH:
			return self.provider
		if dotted_path == FAKE_HEBREW_PROVIDER_PATH:
			return self.hebrew_provider
		raise AttributeError(dotted_path)

	def frappe_modules(self) -> dict[str, types.ModuleType]:
		local_namespace = types.SimpleNamespace(site=self.site_name, conf=self.conf)
		frappe_module = _module(
			"frappe",
			conf=self.conf,
			local=local_namespace,
			get_hooks=lambda hook_name, app_name=None: list(self.hooks.get(hook_name, ())),
			get_attr=self._load_attr,
		)
		return {"frappe": frappe_module}


def _load_sdk_for_site(site: CCP283TrialSite):
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	for mod_name in PRODUCT_MODULES:
		sys.modules.pop(mod_name, None)
	with patch.dict(sys.modules, site.frappe_modules()):
		sdk_pkg = importlib.import_module("platform_core.sdk")
		name_match_mod = importlib.import_module("platform_core.sdk.name_match")
		return sdk_pkg, name_match_mod


class TestCCP283Acceptance(unittest.TestCase):
	def setUp(self) -> None:
		self.trial_site = CCP283TrialSite(
			"cc-p283.test",
			variations={
				"Muhammad": ["Mohammed", "Mohamed"],
				"Tariq": ["Tarik"],
			},
		)
		self.enterContext(patch.dict(sys.modules, self.trial_site.frappe_modules()))
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		for mod_name in PRODUCT_MODULES:
			sys.modules.pop(mod_name, None)
		self.sdk = importlib.import_module("platform_core.sdk")
		self.name_match = importlib.import_module("platform_core.sdk.name_match")

	def test_cc_p283_a_turkish_cagla_converts_to_icao_mrz(self) -> None:
		"""CC-P283-A: Turkish Latin name converts to ICAO Doc 9303 MRZ format CAGLA."""
		matcher = self.sdk.site_name_match_key()
		self.assertIsInstance(matcher, self.sdk.NameMatchKey)

		self.assertEqual(matcher.mrz("ÇAĞLA"), "CAGLA")
		self.assertEqual(matcher.mrz("Çağla"), "CAGLA")
		self.assertEqual(matcher.mrz("C\u0327AG\u0306LA"), "CAGLA")
		self.assertEqual(self.sdk.icao_mrz("ÇAĞLA"), "CAGLA")
		self.assertEqual(matcher.key("ÇAĞLA"), matcher.key("Cagla"))
		self.assertTrue(matcher.matches("ÇAĞLA", "Cagla"))

	def test_cc_p283_b_cyrillic_ivan_converts_to_icao_mrz(self) -> None:
		"""CC-P283-B: Cyrillic Ivan converts to ICAO Doc 9303 MRZ format IVAN."""
		matcher = self.sdk.site_name_match_key()

		self.assertEqual(matcher.mrz("Иван"), "IVAN")
		self.assertEqual(matcher.mrz("ИВАН"), "IVAN")
		self.assertEqual(self.sdk.icao_mrz("Иван"), "IVAN")
		self.assertEqual(matcher.key("Иван"), "IVAN")
		self.assertEqual(matcher.key("Иван"), matcher.key("Ivan"))
		self.assertTrue(matcher.matches("Иван", "Ivan"))
		self.assertEqual(self.trial_site.provider.calls, [])

	def test_cc_p283_c_dictionary_equates_mohammed_and_muhammad(self) -> None:
		"""CC-P283-C: Mohammed and Muhammad share one search key via the site variation dictionary."""
		matcher = self.sdk.site_name_match_key()

		mohammed_key = matcher.key("Mohammed")
		muhammad_key = matcher.key("Muhammad")

		self.assertEqual(mohammed_key, muhammad_key)
		self.assertEqual(mohammed_key, "MUHAMMAD")
		self.assertEqual(self.sdk.name_match_key("Mohammed"), self.sdk.name_match_key("Muhammad"))
		self.assertTrue(matcher.matches("Mohammed", "Muhammad"))
		self.assertTrue(matcher.matches("Mohammed Ali", "Muhammad Ali"))
		# MRZ preserves each document spelling without dictionary rewriting.
		self.assertEqual(matcher.mrz("Mohammed"), "MOHAMMED")
		self.assertEqual(matcher.mrz("Muhammad"), "MUHAMMAD")


class TestCCP283BuiltinIcaoScripts(unittest.TestCase):
	def setUp(self) -> None:
		self.trial_site = CCP283TrialSite("cc-p283-icao.test", provider_setting=None, allowed_hooks=[])
		self.sdk, self.name_match = _load_sdk_for_site(self.trial_site)

	def test_latin_multinational_characters_and_punctuation_follow_icao_doc_9303(self) -> None:
		matcher = self.name_match.IcaoNameMatchKey(
			variation_dictionary=self.name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
		)

		self.assertEqual(matcher.mrz("İSMAİL IŞIK"), "ISMAIL<ISIK")
		self.assertEqual(matcher.mrz("Öztürk"), "OZTURK")
		self.assertEqual(matcher.mrz("Große"), "GROSSE")
		self.assertEqual(matcher.mrz("Søren Ægir"), "SOEREN<AEGIR")
		self.assertEqual(matcher.mrz("Łukasz Đorđe"), "LUKASZ<DORDE")
		self.assertEqual(matcher.mrz("Əliyev Əhməd"), "ELIYEV<EHMED")
		self.assertEqual(matcher.mrz("ǈubomir Ǌegoš"), "LJUBOMIR<NJEGOS")
		self.assertEqual(matcher.mrz("Jean-Luc O'Connor"), "JEAN<LUC<OCONNOR")
		# German locale option expands umlauts per ICAO Doc 9303 Table A.
		german_matcher = self.name_match.IcaoNameMatchKey(
			variation_dictionary=self.name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
			locale="de-DE",
		)
		self.assertEqual(german_matcher.mrz("Jürgen Müller"), "JUERGEN<MUELLER")

	def test_cyrillic_names_follow_icao_doc_9303(self) -> None:
		matcher = self.name_match.IcaoNameMatchKey(
			variation_dictionary=self.name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
		)

		self.assertEqual(matcher.mrz("Сергей Горбачёв"), "SERGEI<GORBACHEV")
		self.assertEqual(matcher.mrz("Ольга Щербакова"), "OLGA<SHCHERBAKOVA")
		self.assertEqual(matcher.mrz("Юрий Ярослав"), "IURII<IAROSLAV")
		self.assertEqual(matcher.mrz("Євген Їжак"), "YEVGEN<YIZHAK")
		self.assertEqual(matcher.mrz("Ђорђе Љубица"), "DJORDJE<LJUBITSA")
		self.assertEqual(matcher.mrz("Ҳасан Ҷамшед"), "HASAN<JAMSHED")
		ukrainian_matcher = self.name_match.IcaoNameMatchKey(
			variation_dictionary=self.name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
			locale="uk",
		)
		self.assertEqual(ukrainian_matcher.mrz("Євген Київ"), "YEVHEN<KYIV")

	def test_greek_names_follow_icao_doc_9303_and_elot_743(self) -> None:
		matcher = self.name_match.IcaoNameMatchKey(
			variation_dictionary=self.name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
		)

		self.assertEqual(matcher.mrz("Νικόλαος"), "NIKOLAOS")
		self.assertEqual(matcher.mrz("Αλέξανδρος Γεώργιος"), "ALEXANDROS<GEORGIOS")
		self.assertEqual(matcher.mrz("Παύλος Ευστάθιος"), "PAVLOS<EFSTATHIOS")
		self.assertEqual(matcher.mrz("Ηύρα Ηύξησα"), "IVRA<IFXISA")
		self.assertEqual(matcher.mrz("Άγγελος"), "ANGELOS")
		self.assertTrue(matcher.matches("Νικόλαος", "Nikolaos"))


class TestCCP283TrialSiteIsolationAndProviders(unittest.TestCase):
	def test_fake_arabic_and_chinese_provider_bridges_scripts_and_dictionary_on_cc_p283_site(self) -> None:
		trial_site = CCP283TrialSite(
			"cc-p283.test",
			variations={
				"Muhammad": ["Mohammed", "Mohamed"],
				"Tariq": ["Tarik"],
			},
		)
		with patch.dict(sys.modules, trial_site.frappe_modules()):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			sdk = importlib.import_module("platform_core.sdk")
			name_match = importlib.import_module("platform_core.sdk.name_match")
			matcher = sdk.site_name_match_key()

			# Arabic "محمد" (and tatweel-stretched "محمـد") goes through FakeArabicChineseProvider.
			self.assertEqual(matcher.mrz("محمد علي"), "MOHAMMED<ALI")
			self.assertEqual(matcher.key("محمد"), matcher.key("Muhammad"))
			self.assertEqual(matcher.key("محمـد"), matcher.key("Muhammad"))
			self.assertEqual(matcher.mrz("ـ"), "")
			self.assertEqual(matcher.key("محمد علي"), matcher.key("Muhammad Ali"))
			self.assertTrue(matcher.matches("طارق", "Tarik"))

			# Chinese "张伟" and accented pinyin "王芳" go through FakeArabicChineseProvider.
			self.assertEqual(matcher.mrz("张伟"), "ZHANG<WEI")
			self.assertEqual(matcher.key("张伟"), matcher.key("Zhang Wei"))
			self.assertEqual(matcher.mrz("王芳"), "WANG<FANG")
			self.assertTrue(matcher.matches("李娜", "Li Na"))

			self.assertIn(("arabic", "محمد"), trial_site.provider.calls)
			self.assertIn(("chinese", "张伟"), trial_site.provider.calls)

			# Hebrew has no mapping in FakeArabicChineseProvider, so it fails closed without guessing.
			with self.assertRaises(name_match.MissingTransliterationProviderError) as raised:
				matcher.key("דוד")
			self.assertEqual(raised.exception.script, "hebrew")
			self.assertNotIn("דוד", str(raised.exception))

	def test_per_script_provider_mapping_and_hebrew_provider_work_when_configured(self) -> None:
		trial_site = CCP283TrialSite(
			"cc-p283-multi.test",
			provider_setting={
				"arabic": FAKE_PROVIDER_PATH,
				"chinese": FAKE_PROVIDER_PATH,
				"hebrew": FAKE_HEBREW_PROVIDER_PATH,
			},
		)
		with patch.dict(sys.modules, trial_site.frappe_modules()):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			sdk = importlib.import_module("platform_core.sdk")
			matcher = sdk.site_name_match_key()

			self.assertEqual(matcher.mrz("דוד כהן"), "DAVID<COHEN")
			self.assertEqual(matcher.mrz("ג׳ורג׳ כהן"), "GEORGE<COHEN")
			self.assertEqual(
				trial_site.hebrew_provider.calls,
				[("hebrew", "דוד"), ("hebrew", "כהן"), ("hebrew", "ג׳ורג׳"), ("hebrew", "כהן")],
			)
			self.assertTrue(matcher.matches("דוד כהן", "David Cohen"))
			self.assertTrue(matcher.matches("ג׳ורג׳ כהן", "George Cohen"))

	def test_unapproved_or_missing_provider_is_refused(self) -> None:
		unapproved_site = CCP283TrialSite(
			"cc-p283-unapproved.test",
			provider_setting=FAKE_PROVIDER_PATH,
			allowed_hooks=[],
		)
		with patch.dict(sys.modules, unapproved_site.frappe_modules()):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			sdk = importlib.import_module("platform_core.sdk")
			name_match = importlib.import_module("platform_core.sdk.name_match")
			matcher = sdk.site_name_match_key()

			for sample, expected_script in (
				("محمد", "arabic"),
				("דוד", "hebrew"),
				("张伟", "chinese"),
			):
				with self.subTest(script=expected_script):
					with self.assertRaises(name_match.MissingTransliterationProviderError) as raised:
						matcher.mrz(sample)
					self.assertEqual(raised.exception.script, expected_script)
					self.assertNotIn(sample, str(raised.exception))
			self.assertEqual(unapproved_site.provider.calls, [])

	def test_tenant_variation_dictionary_is_isolated_per_site_and_transitive(self) -> None:
		site_with_dict = CCP283TrialSite(
			"cc-p283-tenant-a.test",
			variations=[["Mohammed", "Muhammad"], ["Muhammad", "Mohamed"]],
		)
		site_without_dict = CCP283TrialSite(
			"cc-p283-tenant-b.test",
			variations={},
		)

		with patch.dict(sys.modules, site_with_dict.frappe_modules()):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			sdk_a = importlib.import_module("platform_core.sdk")
			matcher_a = sdk_a.site_name_match_key()
			self.assertEqual(matcher_a.key("Mohammed"), matcher_a.key("Muhammad"))
			self.assertEqual(matcher_a.key("Mohammed"), matcher_a.key("Mohamed"))

		with patch.dict(sys.modules, site_without_dict.frappe_modules()):
			matcher_b = sdk_a.site_name_match_key()
			self.assertNotEqual(matcher_b.key("Mohammed"), matcher_b.key("Muhammad"))

	def test_compound_multi_token_variations_and_tenant_default_json_dictionary(self) -> None:
		trial_site = CCP283TrialSite("cc-p283-compound.test", variations=None)
		frappe_env = trial_site.frappe_modules()
		frappe_env["frappe"].db = types.SimpleNamespace(
			get_default=lambda setting_key: (
				'{"Abdul Rahman": ["Abdurrahman", "Abd al-Rahman"]}'
				if setting_key == "name_variation_dictionary"
				else None
			)
		)
		with patch.dict(sys.modules, frappe_env):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			sdk = importlib.import_module("platform_core.sdk")
			matcher = sdk.site_name_match_key()

			expected_key = matcher.key("Abdul Rahman Yılmaz")
			self.assertEqual(expected_key, "ABDUL RAHMAN YILMAZ")
			self.assertEqual(matcher.key("Abdurrahman Yılmaz"), expected_key)
			self.assertEqual(matcher.key("Abd al-Rahman Yılmaz"), expected_key)

	def test_phonetic_index_matches_across_scripts_and_phonetic_variants(self) -> None:
		trial_site = CCP283TrialSite(
			"cc-p283-index.test",
			variations={"Muhammad": ["Mohammed"]},
		)
		with patch.dict(sys.modules, trial_site.frappe_modules()):
			for mod_name in PRODUCT_MODULES:
				sys.modules.pop(mod_name, None)
			name_match = importlib.import_module("platform_core.sdk.name_match")
			matcher = name_match.IcaoNameMatchKey(
				variation_dictionary=name_match.SiteNameVariationDictionary(),
				transliteration_provider=name_match.SiteScriptTransliterationProvider(),
			)
			index = name_match.NamePhoneticIndex(matcher)
			index.add("rec-1", "ÇAĞLA")
			index.add("rec-2", "Иван")
			index.add("rec-3", "محمد")
			index.add("rec-4", "张伟")
			index.add("rec-5", "Филипп")
			index.add("rec-6", "Александр")

			self.assertEqual(index.search("Cagla"), ("rec-1",))
			self.assertEqual(index.search("Ivan"), ("rec-2",))
			self.assertEqual(index.search("Muhammad"), ("rec-3",))
			self.assertEqual(index.search("Zhang Wei"), ("rec-4",))
			self.assertEqual(index.search_phonetic("Philip"), ("rec-5",))
			self.assertEqual(index.search_phonetic("Alexander"), ("rec-6",))

	def test_invalid_inputs_and_collaborators_raise_safe_errors(self) -> None:
		trial_site = CCP283TrialSite("cc-p283-errors.test")
		_sdk, name_match = _load_sdk_for_site(trial_site)

		with self.assertRaises(TypeError):
			name_match.IcaoNameMatchKey(variation_dictionary=object())
		with self.assertRaises(TypeError):
			name_match.IcaoNameMatchKey(transliteration_provider=object())
		with self.assertRaises(name_match.NameMatchError):
			name_match.StaticNameVariationDictionary(42)

		matcher = name_match.IcaoNameMatchKey(
			variation_dictionary=name_match.StaticNameVariationDictionary(),
			transliteration_provider=None,
		)
		for non_text in (None, 123, ["Ivan"]):
			with self.subTest(non_text=non_text), self.assertRaises(TypeError):
				matcher.key(non_text)
		with self.assertRaises(name_match.NameMatchError):
			matcher.key("A" * (name_match.MAX_NAME_LENGTH + 1))
		# Hangul is outside built-in and provider-backed scripts; raw name must not leak in error text.
		with self.assertRaises(name_match.UnsupportedScriptError) as raised:
			matcher.mrz("홍길동")
		self.assertNotIn("홍길동", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
