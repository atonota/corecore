# SPDX-License-Identifier: MIT
"""CC-P402: the /panel startup screen separates loading, verified error and recovery without unverified causes.

Expected behaviour from task CC-P402:

- CC-P402-A: missing, unreadable and invalid Vite manifests are tested separately. The page never
  claims an unverified installation cause ("not installed") and never exposes file
  paths, configuration keys or internal exception details.
- CC-P402-B: when the manifest is valid, the HTML does not leave a bare empty `#root`; it separates
  loading, verified error and recovery with an assistive status region (`role="status"`,
  `aria-live="polite"`), manual retry on the same address, site home navigation and no automatic
  refresh loop.
- CC-P402-C: manual retry preserves the original `/panel/...` address and query string, the
  startup fallback is removed once the application mounts `#root`, and `<noscript>` provides a
  distinct instruction when JavaScript is turned off.
- Out of scope invariants: Content-Security-Policy is not relaxed, and guest sign-in redirects and
  record previews stay unchanged.
"""

from __future__ import annotations

import csv
from html.parser import HTMLParser
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import unquote

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

PACKAGE_ROOT = APP_ROOT / "platform_core"
PANEL_HTML = PACKAGE_ROOT / "www" / "panel.html"
PANEL_CSS = PACKAGE_ROOT / "public" / "panel" / "panel.bundle.css"
PANEL_SCRIPT = PACKAGE_ROOT / "public" / "panel" / "panel-focus.bundle.js"
TR_CATALOG = PACKAGE_ROOT / "translations" / "tr.csv"

VALID_MANIFEST = {
	"index.html": {
		"file": "assets/index-B1x_9a.js",
		"isEntry": True,
		"imports": ["_vendor-C2.js"],
		"css": ["assets/index-E4.css"],
	},
	"_vendor-C2.js": {"file": "assets/vendor-C2.js"},
}

FORBIDDEN_CAUSE_PHRASES = (
	"not installed",
	"The panel files are not installed on this site.",
	"kurulmamış",
	"Panelin dosyaları bu siteye kurulmamış.",
)


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


def _turkish_catalog() -> dict[str, str]:
	translations: dict[str, str] = {}
	with TR_CATALOG.open(encoding="utf-8", newline="") as stream:
		for row in csv.reader(stream):
			if len(row) >= 2 and row[0]:
				translations[row[0]] = row[1]
	return translations


class _StartupHtmlInspector(HTMLParser):
	"""Collect elements, attributes and visible text from rendered `/panel` HTML."""

	def __init__(self, markup: str) -> None:
		super().__init__()
		self.tags: list[tuple[str, dict[str, str | None]]] = []
		self.ids: set[str] = set()
		self.links: list[str] = []
		self.meta_refresh = False
		self.inline_scripts = 0
		self.inline_styles = 0
		self._in_script = False
		self._script_has_src = False
		self.feed(markup)

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		attributes = dict(attrs)
		self.tags.append((tag, attributes))
		element_id = attributes.get("id")
		if element_id:
			self.ids.add(element_id)
		if tag == "a" and attributes.get("href"):
			self.links.append(str(attributes["href"]))
		if tag == "meta" and (attributes.get("http-equiv") or "").lower() == "refresh":
			self.meta_refresh = True
		if "style" in attributes:
			self.inline_styles += 1
		if tag == "style":
			self.inline_styles += 1
		if tag == "script":
			self._in_script = True
			self._script_has_src = bool(attributes.get("src"))

	def handle_data(self, text: str) -> None:
		if self._in_script and not self._script_has_src and text.strip():
			self.inline_scripts += 1

	def handle_endtag(self, tag: str) -> None:
		if tag == "script":
			self._in_script = False
			self._script_has_src = False

	def has_attr(self, attr_name: str, expected: str | None = None) -> bool:
		for _tag, attributes in self.tags:
			if attr_name not in attributes:
				continue
			if expected is None or attributes.get(attr_name) == expected:
				return True
		return False


