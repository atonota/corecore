"""G-149: the `Server-Timing` header on signed-in tenant responses.

The `before_request` hook starts the clock. The `after_request` hook adds `app;dur=<ms>`.
The header carries only the metric name and the duration. It has no description text,
so it cannot leak a route, a query or a name. Grafana and the load trial read the same value.
"""

import re
from time import perf_counter

import frappe

HEADER = "Server-Timing"
START_KEY = "plt_request_started"
# The sign-in return answers on its internal name and on its public name (AJA-5417, hooks.py).
SIGN_IN_PATH = re.compile(
	r"/api/(?:v[12]/)?method/(?:login|platform_core\.api\.auth\.keycloak_callback|sign_in\.complete)/?"
)
SIGN_IN_COMMANDS = ("login", "platform_core.api.auth.keycloak_callback", "sign_in.complete")


def format_server_timing(metrics: dict[str, float]) -> str:
	"""Write the metrics as `name;dur=<ms>` entries with one decimal."""
	# `:g` would turn a slow request into `1.23457e+06`, so the value is always fixed-point.
	return ", ".join(f"{name};dur={duration:.1f}" for name, duration in metrics.items())


def start_request_timer(clock=perf_counter) -> None:
	"""Remember when the request reached the app. Frappe runs this first in `before_request`."""
	setattr(frappe.local, START_KEY, clock())


def add_server_timing(response, request=None, clock=perf_counter) -> None:
	"""Add the app duration after an authenticated request, excluding sign-in itself."""
	started = getattr(frappe.local, START_KEY, None)
	if response is None or started is None:
		return
	session = getattr(frappe.local, "session", None)
	if getattr(session, "user", None) in (None, "", "Guest"):
		return
	# A successful sign-in can set an authenticated session before the response hook runs.
	form_dict = getattr(frappe.local, "form_dict", None) or {}
	if form_dict.get("cmd") in SIGN_IN_COMMANDS or (request and SIGN_IN_PATH.fullmatch(request.path)):
		return
	response.headers.add(HEADER, format_server_timing({"app": (clock() - started) * 1000}))
