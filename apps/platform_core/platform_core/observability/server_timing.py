"""G-149 and CC-25: `Server-Timing` header and per-company response-time tracking.

The `before_request` hook starts the clock. The `after_request` hook adds `app;dur=<ms>`
and records the measured duration under the active company's isolated tracker bucket.
The header carries only the metric name and the duration. It has no description text,
so it cannot leak a route, a query or a name. Grafana and the load trial read the same value.
"""

from time import perf_counter

from platform_core.observability import response_time

HEADER = "Server-Timing"
START_KEY = response_time.START_KEY
SIGN_IN_PATH = response_time.SIGN_IN_PATH
SIGN_IN_COMMANDS = tuple(sorted(response_time.SIGN_IN_COMMANDS))


def format_server_timing(metrics: dict[str, float]) -> str:
	"""Write the metrics as `name;dur=<ms>` entries with one decimal."""
	# `:g` would turn a slow request into `1.23457e+06`, so the value is always fixed-point.
	return ", ".join(f"{name};dur={duration:.1f}" for name, duration in metrics.items())


def start_request_timer(clock=perf_counter) -> None:
	"""Remember when the request reached the app. Frappe runs this first in `before_request`."""
	response_time.default_tracker().start_request(clock=clock)


def add_server_timing(response, request=None, clock=perf_counter) -> None:
	"""Add the app duration after an authenticated request, excluding sign-in itself."""
	if response is None:
		return
	request_path = getattr(request, "path", "") if request is not None else ""
	# CC-P193: the status code feeds the company's response and 5xx counters.
	status_code = getattr(response, "status_code", None)
	duration_ms = response_time.default_tracker().finish_request(
		request_path=request_path if isinstance(request_path, str) else "",
		clock=clock,
		status_code=status_code if isinstance(status_code, int) else None,
	)
	if duration_ms is None:
		return
	response.headers.add(HEADER, format_server_timing({"app": duration_ms}))