def _render_panel_markup(context: dict[str, object], language: str = "en") -> tuple[str, list[tuple[str, str]]]:
	"""Render `www/panel.html` with Jinja2 when available, or a strict subset fallback for bench-free CI."""
	catalog = _turkish_catalog() if language == "tr" else {}
	included: list[tuple[str, str]] = []

	def translate(source_text: str, **_options: object) -> str:
		return catalog.get(source_text, source_text)

	def include_style(bundle_name: str) -> str:
		included.append(("style", bundle_name))
		return ""

	def include_script(bundle_name: str) -> str:
		included.append(("script", bundle_name))
		return ""

	template_source = PANEL_HTML.read_text(encoding="utf-8")
	if importlib.util.find_spec("jinja2") is not None:
		from jinja2 import StrictUndefined
		from jinja2.sandbox import SandboxedEnvironment

		environment = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined)
		environment.globals.update(
			_=translate,
			include_style=include_style,
			include_script=include_script,
		)
		return environment.from_string(template_source).render(**context), included

	# Minimal bench-free renderer for `www/panel.html` when Jinja2 is not installed in dev-tests.
	from html import escape

	record_preview = context.get("record_preview")
	if record_preview:
		preview = dict(record_preview)  # type: ignore[arg-type]
		lang_code = escape(str(context.get("panel_language") or "en"), quote=True)
		return (
			f'<!DOCTYPE html><html lang="{lang_code}"><head><title>{escape(str(preview["title"]))}</title>'
			f'</head><body><main><h1>{escape(str(preview["title"]))}</h1>'
			f'<a href="{escape(str(preview["login"]), quote=True)}">{escape(str(preview["description"]))}</a>'
			"</main></body></html>",
			included,
		)

	panel_assets = context.get("panel_assets")
	body = template_source.split("{% else %}", 1)[1].rsplit("{% endif %}", 1)[0]

	def render_conditionals(block: str) -> str:
		pattern = re.compile(
			r"\{%-?\s*if\s+panel_assets is defined and panel_assets\s*-?%\}(.*?)"
			r"(?:\{%-?\s*else\s*-?%\}(.*?))?\{%-?\s*endif\s*-?%\}",
			re.DOTALL,
		)
		while match := pattern.search(block):
			chosen = match.group(1) if panel_assets else (match.group(2) or "")
			block = block[: match.start()] + chosen + block[match.end() :]
		return block

	body = render_conditionals(body)
	body = re.sub(r"\{#.*?#\}", "", body, flags=re.DOTALL)

	def render_loops(block: str) -> str:
		loop_pattern = re.compile(
			r"\{%-?\s*for\s+href\s+in\s+panel_assets\.(styles|preloads)\s*-?%\}(.*?)\{%-?\s*endfor\s*-?%\}",
			re.DOTALL,
		)
		while match := loop_pattern.search(block):
			items = getattr(panel_assets, match.group(1), ()) if panel_assets else ()
			expanded = "".join(
				match.group(2).replace("{{ href | e }}", escape(str(href), quote=True)) for href in items
			)
			block = block[: match.start()] + expanded + block[match.end() :]
		return block

	body = render_loops(body)
	body = re.sub(
		r"\{\{\s*include_style\('([^']+)'\)\s*\}\}",
		lambda match: include_style(match.group(1)),
		body,
	)
	body = re.sub(
		r"\{\{\s*include_script\('([^']+)'\)\s*\}\}",
		lambda match: include_script(match.group(1)),
		body,
	)
	body = re.sub(
		r"""\{\{\s*_\("([^"]+)",\s*context="shell\.panel"\)\s*\|\s*e\s*\}\}""",
		lambda match: escape(translate(match.group(1)), quote=True),
		body,
	)
	replacements = {
		"panel_language | default('en', true) | e": escape(
			str(context.get("panel_language") or "en"), quote=True
		),
		"panel_csrf_token | default('', true) | e": escape(
			str(context.get("panel_csrf_token") or ""), quote=True
		),
		"panel_retry_url | default('/panel', true) | e": escape(
			str(context.get("panel_retry_url") or "/panel"), quote=True
		),
		"panel_csp_nonce | e": escape(str(context.get("panel_csp_nonce") or ""), quote=True),
		"panel_assets.script | e": escape(
			str(getattr(panel_assets, "script", "") if panel_assets else ""), quote=True
		),
	}
	for expression, rendered_text in replacements.items():
		body = re.sub(r"\{\{\s*" + re.escape(expression) + r"\s*\}\}", lambda _m, out=rendered_text: out, body)
	return body, included


