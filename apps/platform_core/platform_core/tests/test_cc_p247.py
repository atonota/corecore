# SPDX-License-Identifier: MIT
"""CC-P247: the shell bootstrap returns the measurement system of the user's country.

Expected behaviour comes from task CC-P247 (requirement G-171):

- `contracts/locales.json` lists "metric" or "imperial" for every country.
- CC-P247-A: a user whose country is Turkey opens the panel. The bootstrap returns "metric".
- CC-P247-B: a user whose country is the United States opens the panel. The bootstrap returns
  "imperial".
- A user whose country is unknown gets "metric".

Each test builds its own `CCP247Sandbox` with its own site, user and settings. The users carry an
interface language whose region points the other way, so the language region cannot decide. Both
samples run through the product entry point `platform_core.api.shell.get_bootstrap`. Only the
Frappe framework boundary is stood in. All data is synthetic.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
LOCALES = ROOT / "contracts" / "locales.json"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


class StandInValidationError(Exception):
	pass


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when no Frappe bench is installed."""
	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "UTC")
	frappe_mod = _module(
		"frappe",
		whitelist=_decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=StandInValidationError,
		utils=frappe_utils,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"frappe.desk": _module("frappe.desk"),
		"frappe.desk.desktop": _module("frappe.desk.desktop", get_workspaces=None),
		"frappe.desk.doctype": _module("frappe.desk.doctype"),
		"frappe.desk.doctype.sidebar": _module("frappe.desk.doctype.sidebar"),
		"frappe.desk.doctype.sidebar.sidebar": _module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=None,
			resolve_sidebar=None,
		),
		"frappe.desk.utils": _module("frappe.desk.utils", is_item_allowed=None),
		"frappe.locale": _module(
			"frappe.locale",
			get_date_format=None,
			get_first_day_of_the_week=None,
			get_locale_value=None,
			get_time_format=None,
		),
		"frappe.translate": _module("frappe.translate", get_all_languages=None),
		"werkzeug": _module("werkzeug"),
		"werkzeug.wrappers": _module("werkzeug.wrappers", Response=object),
		"redis": _module("redis"),
		"redis.exceptions": _module("redis.exceptions", ConnectionError=OSError, TimeoutError=TimeoutError),
		"pydantic": _module(
			"pydantic", BaseModel=object, ConfigDict=dict, Field=_decorator, ValidationError=ValueError
		),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, require_session=None
		),
		"platform_core.shell.request_policy": _module(
			"platform_core.shell.request_policy", BootstrapQuery=object, validate_query=None
		),
		"platform_core.shell.cache": _module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="bootstrap:",
			bootstrap_generation=None,
			initialize_bootstrap_generation=None,
			permission_version=None,
		),
		"platform_core.shell.branding": _module("platform_core.shell.branding", site_branding=None),
		"platform_core.shell.term_overrides": _module(
			"platform_core.shell.term_overrides", site_terms=lambda language: {}
		),
	}


