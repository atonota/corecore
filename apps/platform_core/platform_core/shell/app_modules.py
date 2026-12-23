"""Build the application manifest from the current site's installed apps."""

from datetime import UTC, datetime
from typing import Protocol

import frappe


class Clock(Protocol):
	"""Time source of the manifest service. `now` returns a time zone-aware instant."""

	def now(self) -> datetime: ...


class SystemClock:
	"""Production clock. It reads the server's current UTC time."""

	def now(self) -> datetime:
		return datetime.now(UTC)


class MissingClockError(TypeError):
	"""The service was built without a clock. It never falls back to the system time."""


def _public_entries(app: str, hook: str) -> list[dict[str, str]]:
	entries = []
	for declaration in frappe.get_hooks(hook, app_name=app):
		if not isinstance(declaration, dict):
			continue
		entry_id = declaration.get("id")
		title = declaration.get("title")
		if isinstance(entry_id, str) and entry_id and isinstance(title, str) and title:
			entries.append({"id": entry_id, "title": title})
	return entries


class AppManifestService:
	"""Read the module manifest of the current site. The clock comes through the constructor."""

	def __init__(self, clock: Clock) -> None:
		if clock is None or not callable(getattr(clock, "now", None)):
			raise MissingClockError("AppManifestService needs a clock with a now() method.")
		self._clock = clock

	def _generated_at(self) -> str:
		instant = self._clock.now()
		if not isinstance(instant, datetime) or instant.utcoffset() is None:
			raise ValueError("The clock must return a time zone-aware datetime.")
		return instant.astimezone(UTC).isoformat()

	def read(self, tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
		"""Return static screen and help metadata plus role-filtered AI tool references."""
		generated_at = self._generated_at()
		installed = set(frappe.get_installed_apps(_ensure_on_bench=True))

		return {
			"version": 1,
			"generated_at": generated_at,
			"apps": [
				{
					"name": app,
					"screens": _public_entries(app, "app_module_screens"),
					"help_topics": _public_entries(app, "app_module_help_topics"),
					"tools": tools_by_app.get(app, []),
				}
				for app in sorted(installed)
			],
		}