def _build_stand_in_frappe() -> dict[str, object]:
	"""Stand-in modules so `platform_core.www.panel` runs in bench-free CI."""

	class RedirectSignal(Exception):
		def __init__(self, status_code: int = 302) -> None:
			super().__init__(status_code)
			self.status_code = status_code

	class AttributeDict(dict):
		def __getattr__(self, key: str) -> object:
			try:
				return self[key]
			except KeyError as missing:
				raise AttributeError(key) from missing

		def __setattr__(self, key: str, assigned: object) -> None:
			self[key] = assigned

	frappe_mod = SimpleNamespace()
	frappe_mod.Redirect = RedirectSignal
	frappe_mod._dict = AttributeDict
	frappe_mod._ = lambda text, context=None: text
	frappe_mod.conf = AttributeDict()
	frappe_mod.local = SimpleNamespace(
		lang="en",
		path="panel",
		response_headers={},
		flags=AttributeDict(redirect_location=None),
		request=SimpleNamespace(path="/panel", query_string=b"", cookies={"sid": "sid-panel-admin"}),
		session=AttributeDict(user="admin@cc-p402.example.test", sid="sid-panel-admin"),
	)
	frappe_mod.request = frappe_mod.local.request
	frappe_mod.get_request_header = lambda name, default=None: None

	sessions_mod = SimpleNamespace(get_csrf_token=lambda: secrets.token_hex(16))
	utils_mod = SimpleNamespace(
		get_url=lambda route="", **_kw: f"http://test-cc-p402.localhost{route}",
		orjson_dumps=lambda payload, **_kw: json.dumps(payload).encode("utf-8"),
		cint=lambda number=0: int(float(number or 0)),
	)
	utils_response_mod = SimpleNamespace(json_handler=str, make_logs=lambda: None)
	api_mod = SimpleNamespace(
		ApiVersion=SimpleNamespace(V1="v1", V2="v2"),
		get_api_version=lambda: "v1",
	)
	werkzeug_mod = SimpleNamespace()
	werkzeug_wrappers = SimpleNamespace(Request=object, Response=object)

	import types

	def as_module(module_name: str, namespace: SimpleNamespace) -> types.ModuleType:
		mod = types.ModuleType(module_name)
		vars(mod).update(vars(namespace))
		return mod

	frappe_module = as_module("frappe", frappe_mod)
	frappe_module.__path__ = []
	frappe_utils_module = as_module("frappe.utils", utils_mod)
	frappe_utils_module.__path__ = []
	werkzeug_module = as_module("werkzeug", werkzeug_mod)
	werkzeug_module.__path__ = []
	return {
		"frappe": frappe_module,
		"frappe.sessions": as_module("frappe.sessions", sessions_mod),
		"frappe.utils": frappe_utils_module,
		"frappe.utils.response": as_module("frappe.utils.response", utils_response_mod),
		"frappe.api": as_module("frappe.api", api_mod),
		"werkzeug": werkzeug_module,
		"werkzeug.wrappers": as_module("werkzeug.wrappers", werkzeug_wrappers),
	}


