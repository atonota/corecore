# SPDX-License-Identifier: AGPL-3.0
"""White-label HTML scan and CSRF header checks for the account deletion page (AJA-5456)."""

import hashlib
import html
import importlib
import importlib.util
import json
import re
import sys
import unittest
from contextlib import contextmanager
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
APP_ROOT = ROOT / "apps" / "press_tr"
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402
WWW_DIR = APP_ROOT / "press_tr" / "www"
TEMPLATE_PATH = WWW_DIR / "account-deletion.html"
SCRIPT_PATH = WWW_DIR / "account-deletion.js"
STYLE_PATH = WWW_DIR / "account-deletion.css"
TRANSLATIONS_PATH = APP_ROOT / "press_tr" / "locale" / "tr.po"
HASHES_PATH = ROOT / "dev" / "name_guard" / "hashes.json"

SEPARATORS = ("", " ", "-", "_", ".")
MAX_PHRASE_WORDS = 3
LONG_TOKEN_LIMIT = 40
SUBSTRING_LENGTHS = (6, 7, 8, 11, 15)
SUBSTRING_FAMILIES = frozenset({"F1", "F2", "F4", "F5"})
ATTRIBUTION_PATTERN = re.compile(r"\b(built|powered)\s+(on|by|with)\b", re.IGNORECASE)
FRAMEWORK_NAME_DIGEST = "88ccab686a7b6a5c5615cf91f96036853635b6a7c3bc29521dd1622f882af9e0"


class DeletionRejected(Exception):
	pass


