"""Serve the tenant shell with a token from the current web session."""

import secrets
from urllib.parse import quote

import frappe

from platform_core.identity.csrf_token import session_csrf_token
from platform_core.shell import record_preview
from platform_core.shell.headers import STRICT_CSP, panel_headers
from platform_core.shell.http import has_session_cookie
from platform_core.shell.panel_assets import current_panel_assets

no_cache = 1
sitemap = 0


def _panel_retry_url() -> str:
	"""Return a safe same-origin `/panel` URL preserving the requested sub-route and query string."""
	request = getattr(frappe.local, "request", None)
	raw_path = getattr(request, "path", None)
	if not isinstance(raw_path, str) or not raw_path:
		fallback_route = str(getattr(frappe.local, "path", None) or "panel").strip("/")
		raw_path = "/" + (fallback_route or "panel")
	if (
		not (raw_path == "/panel" or raw_path.startswith("/panel/"))
		or raw_path.startswith("//")
		or "\\" in raw_path
		or any(character in raw_path for character in ("\r", "\n", "\x00"))
	):
		return "/panel"

	encoded_path = quote(raw_path, safe="/")
	raw_query = getattr(request, "query_string", b"")
	if isinstance(raw_query, bytes):
		query_text = raw_query.decode("utf-8", errors="replace")
	elif isinstance(raw_query, str):
		query_text = raw_query
	else:
		query_text = ""
	query_text = query_text.replace("\r", "").replace("\n", "").replace("\x00", "")
	return f"{encoded_path}?{query_text}" if query_text else encoded_path


def get_context(context):
	frappe.local.response_headers.update(
		{
			"Cache-Control": "private, no-store",
			"Vary": "Cookie",
			"Content-Security-Policy": STRICT_CSP,
			"X-Frame-Options": "DENY",
			"X-Content-Type-Options": "nosniff",
		}
	)
	context.panel_language = frappe.local.lang or "en"
	if not has_session_cookie():
		frappe.local.response_headers["X-Robots-Tag"] = "noindex, nofollow"
		frappe.local.response_headers["Referrer-Policy"] = "no-referrer"
		context.record_preview = record_preview.context_for(getattr(frappe.local, "path", None) or "panel")
		if context.record_preview:
			frappe.local.response_headers["Vary"] = "Cookie, Sec-Fetch-User"
			if frappe.get_request_header("Sec-Fetch-User") == "?1":
				frappe.local.flags.redirect_location = context.record_preview["login"]
				raise frappe.Redirect(302)
			return
		# Client routes (/panel/<path>) come back to the same route after login.
		path = quote("/" + (getattr(frappe.local, "path", None) or "panel").strip("/"), safe="/")
		frappe.local.flags.redirect_location = f"/login?redirect-to={path}"
		raise frappe.Redirect(302)

	context.panel_csrf_token = session_csrf_token()
	context.panel_retry_url = _panel_retry_url()
	context.panel_assets = current_panel_assets()
	if context.panel_assets:
		context.panel_csp_nonce = secrets.token_urlsafe(18)
		frappe.local.response_headers.update(panel_headers(context.panel_csp_nonce))