class TestCcP402PanelStartupContract(unittest.TestCase):
	"""Acceptance checks for CC-P402-A, CC-P402-B and CC-P402-C across context, template and scripts."""

	def setUp(self) -> None:
		self.scratch = tempfile.TemporaryDirectory(prefix="cc-p402-")
		self.addCleanup(self.scratch.cleanup)
		self.csrf_token = secrets.token_hex(16)
		if REAL_FRAPPE:
			import frappe

			self.frappe = frappe
		else:
			for loaded_name in [
				name
				for name in list(sys.modules)
				if name == "platform_core" or name.startswith("platform_core.")
			]:
				sys.modules.pop(loaded_name, None)
			stand_ins = _build_stand_in_frappe()
			self.enterContext(patch.dict(sys.modules, stand_ins))
			self.frappe = stand_ins["frappe"]

		self.panel_assets = importlib.import_module("platform_core.shell.panel_assets")
		self.headers_mod = importlib.import_module("platform_core.shell.headers")
		self.panel_page = importlib.import_module("platform_core.www.panel")

	def _write_manifest(self, filename: str, raw_bytes: bytes) -> Path:
		target = Path(self.scratch.name) / filename
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_bytes(raw_bytes)
		return target

	def _evaluate_panel(
		self,
		*,
		manifest_setting: str | None,
		route_path: str = "panel",
		query_string: bytes = b"",
		language: str = "tr",
		signed_in: bool = True,
	) -> tuple[dict[str, object], dict[str, str], str, list[tuple[str, str]]]:
		response_headers: dict[str, str] = {}
		raw_route = "/" + route_path.lstrip("/") if not route_path.startswith("/") else route_path
		request_path = unquote(raw_route) if not raw_route.startswith("//") and "://" not in raw_route else raw_route
		fake_request = SimpleNamespace(
			path=request_path,
			query_string=query_string,
			cookies={"sid": "sid-cc-p402"} if signed_in else {},
		)
		conf_mapping = (
			{self.panel_assets.SITE_CONFIG_KEY: manifest_setting}
			if manifest_setting is not None
			else {}
		)
		context = self.frappe._dict()
		with (
			patch.dict(os.environ, {}, clear=False),
			patch.object(self.frappe.local, "response_headers", response_headers, create=True),
			patch.object(self.frappe.local, "lang", language, create=True),
			patch.object(self.frappe.local, "path", route_path.lstrip("/"), create=True),
			patch.object(self.frappe.local, "request", fake_request, create=True),
			patch.object(self.frappe, "request", fake_request, create=True),
			patch.object(self.panel_assets, "frappe", SimpleNamespace(conf=conf_mapping)),
			patch.object(self.panel_page, "has_session_cookie", return_value=signed_in),
			patch.object(self.panel_page, "session_csrf_token", return_value=self.csrf_token),
		):
			os.environ.pop(self.panel_assets.ENV_KEY, None)
			self.panel_page.get_context(context)
		markup, included = _render_panel_markup(context, language=language)
		return dict(context), response_headers, markup, included

	def test_cc_p402_a_missing_unreadable_and_invalid_manifests_hide_unverified_causes_and_paths(self) -> None:
		unreadable_file = self._write_manifest("secret-folder/unreadable-manifest.json", b"{}")
		unreadable_file.chmod(0o000)
		self.addCleanup(unreadable_file.chmod, stat.S_IRUSR | stat.S_IWUSR)

		corrupted_file = self._write_manifest("broken-folder/invalid-json.json", b"{broken-json")
		traversal_file = self._write_manifest(
			"traversal-folder/bad-entry.json",
			json.dumps({"index.html": {"file": "assets/../escape.js", "isEntry": True}}).encode("utf-8"),
		)
		missing_file = Path(self.scratch.name) / "absent-folder" / "missing-manifest.json"

		cases: dict[str, str | None] = {
			"unset_manifest": None,
			"missing_manifest": str(missing_file),
			"unreadable_manifest_directory": self.scratch.name,
			"invalid_json_manifest": str(corrupted_file),
			"invalid_entry_manifest": str(traversal_file),
		}
		if os.geteuid() != 0:
			cases["unreadable_manifest_permissions"] = str(unreadable_file)

		for case_name, manifest_location in cases.items():
			for language in ("en", "tr"):
				with self.subTest(case=case_name, language=language):
					with self.assertLogs("platform_core.shell.panel_assets", level="WARNING"):
						context, headers, markup, included = self._evaluate_panel(
							manifest_setting=manifest_location,
							route_path="panel/invoices/INV-402",
							query_string=b"tab=lines",
							language=language,
						)

					self.assertIsNone(context.get("panel_assets"))
					self.assertEqual(headers.get("Content-Security-Policy"), self.headers_mod.STRICT_CSP)
					self.assertEqual(headers.get("Cache-Control"), "private, no-store")
					for phrase in FORBIDDEN_CAUSE_PHRASES:
						self.assertNotIn(phrase.lower(), markup.lower())
					self.assertNotIn(self.panel_assets.SITE_CONFIG_KEY, markup)
					self.assertNotIn(self.panel_assets.ENV_KEY, markup)
					self.assertNotIn(Path(self.scratch.name).name, markup)
					if manifest_location:
						self.assertNotIn(manifest_location, markup)
						self.assertNotIn(Path(manifest_location).name, markup)
					for technical_leak in ("Permission denied", "No such file", "Is a directory", "Traceback"):
						self.assertNotIn(technical_leak, markup)

					parsed = _StartupHtmlInspector(markup)
					self.assertFalse(parsed.meta_refresh)
					self.assertEqual(parsed.inline_scripts, 0)
					self.assertEqual(parsed.inline_styles, 0)
					self.assertTrue(parsed.has_attr("data-panel-state", "error"))
					self.assertTrue(parsed.has_attr("data-panel-loading"))
					self.assertIn("/panel/invoices/INV-402?tab=lines", parsed.links)
					self.assertIn("/", parsed.links)
					self.assertIn(("style", "panel.bundle.css"), included)
					self.assertIn(("script", "panel-focus.bundle.js"), included)

	def test_cc_p402_b_valid_manifest_separates_loading_verified_error_and_recovery_without_blank_shell(
		self,
	) -> None:
		manifest_file = self._write_manifest(
			".vite/manifest.json",
			json.dumps(VALID_MANIFEST).encode("utf-8"),
		)
		context, headers, markup, included = self._evaluate_panel(
			manifest_setting=str(manifest_file),
			route_path="panel/orders/ORD-19",
			query_string=b"view=summary",
			language="tr",
		)

		self.assertIsNotNone(context.get("panel_assets"))
		nonce = str(context["panel_csp_nonce"])
		self.assertEqual(headers.get("Content-Security-Policy"), self.headers_mod.panel_csp(nonce))
		self.assertEqual(
			headers.get("Content-Security-Policy-Report-Only"),
			self.headers_mod.TRUSTED_TYPES_REPORT_ONLY,
		)
		for phrase in FORBIDDEN_CAUSE_PHRASES:
			self.assertNotIn(phrase.lower(), markup.lower())

		parsed = _StartupHtmlInspector(markup)
		self.assertIn("root", parsed.ids)
		self.assertIn("panel-startup", parsed.ids)
		self.assertFalse(parsed.meta_refresh)
		self.assertEqual(parsed.inline_scripts, 0)
		self.assertEqual(parsed.inline_styles, 0)
		self.assertTrue(parsed.has_attr("data-panel-state", "loading"))
		self.assertTrue(parsed.has_attr("data-panel-loading"))
		self.assertTrue(parsed.has_attr("data-panel-error"))
		self.assertTrue(parsed.has_attr("data-panel-recovery"))
		self.assertTrue(parsed.has_attr("role", "status"))
		self.assertTrue(parsed.has_attr("aria-live", "polite"))
		self.assertIn("/panel/orders/ORD-19?view=summary", parsed.links)
		self.assertIn("/", parsed.links)
		self.assertIn(("style", "panel.bundle.css"), included)
		self.assertIn(("script", "panel-focus.bundle.js"), included)

	def test_cc_p402_c_retry_url_keeps_same_origin_route_and_script_removes_fallback_when_ready(
		self,
	) -> None:
		manifest_file = self._write_manifest(
			".vite/manifest.json",
			json.dumps(VALID_MANIFEST).encode("utf-8"),
		)
		context, _headers, markup, _included = self._evaluate_panel(
			manifest_setting=str(manifest_file),
			route_path="panel/customers/Acme%20Ltd",
			query_string=b"filter=active&page=3",
			language="tr",
		)
		from html import unescape

		plain_markup = unescape(markup)
		self.assertEqual(context.get("panel_retry_url"), "/panel/customers/Acme%20Ltd?filter=active&page=3")
		reserved_context, _res_headers, reserved_markup, _res_inc = self._evaluate_panel(
			manifest_setting=str(manifest_file),
			route_path="panel/invoices/FAT%23402%3Frev",
			query_string=b"tab=lines",
			language="tr",
		)
		self.assertEqual(
			reserved_context.get("panel_retry_url"),
			"/panel/invoices/FAT%23402%3Frev?tab=lines",
		)
		self.assertIn('href="/panel/invoices/FAT%23402%3Frev?tab=lines"', reserved_markup)
		self.assertIn("Paneli kullanmak için JavaScript'i açın.", plain_markup)
		self.assertIn(
			"Tarayıcı ayarlarından JavaScript'i açtıktan sonra bu sayfayı yeniden deneyin.",
			plain_markup,
		)
		self.assertIn("Sorun sürerse sitenin ana sayfasına gidin.", plain_markup)
		self.assertIn("Tekrar deneyin", plain_markup)
		self.assertIn("Sitenin ana sayfasına gidin", plain_markup)

		for unsafe_route in ("//evil.example/panel", "https://evil.example/panel", "javascript:alert(1)"):
			safe_context, _safe_headers, _safe_markup, _safe_inc = self._evaluate_panel(
				manifest_setting=None,
				route_path=unsafe_route,
				query_string=b"next=1",
				language="en",
			)
			self.assertTrue(str(safe_context.get("panel_retry_url")).startswith("/panel"))
			self.assertFalse(str(safe_context.get("panel_retry_url")).startswith("//"))

		script_source = PANEL_SCRIPT.read_text(encoding="utf-8")
		self.assertIn("MutationObserver", script_source)
		self.assertIn("panel-startup", script_source)
		self.assertNotIn("setInterval", script_source)
		for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
			self.assertNotIn(sink, script_source)

	def test_cc_p402_preserves_guest_redirect_and_record_preview(self) -> None:
		flags_obj = getattr(self.frappe.local, "flags", None)
		if flags_obj is None:
			flags_obj = self.frappe._dict(redirect_location=None)
			self.frappe.local.flags = flags_obj
		previous_redirect = getattr(flags_obj, "redirect_location", None)
		self.addCleanup(setattr, flags_obj, "redirect_location", previous_redirect)
		with self.assertRaises(self.frappe.Redirect):
			self._evaluate_panel(
				manifest_setting=None,
				route_path="panel/records/Sample",
				signed_in=False,
			)
		self.assertEqual(
			self.frappe.local.flags.redirect_location,
			"/login?redirect-to=/panel/records/Sample",
		)