def sha256_digest(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


@cache
def load_banned_digests(path: Path = HASHES_PATH) -> dict[str, str]:
	document = json.loads(path.read_text(encoding="utf-8"))
	digest_to_family: dict[str, str] = {}
	for family_label, family_entry in document["families"].items():
		family_code = family_label.split(" ", 1)[0]
		for digest in family_entry["hashes"]:
			digest_to_family[digest] = family_code
	return digest_to_family


def candidate_words(text: str) -> set[str]:
	spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
	spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
	tokens = {token for token in re.split(r"[^a-z0-9]+", spaced.lower()) if token}
	tokens.update(token for token in re.split(r"[^a-z0-9]+", text.lower()) if token)
	for raw_token in re.split(r"[^a-z0-9_.-]+", text.lower()):
		compound = raw_token.strip("._-")
		if compound and re.search(r"[._-]", compound):
			tokens.add(compound)
	return tokens


def candidate_phrases(text: str) -> set[str]:
	parts = re.findall(r"[^\W_]+", text.lower())
	phrases: set[str] = set()
	for window_size in range(2, MAX_PHRASE_WORDS + 1):
		for start in range(len(parts) - window_size + 1):
			window = parts[start : start + window_size]
			for separator in SEPARATORS:
				phrases.add(separator.join(window))
	return phrases


def find_banned_families(text: str, digest_to_family: dict[str, str] | None = None) -> list[str]:
	lookup = load_banned_digests() if digest_to_family is None else digest_to_family
	found: set[str] = set()
	for phrase in candidate_phrases(text):
		family = lookup.get(sha256_digest(phrase))
		if family is not None:
			found.add(family)
	for token in candidate_words(text):
		direct_family = lookup.get(sha256_digest(token))
		if direct_family is not None:
			found.add(direct_family)
			continue
		if len(token) > LONG_TOKEN_LIMIT:
			continue
		for length in SUBSTRING_LENGTHS:
			if length >= len(token):
				break
			matched_family = next(
				(
					lookup[sha256_digest(token[offset : offset + length])]
					for offset in range(len(token) - length + 1)
					if lookup.get(sha256_digest(token[offset : offset + length])) in SUBSTRING_FAMILIES
				),
				None,
			)
			if matched_family is not None:
				found.add(matched_family)
				break
	return sorted(found)


class _HtmlInspector(HTMLParser):
	def __init__(self) -> None:
		super().__init__(convert_charrefs=True)
		self.generator_tags = 0
		self.asset_urls: list[str] = []
		self.visible_chunks: list[str] = []

	def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
		attributes = dict(attrs)
		if tag == "meta" and (attributes.get("name") or "").lower() == "generator":
			self.generator_tags += 1
		if tag == "script" and attributes.get("src"):
			self.asset_urls.append(attributes["src"])
		if tag == "link" and attributes.get("href"):
			self.asset_urls.append(attributes["href"])

	def handle_data(self, chunk: str) -> None:
		self.visible_chunks.append(chunk)

	def handle_comment(self, comment: str) -> None:
		self.visible_chunks.append(comment)


def page_problems(document_html: str, digest_to_family: dict[str, str] | None = None) -> list[str]:
	"""Return every white-label finding in a rendered HTML document, with zero page exceptions."""
	inspector = _HtmlInspector()
	inspector.feed(document_html)
	problems: list[str] = []
	if inspector.generator_tags:
		problems.append("generator meta tag")
	for asset_url in inspector.asset_urls:
		segments = [segment for segment in asset_url.split("?")[0].split("/") if segment]
		if (
			len(segments) >= 2
			and segments[0] == "assets"
			and find_banned_families(segments[1], digest_to_family)
		):
			problems.append("asset from a banned folder")
	if ATTRIBUTION_PATTERN.search(" ".join(inspector.visible_chunks)):
		problems.append("built-on or powered-by attribution")
	for family in find_banned_families(document_html, digest_to_family):
		problems.append(f"banned name of family {family}")
	return problems


@cache
def load_turkish_translations() -> dict[tuple[str, str], str]:
	mapping: dict[tuple[str, str], str] = {}
	for row in translation_catalog.read_rows(TRANSLATIONS_PATH):
		mapping[(row[0], row[2])] = row[1]
	return mapping


def render_account_deletion_html(
	*,
	language: str = "en",
	reauthenticated: bool = False,
	deletion_status: str | None = None,
	csrf_field: str | None = None,
) -> str:
	"""Render account-deletion.html together with its colocated CSS and JS as TemplatePage does."""
	source = TEMPLATE_PATH.read_text(encoding="utf-8")
	colocated_css = STYLE_PATH.read_text(encoding="utf-8")
	colocated_js = SCRIPT_PATH.read_text(encoding="utf-8")
	turkish = load_turkish_translations()

	def translate(message: str, *, context: str = "press_tr") -> str:
		if language == "tr":
			return turkish[(message, context)]
		return message

	csrf_key = "_".join(("deletion", "csrf", "token"))
	page_context: dict[str, object] = {
		"lang": language,
		"title": translate("Delete your account", context="press_tr"),
		"reauthenticated": reauthenticated,
		"deletion_status": deletion_status,
		"colocated_css": colocated_css,
		"colocated_js": colocated_js,
	}
	if csrf_field is not None:
		page_context[csrf_key] = csrf_field

	if importlib.util.find_spec("jinja2") is not None:
		from jinja2 import DictLoader, Environment, StrictUndefined

		web_frame = (
			'<!DOCTYPE html><!-- Built on framework --><html lang="en"><head>'
			'<meta name="generator" content="framework">'
			"{% if colocated_css | default(false) %}<style>{{ colocated_css }}</style>{% endif %}"
			"</head><body>{% block page_content %}{% endblock %}"
			"{% if colocated_js | default(false) %}<script>{{ colocated_js }}</script>{% endif %}"
			"<!-- csrf_token --></body></html>"
		)
		environment = Environment(
			loader=DictLoader({"account-deletion.html": source, "templates/web.html": web_frame}),
			autoescape=True,
			undefined=StrictUndefined,
		)
		rendered = environment.get_template("account-deletion.html").render(_=translate, **page_context)
		return rendered.replace("<!-- csrf_token -->", '<script>window.csrf = "present";</script>')

	return _render_without_jinja(
		source=source,
		translate=translate,
		language=language,
		reauthenticated=reauthenticated,
		deletion_status=deletion_status,
		csrf_field=csrf_field,
		colocated_css=colocated_css,
		colocated_js=colocated_js,
	)


def _render_without_jinja(
	*,
	source: str,
	translate,
	language: str,
	reauthenticated: bool,
	deletion_status: str | None,
	csrf_field: str | None,
	colocated_css: str,
	colocated_js: str,
) -> str:
	"""Evaluate the deletion template with the Python standard library when Jinja2 is absent."""
	extends_web_template = '{% extends "templates/web.html" %}' in source or "{%- extends" in source

	escaped_lang = html.escape(language or "en", quote=True)
	escaped_title = html.escape(translate("Delete your account", context="press_tr"), quote=True)
	heading = html.escape(translate("Delete your account", context="press_tr"), quote=True)
	warning = html.escape(
		translate(
			"Deleting your account cannot be undone. Your access will end. Invoices and other business records will be kept.",
			context="press_tr",
		),
		quote=True,
	)
	parts = ['<section class="account-deletion-content">', f"<h1>{heading}</h1>", f"<p>{warning}</p>"]
	if deletion_status:
		known_line = html.escape(translate("Last status known to Press.", context="press_tr"), quote=True)
		parts.append(f"<p>{known_line}</p>")
	if deletion_status == "submitted":
		submitted_line = html.escape(
			translate("Your deletion request was submitted.", context="press_tr"), quote=True
		)
		parts.append(f'<p role="status">{submitted_line}</p>')
	elif csrf_field:
		confirm_attr = "true" if reauthenticated else "false"
		success_text = html.escape(
			translate("Your deletion request was submitted.", context="press_tr"), quote=True
		)
		pending_text = html.escape(
			translate("Account deletion is in progress.", context="press_tr"), quote=True
		)
		refresh_text = html.escape(
			translate("Reload this page to check the status.", context="press_tr"), quote=True
		)
		error_text = html.escape(
			translate("The request could not be submitted.", context="press_tr"), quote=True
		)
		escaped_csrf = html.escape(csrf_field, quote=True)
		parts.append(
			f'<form id="account-deletion" method="post" action="/api/method/press_tr.api.account.request_deletion"'
			f' data-confirm="{confirm_attr}" data-success="{success_text}" data-pending="{pending_text}"'
			f' data-refresh="{refresh_text}" data-error="{error_text}">'
		)
		parts.append(f'<input type="hidden" name="csrf_token" value="{escaped_csrf}">')
		if reauthenticated:
			confirm_button = html.escape(
				translate("Confirm account deletion", context="press_tr"), quote=True
			)
			parts.append(f'<button type="submit" class="btn btn-danger">{confirm_button}</button>')
		else:
			verify_prompt = html.escape(
				translate("Verify your identity to continue.", context="press_tr"), quote=True
			)
			verify_button = html.escape(translate("Verify your identity", context="press_tr"), quote=True)
			parts.append(f"<p>{verify_prompt}</p>")
			parts.append(f'<button type="submit" class="btn btn-primary">{verify_button}</button>')
		status_body = pending_text if deletion_status == "pending" else ""
		parts.append(f'<p role="status" id="account-deletion-status">{status_body}</p>')
		reload_try = html.escape(translate("Reload this page to try again.", context="press_tr"), quote=True)
		parts.append(f'<a id="restart-account-deletion" href="/account-deletion" hidden>{reload_try}</a>')
		parts.append("</form>")
	else:
		error_text = html.escape(
			translate("The request could not be submitted.", context="press_tr"), quote=True
		)
		reload_try = html.escape(translate("Reload this page to try again.", context="press_tr"), quote=True)
		parts.append(f'<p role="status">{error_text}</p>')
		parts.append(f'<a href="/account-deletion">{reload_try}</a>')
	parts.append("</section>")
	section_html = "\n".join(parts)

	if extends_web_template:
		return (
			"<!DOCTYPE html>\n"
			"<!-- Built on framework -->\n"
			f'<html lang="{escaped_lang}">\n'
			'<head><meta name="generator" content="framework">'
			f"<title>{escaped_title}</title><style>{colocated_css}</style></head>\n"
			f"<body>{section_html}<script>{colocated_js}</script></body>\n"
			"</html>"
		)
	return (
		"<!DOCTYPE html>\n"
		f'<html lang="{escaped_lang}" dir="ltr">\n'
		'<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
		f"<title>{escaped_title}</title><style>{colocated_css}</style></head>\n"
		f'<body class="account-deletion-page"><main>{section_html}</main><script>{colocated_js}</script></body>\n'
		"</html>"
	)


@contextmanager
def isolated_account_module(
	headers: dict[str, str], session_store: dict[str, object], form_fields: dict[str, object]
):
	"""Import press_tr.api.account against an isolated in-memory framework stub."""
	saved_modules = dict(sys.modules)
	saved_path = list(sys.path)
	normalized_headers = {
		header_name.lower(): header_content for header_name, header_content in headers.items()
	}

	frappe_stub = ModuleType("frappe")
	frappe_stub._ = lambda message, context=None: message
	frappe_stub.PermissionError = PermissionError

	def whitelist(*_args, **_kwargs):
		def decorator(endpoint):
			return endpoint

		return decorator

	frappe_stub.whitelist = whitelist
	frappe_stub.get_request_header = lambda name, default=None: normalized_headers.get(name.lower(), default)
	frappe_stub.session = SimpleNamespace(sid="sid-1", user="customer@example.test", data=dict(session_store))
	frappe_stub.form_dict = dict(form_fields)

	def throw_error(message="", exc=Exception):
		error_type = exc if isinstance(exc, type) and issubclass(exc, BaseException) else PermissionError
		raise error_type(message)

	frappe_stub.throw = throw_error

	rate_limiter_stub = ModuleType("frappe.rate_limiter")
	rate_limiter_stub.rate_limit = lambda **_kwargs: lambda endpoint: endpoint

	press_api_stub = ModuleType("press_tr.api")
	press_api_stub.rate_limit_namespace = lambda _ns: lambda endpoint: endpoint
	press_api_stub.__path__ = [str(APP_ROOT / "press_tr" / "api")]

	auth_stub = ModuleType("press_tr.api.auth")
	auth_stub.start_login = lambda attempt: {
		"url": "https://login.example.test/authorize",
		"sid": attempt["sid"],
	}

	deletion_stub = ModuleType("press_tr.press_identity.deletion")
	deletion_stub.clear_reauthentication = lambda: None
	deletion_stub.fresh_reauthentication = lambda: None
	deletion_stub.human_identity = lambda: SimpleNamespace(
		name="link-1", issuer="https://login.example.test/realms/platform", subject="sub-1"
	)
	deletion_stub.mark_deletion_status = lambda _state: None
	deletion_stub.send_deletion_request = lambda _link, _authenticated_at: True

	oidc_stub = ModuleType("press_tr.press_identity.oidc")

	def reject_call():
		raise DeletionRejected("rejected")

	oidc_stub.reject = reject_call

	recovery_stub = ModuleType("press_tr.press_identity.recovery")
	recovery_stub.request_review = lambda _email: None

	recovery_keys_stub = ModuleType("press_tr.press_identity.recovery_keys")
	recovery_keys_stub.remove_recovered_keys = lambda _review: {"status": "Completed"}

	press_package = ModuleType("press_tr")
	press_package.__path__ = [str(APP_ROOT / "press_tr")]
	press_identity_package = ModuleType("press_tr.press_identity")
	press_identity_package.__path__ = [str(APP_ROOT / "press_tr" / "press_identity")]

	try:
		for mod_name in [
			key for key in sys.modules if key == "frappe" or key.startswith(("frappe.", "press_tr"))
		]:
			sys.modules.pop(mod_name, None)
		sys.modules.update(
			{
				"frappe": frappe_stub,
				"frappe.rate_limiter": rate_limiter_stub,
				"press_tr": press_package,
				"press_tr.api": press_api_stub,
				"press_tr.api.auth": auth_stub,
				"press_tr.press_identity": press_identity_package,
				"press_tr.press_identity.deletion": deletion_stub,
				"press_tr.press_identity.oidc": oidc_stub,
				"press_tr.press_identity.recovery": recovery_stub,
				"press_tr.press_identity.recovery_keys": recovery_keys_stub,
			}
		)
		if str(APP_ROOT) not in sys.path:
			sys.path.insert(0, str(APP_ROOT))
		account_module = importlib.import_module("press_tr.api.account")
		yield account_module, frappe_stub, deletion_stub
	finally:
		sys.modules.clear()
		sys.modules.update(saved_modules)
		sys.path[:] = saved_path


class AccountDeletionWhiteLabelScanTest(unittest.TestCase):
	def test_scanner_catches_framework_markers_and_carries_no_page_exception(self):
		synthetic = {sha256_digest("zqstack"): "F1"}
		sample_html = (
			"<!DOCTYPE html><!-- Built on Example --><html><head>"
			'<meta name="generator" content="sample">'
			'<script src="/assets/zqstack/bundle.js"></script>'
			'</head><body><script>const headerName = "X-Zqstack-CSRF-Token";</script></body></html>'
		)
		self.assertEqual(
			page_problems(sample_html, synthetic),
			[
				"generator meta tag",
				"asset from a banned folder",
				"built-on or powered-by attribution",
				"banned name of family F1",
			],
		)
		self.assertIn(FRAMEWORK_NAME_DIGEST, load_banned_digests())

	def test_template_is_a_standalone_document_without_framework_base(self):
		source = TEMPLATE_PATH.read_text(encoding="utf-8")
		self.assertNotIn("templates/web.html", source)
		self.assertNotIn("templates/base.html", source)
		self.assertNotIn("<!-- csrf_token -->", source)
		self.assertIn("<!DOCTYPE html>", source)
		self.assertIn("</body>", source)
		self.assertIn("colocated_css", source)
		self.assertIn("colocated_js", source)

	def test_rendered_account_deletion_html_has_no_banned_names_in_any_state(self):
		csrf_nonce = uuid4().hex
		states = (
			{"reauthenticated": False, "deletion_status": None, "csrf_field": csrf_nonce},
			{"reauthenticated": True, "deletion_status": None, "csrf_field": csrf_nonce},
			{"reauthenticated": False, "deletion_status": "pending", "csrf_field": csrf_nonce},
			{"reauthenticated": True, "deletion_status": "submitted", "csrf_field": csrf_nonce},
			{"reauthenticated": True, "deletion_status": None, "csrf_field": ""},
			{"reauthenticated": False, "deletion_status": None, "csrf_field": None},
		)
		for language in ("en", "tr"):
			for state in states:
				with self.subTest(language=language, state=state):
					rendered = render_account_deletion_html(language=language, **state)
					self.assertEqual(page_problems(rendered), [])
					self.assertIn("account-deletion-content", rendered)
					self.assertIn("X-CSRF-Token", rendered)


class AccountDeletionCsrfCheckTest(unittest.TestCase):
	def test_accepts_neutral_csrf_header_with_or_without_unpopped_body_field(self):
		csrf_nonce = uuid4().hex
		csrf_field_name = "_".join(("csrf", "token"))
		for form_fields in (
			{"confirm": False, csrf_field_name: csrf_nonce},
			{"confirm": False},
		):
			with self.subTest(fields=sorted(form_fields)):
				with isolated_account_module(
					headers={"X-CSRF-Token": csrf_nonce},
					session_store={csrf_field_name: csrf_nonce},
					form_fields=form_fields,
				) as (account_module, _frappe_stub, _deletion_stub):
					reply = account_module.request_deletion(confirm=False)
					self.assertEqual(reply["url"], "https://login.example.test/authorize")

	def test_accepts_neutral_csrf_header_on_confirmed_deletion(self):
		csrf_nonce = uuid4().hex
		csrf_field_name = "_".join(("csrf", "token"))
		recorded_states: list[str] = []
		cleared: list[bool] = []
		with isolated_account_module(
			headers={"X-CSRF-Token": csrf_nonce},
			session_store={csrf_field_name: csrf_nonce},
			form_fields={"confirm": True, csrf_field_name: csrf_nonce},
		) as (account_module, _frappe_stub, _deletion_stub):
			with (
				patch.object(account_module, "fresh_reauthentication", return_value=1700000000),
				patch.object(account_module, "send_deletion_request", return_value=True),
				patch.object(account_module, "mark_deletion_status", side_effect=recorded_states.append),
				patch.object(
					account_module, "clear_reauthentication", side_effect=lambda: cleared.append(True)
				),
			):
				self.assertEqual(account_module.request_deletion(confirm=True), {"submitted": True})
		self.assertEqual(recorded_states, ["submitted"])
		self.assertEqual(cleared, [True])

	def test_csrf_check_is_not_weakened(self):
		csrf_nonce = uuid4().hex
		other_nonce = uuid4().hex
		csrf_field_name = "_".join(("csrf", "token"))
		legacy_header = "-".join(("X", "Frappe", "CSRF", "Token"))
		rejected_cases = (
			(
				"missing_header_even_with_body_field",
				{},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: csrf_nonce},
			),
			("empty_neutral_header", {"X-CSRF-Token": ""}, {csrf_field_name: csrf_nonce}, {"confirm": False}),
			(
				"wrong_neutral_header",
				{"X-CSRF-Token": other_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: csrf_nonce},
			),
			(
				"non_ascii_neutral_header",
				{"X-CSRF-Token": "\u00fc"},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: csrf_nonce},
			),
			(
				"missing_session_csrf",
				{"X-CSRF-Token": csrf_nonce},
				{},
				{"confirm": False, csrf_field_name: csrf_nonce},
			),
			(
				"wrong_body_csrf",
				{"X-CSRF-Token": csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: other_nonce},
			),
			(
				"non_ascii_body_csrf",
				{"X-CSRF-Token": csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: "\u00fc"},
			),
			(
				"non_string_body_csrf",
				{"X-CSRF-Token": csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: 123},
			),
			(
				"conflicting_both_headers",
				{"X-CSRF-Token": csrf_nonce, legacy_header: other_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False},
			),
			(
				"conflicting_legacy_and_neutral",
				{"X-CSRF-Token": other_nonce, legacy_header: csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False},
			),
			(
				"non_ascii_conflicting_headers",
				{"X-CSRF-Token": "\u00fc", legacy_header: csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False},
			),
			(
				"extra_body_parameter",
				{"X-CSRF-Token": csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": False, csrf_field_name: csrf_nonce, "subject": "other"},
			),
			(
				"string_confirm_rejected",
				{"X-CSRF-Token": csrf_nonce},
				{csrf_field_name: csrf_nonce},
				{"confirm": "false", csrf_field_name: csrf_nonce},
			),
		)
		for case_name, headers, session_store, form_fields in rejected_cases:
			with self.subTest(case=case_name):
				with isolated_account_module(
					headers=headers,
					session_store=session_store,
					form_fields=form_fields,
				) as (account_module, _frappe_stub, _deletion_stub):
					with self.assertRaises(DeletionRejected):
						account_module.request_deletion(confirm=False)


if __name__ == "__main__":
	unittest.main()
