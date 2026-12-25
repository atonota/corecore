"""Set response header defaults for tenant sites running Platform Core."""

import frappe
from werkzeug.wrappers import Request, Response

from platform_core.shell.error_response import error_response_service

CSP_RESTRICTIONS = "object-src 'none'; base-uri 'self'; form-action 'self'"
BASE_CSP = f"frame-ancestors 'self'; {CSP_RESTRICTIONS}"
STRICT_CSP = f"default-src 'self'; script-src 'self'; frame-ancestors 'none'; {CSP_RESTRICTIONS}"
# G-145: report mode first. The enforcing policy takes this directive once reports stay at zero.
TRUSTED_TYPES_REPORT_ONLY = "require-trusted-types-for 'script'"
# G-75: sensor, capture and payment features stay off. Only same-origin Web Share stays on.
PERMISSIONS_POLICY = (
	"accelerometer=(), camera=(), display-capture=(), geolocation=(), gyroscope=(), "
	"magnetometer=(), microphone=(), payment=(), usb=(), web-share=(self)"
)
SECURITY_HEADERS = {
	"X-Content-Type-Options": "nosniff",
	"Referrer-Policy": "strict-origin-when-cross-origin",
	"X-Frame-Options": "SAMEORIGIN",
	"Permissions-Policy": PERMISSIONS_POLICY,
}


def panel_csp(nonce: str) -> str:
	"""The /panel policy with the web bundle: the UI library creates nonce-marked style elements."""
	return (
		f"default-src 'self'; script-src 'self'; style-src 'self' 'nonce-{nonce}'; "
		f"frame-ancestors 'none'; {CSP_RESTRICTIONS}"
	)


def panel_headers(nonce: str) -> dict[str, str]:
	return {
		"Content-Security-Policy": panel_csp(nonce),
		"Content-Security-Policy-Report-Only": TRUSTED_TYPES_REPORT_ONLY,
	}


def add_security_headers(response: Response | None, request: Request | None = None) -> None:
	if response is None:
		return

	# Frappe applies pending endpoint headers after the after_request hooks.
	pending = frappe.local.response_headers
	# Frappe can resolve the site home page to the tenant login template.
	request_path = request.path.strip("/ ").removesuffix(".html") if request is not None else ""
	is_login = getattr(frappe.local, "path", None) == "login" or request_path == "login"
	headers = {
		**SECURITY_HEADERS,
		"Content-Security-Policy": STRICT_CSP if is_login else BASE_CSP,
	}
	if is_login:
		headers["X-Frame-Options"] = "DENY"
	for name, header_value in headers.items():
		if name not in pending:
			response.headers.setdefault(name, header_value)
	# Visitors get generic errors (AJA-5431); unified errors and 5xx responses drop internal traces (CC-178).
	session = getattr(frappe.local, "session", None)
	error_response_service().sanitize_http_response(
		response, getattr(session, "user", None), request.path if request else ""
	)