def _load():
	names = (
		"platform_core.api.shell",
		"platform_core.shell.bootstrap",
		"platform_core.shell.session_locale",
		"platform_core.market_gate",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


shell_api, bootstrap, session_locale, market_gate = _load()


class Settings(dict):
	"""Site configuration that reads like `frappe.conf`."""

	def __getattr__(self, key):
		return self.get(key)


class SiteCache:
	def __init__(self):
		self.values = {}

	def get_value(self, key, user=None, expires=False):
		return self.values.get((user, key))

	def set_value(self, key, cached_payload, user=None, expires_in_sec=None):
		self.values[(user, key)] = cached_payload

	def delete_value(self, key, user=None):
		self.values.pop((user, key), None)


class SiteDatabase:
	"""Frappe defaults, User rows, System Settings and Country rows of one synthetic site."""

	def __init__(self, user: str, language: str, country: str | None, countries: dict[str, str]):
		self.defaults = {(user, "country"): country} if country is not None else {}
		self.users = {user: {"language": language, "time_zone": "UTC"}}
		self.countries = countries

	def get_default(self, key, parent="__default"):
		return self.defaults.get((parent, key))

	def set_default(self, key, setting, parent="__default"):
		self.defaults[(parent, key)] = setting

	def get_value(self, doctype, name, field):
		if doctype == "User":
			return self.users.get(name, {}).get(field)
		if doctype == "Country" and field == "code":
			return self.countries.get(name)
		return None

	def get_single_value(self, doctype, field):
		return None


class CCP247Sandbox:
	"""One isolated cc-p247 trial site with one synthetic user."""

	def __init__(self, site: str, user: str, language: str, country: str | None, countries=None):
		self.site = site
		self.user = user
		self.db = SiteDatabase(user, language, country, countries or {})
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(lang=language.split("-")[0], site=site, response={}),
			conf=Settings(developer_mode=0),
			db=self.db,
			cache=SiteCache(),
			form_dict={},
			PermissionError=PermissionError,
			ValidationError=StandInValidationError,
			_=lambda text, context=None: text,
			throw=self._throw,
			get_roles=lambda _user: ["Website User"],
			get_cached_value=lambda _doctype, _name, _field: None,
			get_cached_doc=lambda _doctype, name: SimpleNamespace(full_name="CC P247 Trial User"),
			get_installed_apps=lambda: ["frappe", "platform_core"],
			get_system_settings=lambda _key: None,
		)

	@staticmethod
	def _throw(message, error=StandInValidationError):
		raise error(message)

	def open_panel(self) -> dict:
		"""Call the bootstrap endpoint the way the panel does when it opens."""
		framework_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "UTC")
		context = SimpleNamespace(perm_ctx=SimpleNamespace(), workspaces={}, private_rows={}, bases=[])
		with ExitStack() as stack:
			stack.enter_context(
				patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": framework_utils})
			)
			for module in (shell_api, bootstrap, session_locale, market_gate):
				stack.enter_context(patch.object(module, "frappe", self.frappe))
			for name, stand_in in {
				"require_session": lambda: self.frappe.session.user,
				"validate_query": lambda _query: None,
				"conditional_response": lambda payload, _user, _compact: payload,
			}.items():
				stack.enter_context(patch.object(shell_api, name, stand_in))
			stack.enter_context(patch.object(bootstrap, "site_terms", lambda language: {}))
			for name, stand_in in {
				"bootstrap_generation": lambda _user: "generation-1",
				"initialize_bootstrap_generation": lambda _user: "generation-1",
				"permission_version": lambda: "permission-1",
				"get_workspaces": lambda: {"pages": []},
				"get_navigable_modules": lambda: [],
				"SidebarContext": SimpleNamespace(for_modules=lambda _modules, _user: context),
				"resolve_sidebar": lambda *_args: None,
				"get_all_languages": lambda with_language_name=False: [],
				"get_date_format": lambda _language: "dd-mm-yyyy",
				"get_time_format": lambda _language: "HH:mm:ss",
				"get_first_day_of_the_week": lambda _language: "Monday",
				"get_locale_value": lambda _key, _language: None,
				"get_system_timezone": lambda: "UTC",
				"cint": int,
				"site_branding": lambda: {},
			}.items():
				stack.enter_context(patch.object(bootstrap, name, stand_in))
			entry = getattr(shell_api.get_bootstrap, "__wrapped__", shell_api.get_bootstrap)
			return entry()


class TestCCP247MeasurementSystemOfCountry(unittest.TestCase):
	def test_cc_p247_a_user_in_turkey_gets_metric(self):
		# The English (United States) interface would point to imperial. The country decides.
		sandbox = CCP247Sandbox("cc-p247-a.test", "trial.tr@cc-p247-a.test", "en-US", "TR")
		payload = sandbox.open_panel()
		self.assertEqual(payload["locale"]["measurement_system"], "metric")

	def test_cc_p247_b_user_in_united_states_gets_imperial(self):
		# The Turkish interface would point to metric. The country decides.
		sandbox = CCP247Sandbox("cc-p247-b.test", "trial.us@cc-p247-b.test", "tr-TR", "US")
		payload = sandbox.open_panel()
		self.assertEqual(payload["locale"]["measurement_system"], "imperial")

	def test_country_stored_as_a_frappe_country_name_is_read(self):
		sandbox = CCP247Sandbox(
			"cc-p247-c.test",
			"trial.name@cc-p247-c.test",
			"tr-TR",
			"United States",
			countries={"United States": "us"},
		)
		self.assertEqual(sandbox.open_panel()["locale"]["measurement_system"], "imperial")

	def test_unknown_country_gets_metric(self):
		for country in (None, "", "Atlantis", "ZZ"):
			with self.subTest(country=country):
				sandbox = CCP247Sandbox("cc-p247-d.test", "trial.none@cc-p247-d.test", "en-GB", country)
				self.assertEqual(sandbox.open_panel()["locale"]["measurement_system"], "metric")

	def test_users_own_choice_wins_over_the_country(self):
		sandbox = CCP247Sandbox("cc-p247-e.test", "trial.choice@cc-p247-e.test", "en-US", "US")
		sandbox.db.set_default("measurement_system", "metric", sandbox.user)
		self.assertEqual(sandbox.open_panel()["locale"]["measurement_system"], "metric")


class TestCCP247Table(unittest.TestCase):
	def test_app_table_is_the_contract_table(self):
		contract = json.loads(LOCALES.read_text(encoding="utf-8"))["measurement_systems"]
		default, countries = session_locale.measurement_system_table()
		self.assertEqual(default, contract["default"])
		self.assertEqual(countries, contract["countries"])

	def test_resolver_takes_its_table_and_country_reader_from_the_constructor(self):
		resolver = session_locale.MeasurementSystemResolver(
			table=("metric", {"US": "imperial"}), country_reader=lambda _user: "US"
		)
		self.assertEqual(resolver.for_country("us"), "imperial")
		self.assertEqual(resolver.for_country("DE"), "metric")
		self.assertEqual(resolver.for_country(None), "metric")

	def test_table_with_an_unknown_system_is_refused(self):
		with self.assertRaises(ValueError):
			session_locale.MeasurementSystemResolver(table=("metric", {"US": "us-customary"}))


if __name__ == "__main__":
	unittest.main()