if REAL_FRAPPE:
	import frappe as _live_frappe
	from frappe.tests import IntegrationTestCase as _FrappeIntegrationTestCase
	from frappe.tests.test_api import make_request as _make_request
	from frappe.utils import get_test_client as _get_test_client

	class TestCcP402LiveHttp(_FrappeIntegrationTestCase):
		"""Live HTTP checks against `/panel` on the isolated Frappe test site (rule D-6)."""

		def setUp(self) -> None:
			self.scratch = tempfile.TemporaryDirectory(prefix="cc-p402-http-")
			self.addCleanup(self.scratch.cleanup)
			self.created_users: list[str] = []

		def tearDown(self) -> None:
			_live_frappe.db.rollback()
			_live_frappe.set_user("Administrator")
			for email in self.created_users:
				if _live_frappe.db.exists("User", email):
					_live_frappe.delete_doc("User", email, ignore_permissions=True, force=True)
			_live_frappe.db.commit()

		def _signed_in_client(self):
			email = f"cc-p402-{_live_frappe.generate_hash(length=8)}@example.test"
			password = f"CcP402!{_live_frappe.generate_hash(length=12)}"
			account = _live_frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Deneme",
					"last_name": "Yonetici",
					"new_password": password,
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
			self.assertEqual(account.user_type, "Website User")
			self.created_users.append(email)
			_live_frappe.db.commit()

			client = _get_test_client()
			base_url = f"http://{_live_frappe.local.site}"
			login_reply = _make_request(
				target=client.post,
				args=("/api/method/login",),
				kwargs={"base_url": base_url, "data": {"usr": email, "pwd": password}},
			)
			self.assertEqual(login_reply.status_code, 200)
			return client, base_url

		def test_cc_p402_live_http_unreadable_and_valid_manifests(self) -> None:
			from platform_core.shell import panel_assets
			from platform_core.shell.headers import STRICT_CSP

			client, base_url = self._signed_in_client()
			unreadable = Path(self.scratch.name) / "unreadable-manifest.json"
			unreadable.write_text("{broken", encoding="utf-8")

			with patch.object(panel_assets, "manifest_path", return_value=str(unreadable)):
				reply = _make_request(
					target=client.get,
					args=("/panel/orders/ORD%23402?tab=items&_lang=tr",),
					kwargs={"base_url": base_url},
				)
			body = reply.get_data(as_text=True)
			self.assertEqual(reply.status_code, 200)
			self.assertEqual(reply.headers.get("Content-Security-Policy"), STRICT_CSP)
			for phrase in FORBIDDEN_CAUSE_PHRASES:
				self.assertNotIn(phrase.lower(), body.lower())
			self.assertNotIn(str(unreadable), body)
			self.assertIn("/panel/orders/ORD%23402?tab=items", body)
			self.assertIn("Tekrar deneyin", body)

			valid_manifest = Path(self.scratch.name) / "valid-manifest.json"
			valid_manifest.write_text(json.dumps(VALID_MANIFEST), encoding="utf-8")
			with patch.object(panel_assets, "manifest_path", return_value=str(valid_manifest)):
				valid_reply = _make_request(
					target=client.get,
					args=("/panel/orders/ORD-402?tab=items&_lang=tr",),
					kwargs={"base_url": base_url},
				)
			valid_body = valid_reply.get_data(as_text=True)
			self.assertEqual(valid_reply.status_code, 200)
			self.assertIn('id="root"', valid_body)
			self.assertIn('id="panel-startup"', valid_body)
			self.assertIn('data-panel-state="loading"', valid_body)


if __name__ == "__main__":
	unittest.main()
